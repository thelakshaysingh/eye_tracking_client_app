"""Reading the server's saved files (trial CSVs, reports).

On the laptop this is plain disk. On Cloudflare, src/cloud_mirror.py keeps large files only in the Durable Object's
storage (the in-memory copy is an empty placeholder), and registers itself here so reads still get the real bytes.
Read and size data files through these two functions, not Path.read_bytes() / stat().
"""
from pathlib import Path

_store = None   # Cloudflare: an object with read(path) -> bytes | None and size(path) -> int | None


def use(store) -> None:
    global _store
    _store = store


def read_bytes(path) -> bytes:
    data = _store.read(path) if _store else None
    return Path(path).read_bytes() if data is None else data


def size(path) -> int:
    known = _store.size(path) if _store else None
    return Path(path).stat().st_size if known is None else known
