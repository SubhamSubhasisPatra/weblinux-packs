#!/usr/bin/env python3
"""Build the games in games.json and serve them on their own origin.

    python3 host.py build ROOT [id ...]   # fetch and build into ROOT/www/<id>/
    python3 host.py serve ROOT [port]     # serve ROOT/www on 127.0.0.1
    python3 host.py manifest OUT.json     # what the Store lists (shell/www/games/manifest.json)

Games are other people's code: run both as an unprivileged user (see deploy.sh),
and serve them from a different origin than Byson so they cannot reach its files.
"""
import functools
import http.server
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
NOTICES = ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING", "CREDITS.md", "AUTHORS")


def run(cmd, cwd):
    subprocess.run(cmd, cwd=cwd, shell=True, check=True)


def get(url, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "open-games-catalog"})
    with urllib.request.urlopen(req, timeout=300) as r, open(path, "wb") as f:
        shutil.copyfileobj(r, f)


def build(game, root):
    src = os.path.join(root, "src", game["id"])
    dest = os.path.join(root, "www", game["id"])
    shutil.rmtree(src, ignore_errors=True)
    os.makedirs(src)
    run(f"git init -q . && git fetch -q --depth 1 https://github.com/{game['repo']}.git {game['ref']}"
        " && git checkout -q FETCH_HEAD", src)
    shutil.rmtree(dest, ignore_errors=True)
    if "zip" in game:  # the authors' own web export
        archive = os.path.join(root, "src", game["id"] + ".zip")
        get(game["zip"], archive)
        with zipfile.ZipFile(archive) as z:
            z.extractall(dest)
        os.remove(archive)
    else:
        if "build" in game:
            run(game["build"], src)
        shutil.copytree(os.path.join(src, game.get("out", ".")), dest,
                        ignore=shutil.ignore_patterns(".git", "node_modules"))
    for url, rel in game.get("vendor", {}).items():
        get(url, os.path.join(dest, rel))
        page = os.path.join(dest, "index.html")
        with open(page, encoding="utf-8") as f:
            html = f.read()
        with open(page, "w", encoding="utf-8") as f:
            f.write(html.replace(url, rel))
    for name in NOTICES:
        if os.path.isfile(os.path.join(src, name)):
            shutil.copy(os.path.join(src, name), os.path.join(dest, name))


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = dict(http.server.SimpleHTTPRequestHandler.extensions_map,
                          **{".wasm": "application/wasm", ".js": "text/javascript", ".mjs": "text/javascript"})

    def end_headers(self):
        # Byson is cross-origin isolated, so a framed game has to opt in.
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        self.send_header("Cross-Origin-Resource-Policy", "cross-origin")
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def list_directory(self, path):
        self.send_error(404)


def main():
    action, root = sys.argv[1], os.path.abspath(sys.argv[2])
    if action == "manifest":
        keys = ("id", "name", "genre", "tagline", "controls", "repo", "ref", "license", "credits")
        with open(os.path.join(HERE, "games.json"), encoding="utf-8") as f:
            listed = [{k: g[k] for k in keys} for g in json.load(f)]
        with open(root, "w", encoding="utf-8") as f:
            json.dump({"base": "https://games.weblinux.dev/", "games": listed}, f, indent=1)
        return
    if action == "serve":
        handler = functools.partial(Handler, directory=os.path.join(root, "www"))
        port = int(sys.argv[3]) if len(sys.argv) > 3 else 8790
        http.server.ThreadingHTTPServer(("127.0.0.1", port), handler).serve_forever()
    with open(os.path.join(HERE, "games.json"), encoding="utf-8") as f:
        games = json.load(f)
    failed = []
    for game in games:
        if sys.argv[3:] and game["id"] not in sys.argv[3:]:
            continue
        print("==", game["id"], flush=True)
        try:
            build(game, root)
        except Exception as e:  # one broken game must not stop the rest
            print("FAILED", game["id"], e, flush=True)
            failed.append(game["id"])
    print("done; failed:", failed or "none", flush=True)


if __name__ == "__main__":
    main()
