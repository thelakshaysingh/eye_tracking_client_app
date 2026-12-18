"""Copies the study's tables from the server's database (vfc.db) into the D1 database `vfc-db` (Cloudflare, 4 Dec 2026).

The server keeps working on its own SQLite file (fast, and the same code as the laptop). After every change,
push() writes the new, changed and deleted rows of these tables into D1, so D1 always holds the same participants,
sessions and trial records, and can be queried from the dashboard (D1 -> vfc-db -> Console) or the terminal:

    uv run pywrangler d1 execute vfc-db --remote --command "SELECT id, name, created_at FROM participants"

D1 is a copy: the server never reads from it. On the first change after Cloudflare loads the server, every row is
written again (INSERT OR REPLACE, so nothing is duplicated); after that only the rows that changed.
"""
from __future__ import annotations

import sqlite3

# Copied: the study's data. Not copied: users and logins (password hashes, sign-in tokens) and headsets (device keys).
TABLES = ["participants", "tests", "attempts", "segments", "events", "trials"]
BATCH = 50


def literal_free(sql_cols: list[str], table: str, row: tuple) -> tuple[str, list]:
    """INSERT OR REPLACE with NULL written into the SQL (D1 refuses a bound Python None, which arrives as undefined)."""
    marks, args = [], []
    for value in row:
        if value is None:
            marks.append("NULL")
        else:
            marks.append("?")
            args.append(value)
    cols = ", ".join(f'"{c}"' for c in sql_cols)
    return f'INSERT OR REPLACE INTO "{table}" ({cols}) VALUES ({", ".join(marks)})', args


class D1Copy:
    """`d1` is an async adapter: await d1.run([(sql, args), ...]) runs them as one batch;
    await d1.query(sql) -> list of dict rows. D1Adapter below on Cloudflare, sqlite3 in the tests."""

    def __init__(self, db_path, d1):
        self.db_path = db_path
        self.d1 = d1
        self.ready: set[str] = set()                 # tables whose D1 schema was checked since start
        self.copied: dict[str, dict] = {}            # table -> {primary key: row} as last written to D1

    def _local(self):
        conn = sqlite3.connect(self.db_path)
        try:
            found = {}
            for table in TABLES:
                ddl = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
                if not ddl:
                    continue
                info = conn.execute(f'PRAGMA table_info("{table}")').fetchall()   # cid, name, type, notnull, dflt, pk
                cols = [c[1] for c in info]
                pk = [c[1] for c in sorted(info, key=lambda c: c[5]) if c[5] > 0] or cols
                key_at = [cols.index(k) for k in pk]
                rows = {tuple(r[i] for i in key_at): tuple(r) for r in conn.execute(f'SELECT * FROM "{table}"')}
                found[table] = (ddl[0], cols, info, pk, rows)
            return found
        finally:
            conn.close()

    async def _prepare(self, table, ddl, info) -> None:
        """Create the table in D1 like the local one, or add columns that D1's older copy lacks."""
        ddl = ddl.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1) if "IF NOT EXISTS" not in ddl else ddl
        await self.d1.run([(ddl, [])])
        have = {r["name"] for r in await self.d1.query(f'PRAGMA table_info("{table}")')}
        adds = [(f'ALTER TABLE "{table}" ADD COLUMN "{c[1]}" {c[2] or ""}'.rstrip(), []) for c in info if c[1] not in have]
        if adds:
            await self.d1.run(adds)
        self.ready.add(table)

    async def push(self) -> int:
        """Write what changed since the last push. Returns the number of rows written or deleted."""
        total = 0
        for table, (ddl, cols, info, pk, rows) in self._local().items():
            if table not in self.ready:
                await self._prepare(table, ddl, info)
            before = self.copied.get(table, {})
            work = [literal_free(cols, table, row) for key, row in rows.items() if before.get(key) != row]
            for key in before.keys() - rows.keys():
                where = " AND ".join(f'"{k}" = ?' for k in pk)
                work.append((f'DELETE FROM "{table}" WHERE {where}', list(key)))
            for i in range(0, len(work), BATCH):
                await self.d1.run(work[i:i + BATCH])
            self.copied[table] = rows
            total += len(work)
        return total

    async def counts(self) -> dict:
        """Rows per table in D1 and in the server's database, to check the copy."""
        local = {t: len(v[4]) for t, v in self._local().items()}
        remote = {}
        for table in local:
            try:
                remote[table] = (await self.d1.query(f'SELECT COUNT(*) AS n FROM "{table}"'))[0]["n"]
            except Exception as err:                 # table not created yet, or D1 unreachable
                remote[table] = f"error: {err}"
        return {"server": local, "d1": remote}


class D1Adapter:
    """env.DB (a D1 binding) as the async adapter D1Copy expects (Cloudflare only)."""

    def __init__(self, db):
        self.db = db

    async def run(self, statements) -> None:
        # env.DB is the workers SDK's binding wrapper: prepare() returns Python wrappers, and batch() unwraps a plain
        # Python list of them itself. to_js(list) here would hand D1 borrowed proxies that Pyodide destroys first
        # ("This borrowed proxy was automatically destroyed at the end of a generator").
        prepared = [self.db.prepare(sql).bind(*args) if args else self.db.prepare(sql) for sql, args in statements]
        await self.db.batch(prepared)

    async def query(self, sql) -> list[dict]:
        result = await self.db.prepare(sql).all()
        rows = result.results
        rows = rows.to_py() if hasattr(rows, "to_py") else rows
        return [dict(r) if not isinstance(r, dict) and hasattr(r, "keys") else r for r in rows]
