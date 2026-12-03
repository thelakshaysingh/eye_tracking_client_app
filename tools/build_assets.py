"""Copy the website into dist/ for Cloudflare's asset CDN (run by wrangler.toml [build] before dev/deploy).

    python3 tools/build_assets.py

dist/index.html       <- static/index.html   (served at /)
dist/static/...       <- static/...          (the page links to /static/js/main.js etc.)
Only website files are copied: never data/, never .DS_Store.
"""
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC, OUT = ROOT / "static", ROOT / "dist"
SKIP = shutil.ignore_patterns(".DS_Store", "*.zip", "*.map")


def main():
    if OUT.exists():
        shutil.rmtree(OUT)
    shutil.copytree(SRC, OUT / "static", ignore=SKIP)
    shutil.copy2(SRC / "index.html", OUT / "index.html")
    files = sum(1 for p in OUT.rglob("*") if p.is_file())
    print(f"dist/: {files} website files")


if __name__ == "__main__":
    main()
