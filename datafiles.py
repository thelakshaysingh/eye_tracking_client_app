"""Reading the server's saved files (trial CSVs, reports).

On the laptop this is plain disk. On Cloudflare, src/cloud_mirror.py keeps large files only in the Durable Object's
storage (the in-memory copy is an empty placeholder), and registers itself here so reads still get the real bytes.
Read, size and move data files through these functions, not Path.read_bytes() / stat() / replace().
"""
import os
from pathlib import Path

_store = None   # Cloudflare: an object with read(path) -> bytes | None, size(path) -> int | None and moved(old, new)


def use(store) -> None:
    global _store
    _store = store


def read_bytes(path) -> bytes:
    data = _store.read(path) if _store else None
    return Path(path).read_bytes() if data is None else data


def size(path) -> int:
    known = _store.size(path) if _store else None
    return Path(path).stat().st_size if known is None else known


def move(old, new) -> None:
    """Move a data file. On Cloudflare its bytes may be only in storage, so the store is told about the new path."""
    Path(new).parent.mkdir(parents=True, exist_ok=True)
    os.replace(old, new)
    if _store:
        _store.moved(old, new)
