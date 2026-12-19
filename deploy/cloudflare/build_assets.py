"""Prepare the Cloudflare deploy (run by wrangler.toml [build] before `pywrangler dev` / `pywrangler deploy`).

    python3 build_assets.py   (from deploy/cloudflare/)

1. The website, for Cloudflare's asset CDN:
     deploy/cloudflare/dist/index.html  <- static/index.html   (served at /)
     deploy/cloudflare/dist/admin.html  <- static/admin/index.html   (served at /admin)
     deploy/cloudflare/dist/static/...  <- static/...          (the page links to /static/js/main.js etc.)
2. The server code, which the Worker (src/entry.py) runs inside a Durable Object:
     deploy/cloudflare/src/app.py, accounts.py, admin.py, storage.py, db.py, datafiles.py, relay/  <- the same files at the repo top
   These copies are gitignored: always edit the originals.
Only these files are copied: never data/, credentials.json, tests or .DS_Store.
"""
import fnmatch
from pathlib import Path

HERE = Path(__file__).resolve().parent                  # deploy/cloudflare: wrangler.toml, src/entry.py, dist/
ROOT = HERE.parent.parent                               # the repo: app.py, relay/, static/ (shared with Azure)
STATIC, DIST, SRC = ROOT / "static", HERE / "dist", HERE / "src"
SERVER_FILES = ["app.py", "accounts.py", "admin.py", "storage.py", "db.py", "datafiles.py"]   # db.py: storage imports it (SQLite here)
SKIP = [".DS_Store", "*.zip", "*.map", "__pycache__", "*.pyc"]

# Only files whose bytes differ are written, and nothing is deleted and recreated wholesale: `pywrangler dev` watches
# src/, so rewriting identical copies there restarted the build again and again (a rebuild loop, 4 Dec 2026).


def skipped(path: Path, base: Path) -> bool:
    return any(fnmatch.fnmatch(part, pat) for part in path.relative_to(base).parts for pat in SKIP)


def put(source: Path, target: Path) -> bool:
    """Copy source to target only if the contents differ. True if written."""
    data = source.read_bytes()
    if target.is_file() and target.read_bytes() == data:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return True


def sync_tree(source: Path, target: Path) -> tuple[int, int]:
    """Make target hold the same files as source (minus SKIP). Returns (files, changed incl. deleted)."""
    wanted = {p.relative_to(source): p for p in source.rglob("*") if p.is_file() and not skipped(p, source)}
    changed = sum(put(src, target / rel) for rel, src in wanted.items())
    if target.exists():
        for old in sorted(target.rglob("*"), reverse=True):        # deepest first, so emptied folders can go
            rel = old.relative_to(target)
            if old.is_file() and rel not in wanted and not skipped(old, target):
                old.unlink()
                changed += 1
            elif old.is_dir() and not skipped(old, target) and not any(old.iterdir()):
                old.rmdir()
    return len(wanted), changed


def main():
    website, changed = sync_tree(STATIC, DIST / "static")
    changed += put(STATIC / "index.html", DIST / "index.html")
    changed += put(STATIC / "admin" / "index.html", DIST / "admin.html")      # the asset CDN serves it at /admin
    website += 2
    for extra in DIST.iterdir():                                    # dist/ holds only these two pages and static/
        if extra.is_file() and extra.name not in ("index.html", "admin.html"):
            extra.unlink()
            changed += 1

    changed += sum(put(ROOT / name, SRC / name) for name in SERVER_FILES)
    relay, relay_changed = sync_tree(ROOT / "relay", SRC / "relay")
    server = len(SERVER_FILES) + relay
    print(f"dist/: {website} website files; src/: {server} server files; {changed + relay_changed} changed")


if __name__ == "__main__":
    main()
