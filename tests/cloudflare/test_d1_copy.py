"""src/d1_copy.py in plain Python: D1 is played by a second sqlite3 database. Made-up data, temporary files only."""
import asyncio
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "cloudflare" / "src"))

from d1_copy import D1Copy  # noqa: E402


class FakeD1:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.batches = 0

    async def run(self, statements):
        self.batches += 1
        for sql, args in statements:
            assert None not in args                     # NULLs go into the SQL text, never as bound values
            self.db.execute(sql, args)
        self.db.commit()

    async def query(self, sql):
        return [dict(r) for r in self.db.execute(sql)]


def rows(d1, sql):
    return [tuple(r) for r in d1.db.execute(sql)]


def make_server_db(path):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE participants (id TEXT PRIMARY KEY, name TEXT NOT NULL, va_right TEXT, created_at TEXT)")
    db.execute("CREATE TABLE trials (test_id TEXT NOT NULL, trial INTEGER NOT NULL, attempt INTEGER NOT NULL,"
               " samples INTEGER, PRIMARY KEY (test_id, trial, attempt))")
    db.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT)")
    db.execute("INSERT INTO participants VALUES ('P001', 'Made Up', NULL, '2026-12-04T19:00:00')")
    db.execute("INSERT INTO users VALUES (1, 'admin', 'secret-hash')")
    db.commit()
    return db


def test_rows_reach_d1_and_only_changes_are_sent(tmp_path):
    server = make_server_db(tmp_path / "vfc.db")
    d1 = FakeD1(tmp_path / "d1.sqlite")
    copy = D1Copy(tmp_path / "vfc.db", d1)
    assert asyncio.run(copy.push()) == 1
    assert rows(d1, "SELECT id, name, va_right FROM participants") == [("P001", "Made Up", None)]
    assert not d1.db.execute("SELECT name FROM sqlite_master WHERE name = 'users'").fetchall()   # never copied

    server.execute("INSERT INTO participants VALUES ('P002', 'New Patient', '6/6', '2026-12-04T19:05:00')")
    server.execute("INSERT INTO trials VALUES ('P002-x', 1, 1, 1400)")
    server.commit()
    assert asyncio.run(copy.push()) == 2                                  # only the new rows
    assert asyncio.run(copy.push()) == 0
    server.execute("UPDATE participants SET name = 'Renamed' WHERE id = 'P001'")
    server.execute("DELETE FROM trials")
    server.commit()
    assert asyncio.run(copy.push()) == 2
    assert rows(d1, "SELECT id, name FROM participants ORDER BY id") == [("P001", "Renamed"), ("P002", "New Patient")]
    assert d1.db.execute("SELECT COUNT(*) FROM trials").fetchone()[0] == 0
    counts = asyncio.run(copy.counts())
    assert counts["d1"]["participants"] == counts["server"]["participants"] == 2


def test_an_older_d1_table_gets_the_new_columns(tmp_path):
    make_server_db(tmp_path / "vfc.db")
    d1 = FakeD1(tmp_path / "d1.sqlite")
    d1.db.execute("CREATE TABLE participants (id TEXT PRIMARY KEY, name TEXT NOT NULL)")   # from an old schema.sql
    copy = D1Copy(tmp_path / "vfc.db", d1)
    asyncio.run(copy.push())
    assert d1.db.execute("SELECT created_at FROM participants").fetchone()[0] == "2026-12-04T19:00:00"
