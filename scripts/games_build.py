#!/usr/bin/env python3
"""Build one game and test-play it. Runs in GitHub Actions (.github/workflows/build-games.yml).

    games_build.py plan                 # print the job matrix
    games_build.py build OWNER/REPO     # out/site/ (the game), out/result.json, out/shot.png
    games_build.py report DIR           # merge every result.json under DIR

registry/games.json holds hand-written recipes. Everything else comes from registry/games-batch.json
(written from the crawler's catalog) and is built by guessing; the play test says whether the guess worked.
"""
import functools
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading

import games_host

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.abspath("out")
TRACKERS = re.compile(r"<script[^>]*src=[\"'][^\"']*(googlesyndication|googletagmanager|google-analytics|"
                      r"doubleclick|adsbygoogle|hotjar|clarity\.ms|_vercel/insights)[^\"']*[\"'][^>]*>\s*</script>", re.I)


def load(name):
    with open(os.path.join(ROOT, "registry", name), encoding="utf-8") as f:
        return json.load(f)


def slug(repo):
    return re.sub(r"[^a-z0-9]+", "-", repo.split("/")[-1].lower()).strip("-")


def entries():
    games = {g["repo"]: g for g in load("games.json")}
    for g in load("games-batch.json"):
        games.setdefault(g["repo"], dict(g, id=slug(g["repo"]), auto=True))
    skip = load("games-skip.json")  # looked at, and not a game
    return {repo: g for repo, g in games.items() if repo not in skip}


def sh(cmd, cwd, check=True, timeout=600):
    return subprocess.run(cmd, cwd=cwd, shell=True, check=check, timeout=timeout).returncode == 0


def auto_build(game, dest):
    """Prebuilt gh-pages branch, else the project's own npm build, else the files as they are."""
    src = os.path.abspath("src")
    url = f"https://github.com/{game['repo']}.git"
    ref = "gh-pages" if sh(f"git ls-remote --exit-code --heads {url} gh-pages", ".", check=False) else game["branch"]
    sh(f"git clone -q --depth 1 --branch {ref} {url} {src}", ".")
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=src, text=True).strip()
    how, root = ref, src
    package = os.path.join(src, "package.json")
    if ref != "gh-pages" and os.path.isfile(package):
        with open(package, encoding="utf-8") as f:
            scripts = json.load(f).get("scripts", {})
        if "build" in scripts:
            if os.path.isfile(os.path.join(src, "pnpm-lock.yaml")):
                sh("corepack pnpm install --ignore-scripts --no-frozen-lockfile", src)
                run = "corepack pnpm run build"
            elif os.path.isfile(os.path.join(src, "yarn.lock")):
                sh("corepack yarn install --ignore-scripts", src)
                run = "corepack yarn build"
            else:
                sh("npm install --ignore-scripts --no-audit --no-fund", src)
                run = "npm run build"
            vite = "vite build" in scripts["build"]
            sh(run + (" -- --base=./" if vite else ""), src)
            how = "npm build"
            root = next((os.path.join(src, d) for d in ("dist", "build", "out", "public")
                         if os.path.isfile(os.path.join(src, d, "index.html"))), src)
    if not os.path.isfile(os.path.join(root, "index.html")):
        root = os.path.join(src, "docs")
        how = "docs folder"
    if not os.path.isfile(os.path.join(root, "index.html")):
        pages = [n for n in os.listdir(src) if n.endswith(".html")]
        if len(pages) != 1:
            raise RuntimeError("no index.html after building")
        root, how = src, "single page"
        shutil.copy(os.path.join(src, pages[0]), os.path.join(src, "index.html"))
    shutil.copytree(root, dest, ignore=shutil.ignore_patterns(".git", "node_modules"))
    for name in games_host.NOTICES:
        if os.path.isfile(os.path.join(src, name)):
            shutil.copy(os.path.join(src, name), os.path.join(dest, name))
    return sha, how


def tidy(dest, repo, game_id):
    """A game is served from /<id>/: fix links built for /<repo name>/ or for the site root; drop trackers and ads."""
    pages_path = re.compile(r"([\"'(=])/" + re.escape(repo.split("/")[1]) + "/")
    for folder, _, files in os.walk(dest):
        for name in files:
            if not name.endswith((".html", ".js", ".css", ".webmanifest")):
                continue
            path = os.path.join(folder, name)
            with open(path, encoding="utf-8", errors="surrogateescape") as f:
                before = text = f.read()
            if name.endswith(".html"):
                text = TRACKERS.sub("", pages_path.sub(r"\1./", text))
                text = re.sub(r"(href|src)=([\"'])/(?!/)", r"\1=\2", text)
            else:
                text = pages_path.sub(rf"\1/{game_id}/", text)
            if text != before:
                with open(path, "w", encoding="utf-8", errors="surrogateescape") as f:
                    f.write(text)


def play(dest, game_id, ok_missing=()):
    """Open the game with the headers Byson needs, watch for errors, and take a picture."""
    from PIL import Image
    from playwright.sync_api import sync_playwright

    class Quiet(games_host.Handler):
        def log_message(self, *args):
            pass

    www = os.path.abspath("www")  # the same layout as the games host: one folder per game
    os.makedirs(www, exist_ok=True)
    os.symlink(dest, os.path.join(www, game_id))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=www))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}/"
    base = origin + game_id + "/"
    errors, missing, outside = [], [], set()
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.on("pageerror", lambda e: errors.append(str(e)[:200]))
        page.on("response", lambda r: r.status >= 400 and r.url.startswith(origin) and missing.append(r.url[len(origin):]))
        page.on("request", lambda r: r.url.startswith("http") and not r.url.startswith(origin)
                and outside.add(r.url.split("/")[2]))
        page.goto(base, wait_until="load", timeout=60_000)
        page.wait_for_timeout(12_000)
        page.screenshot(path=os.path.join(OUT, "shot.png"))
        browser.close()
    server.shutdown()
    image = Image.open(os.path.join(OUT, "shot.png")).convert("RGB").resize((160, 100))
    colours = len({(r >> 4, g >> 4, b >> 4) for r, g, b in image.getdata()})
    missing = [m for m in missing if "favicon" not in m and not any(part in m for part in ok_missing)]
    status = "blank" if colours < 4 else "errors" if errors or missing else "plays"
    return {"status": status, "colours": colours, "errors": errors[:5], "missing": missing[:8],
            "outside_hosts": sorted(outside)[:12]}


def build(repo):
    game = entries()[repo]
    os.makedirs(OUT, exist_ok=True)
    dest = os.path.join(OUT, "site")
    result = {"repo": repo, "id": game["id"], "name": game["name"], "license": game["license"],
              "recipe": "auto" if game.get("auto") else "registry", "status": "build-failed"}
    try:
        if game.get("auto"):
            result["ref"], result["how"] = auto_build(game, dest)
        else:
            root = os.path.abspath("work")
            games_host.build(game, root)
            shutil.copytree(os.path.join(root, "www", game["id"]), dest)
            result["ref"] = game["ref"]
        tidy(dest, repo, game["id"])
        result["mb"] = round(sum(os.path.getsize(os.path.join(d, n)) for d, _, f in os.walk(dest) for n in f) / 1e6, 1)
        result.update(play(dest, game["id"], game.get("ok_missing", ())))
    except Exception as e:  # the result file is the report; a failed game is a normal outcome
        result["error"] = str(e)[:300]
    with open(os.path.join(OUT, "result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    print(json.dumps(result, indent=1))


def report(folder):
    results = []
    for d, _, files in os.walk(folder):
        if "result.json" in files:
            with open(os.path.join(d, "result.json"), encoding="utf-8") as f:
                results.append(json.load(f))
    results.sort(key=lambda r: (r["status"] != "plays", r["id"]))
    with open("report.json", "w", encoding="utf-8") as f:
        json.dump(results, f, indent=1)
    count = {s: sum(r["status"] == s for r in results) for s in ("plays", "errors", "blank", "build-failed")}
    print(f"## {len(results)} games: " + ", ".join(f"{n} {s}" for s, n in count.items()))
    print("\n| game | result | licence | MB |\n|---|---|---|---|")
    for r in results:
        print(f"| [{r['repo']}](https://github.com/{r['repo']}) | {r['status']} | {r['license']} | {r.get('mb', '')} |")


if __name__ == "__main__":
    command = sys.argv[1]
    if command == "plan":
        wanted = os.environ.get("GAMES", "").strip()
        repos = [r.strip() for r in wanted.split(",") if r.strip()] if wanted else list(entries())
        # One job each; GitHub caps a matrix at 256.
        print(json.dumps([{"repo": r, "id": entries()[r]["id"] + f"-{i}"} for i, r in enumerate(repos[:256])]))
    elif command == "build":
        build(sys.argv[2])
    else:
        report(sys.argv[2])
