"""Copy the tables of a SQLite vfc.db into the PostgreSQL database named by DATABASE_URL (Azure, 12 Dec 2026).

    DATABASE_URL=postgresql://...?...sslmode=require  .venv/bin/python deploy/azure/copy_to_postgres.py data/vfc.db

Made-up participant data only: real data needs ethics and data-protection approval before it goes to a cloud server.
Rows that are already there (same primary key) are left as they are, so it is safe to run twice.
The trial CSV files are not in the database: copy data/uploads/ and data/reports/ to the server's VFC_DATA_DIR.
"""
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]          # the repo: deploy/azure/ is two levels down
sys.path.insert(0, str(HERE))

import db  # noqa: E402

TABLES = ["users", "participants", "tests", "attempts", "segments", "events", "trials", "headsets"]


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    if not db.using_postgres():
        sys.exit("Set DATABASE_URL to the PostgreSQL database first.")
    source = sqlite3.connect(sys.argv[1])
    source.row_factory = sqlite3.Row

    import storage
    from relay import devices, uploads
    storage.init_db()                 # the same tables the server makes
    uploads.ensure_tables()
    devices.ensure_table()

    with closing(storage.get_connection()) as target:
        have = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for table in TABLES:
            if table not in have:
                continue
            target_columns = {r["name"] for r in target.execute(f"PRAGMA table_info({table})")}
            rows = source.execute(f"SELECT * FROM {table}").fetchall()
            copied, refused = 0, []
            for row in rows:
                columns = [c for c in row.keys() if c in target_columns]
                marks = ", ".join("?" for _ in columns)
                try:
                    cur = target.execute(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({marks}) ON CONFLICT DO NOTHING",
                                         [row[c] for c in columns])
                    copied += max(cur.rowcount, 0)
                except db.IntegrityError as e:     # SQLite never checked foreign keys: e.g. a test of a deleted participant
                    refused.append(f"{dict(row).get('test_id') or dict(row).get('id')}: {str(e).splitlines()[-1]}")
            print(f"{table}: {copied} of {len(rows)} rows copied" + (f", {len(refused)} refused" if refused else ""))
            for line in refused[:5]:
                print("   ", line)
        # events.id is generated: move the counter past the copied ids
        target.execute("SELECT setval(pg_get_serial_sequence('events', 'id'), COALESCE((SELECT MAX(id) FROM events), 0) + 1, false)")
        target.execute("SELECT setval(pg_get_serial_sequence('users', 'id'), COALESCE((SELECT MAX(id) FROM users), 0) + 1, false)")


if __name__ == "__main__":
    main()
