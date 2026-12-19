"""Keeps the server's data folder in a Durable Object's own SQLite storage (Cloudflare, 4 Dec 2026).

A Python Worker has only an in-memory file system that is lost when Cloudflare unloads the Durable Object. The laptop
code (storage.py, relay/) reads and writes ordinary files under DATA_DIR (vfc.db, uploads/, reports/), so instead of
rewriting it, this module:
  - restore(): at start-up, writes every saved file back into the in-memory DATA_DIR;
  - sync():    after each request (and every few seconds while a headset is connected), saves every new, changed
               or deleted file to storage.
Large files (trial CSVs, report PDFs) are then emptied in memory to stay far below the 128 MB memory limit; their
bytes stay in storage and datafiles.read_bytes() fetches them (this class is registered with datafiles.use()).

Storage tables (in the Durable Object, not in vfc.db):
  vfc_files(path, size, mtime_ms, crc, parts)  one row per file; path is relative to DATA_DIR, with / separators
  vfc_file_parts(path, part, data)             the bytes, base64, in pieces of CHUNK bytes (a row may be up to 8 MB)

`sql` is any callable (query, *args) -> list[dict]: DoSql below on Cloudflare, sqlite3 in the tests.
"""
from __future__ import annotations

import base64
import os
import zlib
from pathlib import Path

CHUNK = 1_000_000                # raw bytes per stored piece (base64 makes it ~1.34 MB)
KEEP_IN_MEMORY = 128 * 1024      # files this big or bigger stay only in storage (never vfc.db or .json files)
SKIP_SUFFIXES = (".tmp", "-journal", "-wal", "-shm")


class Mirror:
    def __init__(self, sql, root, keep_in_memory: int = KEEP_IN_MEMORY):
        self.sql = sql
        self.root = Path(root)
        self.keep_in_memory = keep_in_memory
        self.seen: dict[str, tuple] = {}     # rel path -> (size, mtime_ns, crc) of the in-memory file at last sync
        self.stubs: dict[str, int] = {}      # rel path -> real size, for files emptied in memory
        sql("CREATE TABLE IF NOT EXISTS vfc_files (path TEXT PRIMARY KEY, size INTEGER NOT NULL,"
            " mtime_ms INTEGER NOT NULL, crc INTEGER NOT NULL, parts INTEGER NOT NULL)")
        sql("CREATE TABLE IF NOT EXISTS vfc_file_parts (path TEXT NOT NULL, part INTEGER NOT NULL,"
            " data TEXT NOT NULL, PRIMARY KEY (path, part))")

    # ---------------- which files ----------------
    def _rel(self, path) -> str | None:
        try:
            return Path(path).resolve().relative_to(self.root.resolve()).as_posix()
        except ValueError:
            return None

    def _memory_only_small(self, rel: str, size: int) -> bool:
        return size < self.keep_in_memory or rel.endswith((".db", ".json")) or "/" not in rel

    def _signature(self, path: Path, rel: str) -> tuple:
        st = path.stat()
        if rel in self.stubs and st.st_size == 0:
            return (0, st.st_mtime_ns, None)
        return (st.st_size, st.st_mtime_ns, zlib.crc32(path.read_bytes()))

    # ---------------- storage ----------------
    def _store(self, rel: str, data: bytes, mtime_ms: int) -> None:
        parts = [data[i:i + CHUNK] for i in range(0, len(data), CHUNK)] or [b""]
        self.sql("DELETE FROM vfc_file_parts WHERE path = ?", rel)
        for n, piece in enumerate(parts):
            self.sql("INSERT INTO vfc_file_parts (path, part, data) VALUES (?, ?, ?)",
                     rel, n, base64.b64encode(piece).decode("ascii"))
        self.sql("INSERT OR REPLACE INTO vfc_files (path, size, mtime_ms, crc, parts) VALUES (?, ?, ?, ?, ?)",
                 rel, len(data), mtime_ms, zlib.crc32(data), len(parts))

    def _load(self, rel: str) -> bytes:
        rows = self.sql("SELECT data FROM vfc_file_parts WHERE path = ? ORDER BY part", rel)
        return b"".join(base64.b64decode(r["data"]) for r in rows)

    def _forget(self, rel: str) -> None:
        self.sql("DELETE FROM vfc_file_parts WHERE path = ?", rel)
        self.sql("DELETE FROM vfc_files WHERE path = ?", rel)

    def _empty_in_memory(self, path: Path, rel: str, size: int, mtime_ns: int) -> None:
        path.write_bytes(b"")
        os.utime(path, ns=(mtime_ns, mtime_ns))
        self.stubs[rel] = size

    # ---------------- the two steps ----------------
    def restore(self) -> int:
        """Write the saved files into the (empty) in-memory folder. Returns how many."""
        self.root.mkdir(parents=True, exist_ok=True)
        for row in self.sql("SELECT path, size, mtime_ms FROM vfc_files"):
            rel, size = row["path"], int(row["size"])
            dest = self.root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            mtime_ns = int(row["mtime_ms"]) * 1_000_000
            if self._memory_only_small(rel, size):
                dest.write_bytes(self._load(rel))
                os.utime(dest, ns=(mtime_ns, mtime_ns))
            else:
                self._empty_in_memory(dest, rel, size, mtime_ns)
            self.seen[rel] = self._signature(dest, rel)
        return len(self.seen)

    def sync(self) -> int:
        """Save what changed since the last sync. Returns how many files were saved or deleted."""
        current = {}
        for path in self.root.rglob("*"):
            if path.is_file() and not path.name.endswith(SKIP_SUFFIXES):
                rel = path.relative_to(self.root).as_posix()
                current[rel] = (path, self._signature(path, rel))
        changed = 0
        for rel, (path, sig) in current.items():
            if self.seen.get(rel) == sig:
                continue
            data = path.read_bytes()
            mtime_ns = path.stat().st_mtime_ns
            self._store(rel, data, mtime_ns // 1_000_000)
            if self._memory_only_small(rel, len(data)):
                self.stubs.pop(rel, None)
            else:
                self._empty_in_memory(path, rel, len(data), mtime_ns)
            self.seen[rel] = self._signature(path, rel)
            changed += 1
        for rel in set(self.seen) - set(current):
            self._forget(rel)
            self.seen.pop(rel, None)
            self.stubs.pop(rel, None)
            changed += 1
        return changed

    # ---------------- datafiles.use(mirror) ----------------
    def read(self, path) -> bytes | None:
        rel = self._rel(path)
        return self._load(rel) if rel in self.stubs and Path(path).stat().st_size == 0 else None

    def size(self, path) -> int | None:
        rel = self._rel(path)
        return self.stubs[rel] if rel in self.stubs and Path(path).stat().st_size == 0 else None

    def moved(self, old, new) -> None:
        """A file was moved in memory: move its stored bytes too. Without this, sync() would save the new file from
        its empty in-memory placeholder and delete the real bytes."""
        a, b = self._rel(old), self._rel(new)
        if a not in self.seen:                    # never saved yet: the next sync() saves it at its new place
            return
        self._forget(b)
        self.sql("UPDATE vfc_file_parts SET path = ? WHERE path = ?", b, a)
        self.sql("UPDATE vfc_files SET path = ? WHERE path = ?", b, a)
        self.seen[b] = self.seen.pop(a)
        if a in self.stubs:
            self.stubs[b] = self.stubs.pop(a)


class DoSql:
    """A Durable Object's ctx.storage.sql as the callable Mirror expects (Cloudflare only)."""

    def __init__(self, sql):
        self._sql = sql

    def __call__(self, query: str, *args) -> list[dict]:
        cursor = self._sql.exec(query, *args)
        # Read the rows now, before any await. Newer workers SDKs hand back Python dicts already; older ones JS objects.
        return [dict(row) if isinstance(row, dict) else row.to_py() for row in cursor.toArray()]
