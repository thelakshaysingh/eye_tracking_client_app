"""Paired headsets, kept in the `headsets` table of data/vfc.db so pairing survives a restart.

Only a SHA-256 hash of each headset's token is stored: someone who copies the database still
can't pretend to be the headset. (Same design as vr-vision-console/app/device_store.py, in SQLite.)
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from contextlib import closing
from typing import Any, Optional

import storage


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def now_ms() -> int:
    return int(time.time() * 1000)


def ensure_table() -> None:
    with closing(storage.get_connection()) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS headsets (
                device_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                session_id TEXT NOT NULL,
                paired_at INTEGER NOT NULL,
                model TEXT,
                app_version TEXT,
                app_mode TEXT,
                last_seen INTEGER
            )
        """)
        conn.commit()


class DeviceStore:
    def __init__(self) -> None:
        ensure_table()

    # ----- reading -----
    def all(self) -> list[dict[str, Any]]:
        with closing(storage.get_connection()) as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM headsets ORDER BY paired_at").fetchall()]

    def get(self, device_id: str) -> Optional[dict[str, Any]]:
        with closing(storage.get_connection()) as conn:
            row = conn.execute("SELECT * FROM headsets WHERE device_id = ?", (device_id,)).fetchone()
        return dict(row) if row else None

    def token_matches(self, device_id: str, token: Optional[str]) -> bool:
        record = self.get(device_id)
        if record is None or not token:
            return False
        return hmac.compare_digest(record["token_hash"], hash_token(token))

    def device_for_token(self, token: str) -> Optional[str]:
        """The paired headset this token belongs to, if any (used by the upload route)."""
        if not token:
            return None
        wanted = hash_token(token)
        with closing(storage.get_connection()) as conn:
            row = conn.execute("SELECT device_id, token_hash FROM headsets WHERE token_hash = ?", (wanted,)).fetchone()
        if row and hmac.compare_digest(row["token_hash"], wanted):
            return row["device_id"]
        return None

    # ----- changing -----
    def add(self, device_id: str, name: str, *, model: Optional[str] = None, app_version: Optional[str] = None,
            app_mode: Optional[str] = None) -> tuple[dict[str, Any], str]:
        """Pair (or re-pair) a headset. Returns the record and the new token, which only the headset keeps."""
        token = secrets.token_urlsafe(32)
        with closing(storage.get_connection()) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO headsets (device_id, name, token_hash, session_id, paired_at, model, app_version,"
                " app_mode, last_seen) VALUES (?,?,?,?,?,?,?,?,?)",
                (device_id, name, hash_token(token), secrets.token_urlsafe(12), now_ms(), model, app_version, app_mode, now_ms()))
            conn.commit()
        return self.get(device_id), token

    def remove(self, device_id: str) -> bool:
        with closing(storage.get_connection()) as conn:
            gone = conn.execute("DELETE FROM headsets WHERE device_id = ?", (device_id,)).rowcount
            conn.commit()
        return bool(gone)

    def rename(self, device_id: str, name: str) -> bool:
        with closing(storage.get_connection()) as conn:
            changed = conn.execute("UPDATE headsets SET name = ? WHERE device_id = ?", (name, device_id)).rowcount
            conn.commit()
        return bool(changed)

    def note_seen(self, device_id: str, *, model: Optional[str] = None, app_version: Optional[str] = None,
                  app_mode: Optional[str] = None) -> None:
        with closing(storage.get_connection()) as conn:
            conn.execute(
                "UPDATE headsets SET last_seen = ?, model = COALESCE(?, model), app_version = COALESCE(?, app_version),"
                " app_mode = COALESCE(?, app_mode) WHERE device_id = ?",
                (now_ms(), model, app_version, app_mode, device_id))
            conn.commit()
