"""Cloudflare Python Worker for VFC Analyser (stage 2, 4 Dec 2026): the whole laptop server runs on Cloudflare.

  Browser / Quest ──> Default (this Worker) ──> VfcServer, one Durable Object named "lab"
                                                 runs app.py (FastAPI) exactly as on the laptop:
                                                 the website's API, sign-in, the headset socket /ws and uploads.

The website's files (index.html, /static/...) never reach Python: Cloudflare's asset CDN serves them (wrangler.toml).
app.py, storage.py, datafiles.py and relay/ are copied into src/ by tools/build_assets.py before each dev/deploy.

Why one Durable Object: the headset hub keeps live sockets and test state in memory, and the server uses SQLite and
files. A Durable Object is a single long-lived copy with its own storage, so all of that keeps working. Its in-memory
data folder is saved to the object's storage by cloud_mirror.py after every request (and every 2 s while a headset
is connected) and restored when Cloudflare loads the object again.

Worker settings (dashboard: Settings -> Variables and Secrets, or .dev.vars for `uv run pywrangler dev`):
  VFC_ADMIN_USER, VFC_ADMIN_PASSWORD  secrets: the sign-in (applied at every start, like credentials.json)
  UPLOAD_TOKEN                        secret: the shared upload token (optional; paired headsets use their own)
  DB                                  D1 binding (wrangler.toml): gets a copy of participants, tests, trials (d1_copy.py)
  VFC_OLD_DATA_DOCTOR                 optional: who gets the participants from before doctor accounts (default doctor1)
  VFC_UTC_OFFSET_MIN                  var in wrangler.toml: 330 = India time for dates and test IDs
"""
import asyncio
import json
import os
from http.cookies import SimpleCookie
from urllib.parse import urlparse

from workers import DurableObject, Response, WorkerEntrypoint, asgi

DATA_DIR = "/tmp/vfc-data"
CREDENTIALS = "/tmp/vfc-credentials.json"     # outside DATA_DIR, so it is never saved to storage
SYNC_EVERY_S = 2


def run_threads_inline():
    """Pyodide cannot start threads, but FastAPI runs plain `def` endpoints (and file reads) through anyio's thread
    pool ("RuntimeError: can't start new thread"). Run that work directly instead; the object handles one thing at a
    time anyway. Starlette and anyio look up anyio.to_thread.run_sync at call time, so replacing it here is enough."""
    import anyio.to_thread

    async def run_sync(func, *args, abandon_on_cancel=False, cancellable=None, limiter=None):
        return func(*args)

    anyio.to_thread.run_sync = run_sync


def setting(env, name: str) -> str:
    try:
        value = getattr(env, name)
    except AttributeError:
        return ""
    return "" if value is None else str(value)


class VfcServer(DurableObject):
    def __init__(self, ctx, env):
        super().__init__(ctx, env)
        self.ctx, self.env = ctx, env
        self.server = None          # the app module (app.py)
        self.mirror = None
        self.d1 = None              # d1_copy.D1Copy when the Worker has the D1 binding DB
        self.d1_lock = asyncio.Lock()
        self.sync_task = None

    def start(self):
        """First request after Cloudflare loaded this object: restore the data folder, then import the server."""
        if self.server is not None:
            return
        os.environ["VFC_DATA_DIR"] = DATA_DIR
        os.environ["VFC_UTC_OFFSET_MIN"] = setting(self.env, "VFC_UTC_OFFSET_MIN") or "330"
        os.environ["VFC_ZIP_REPORTS_MB"] = "15"        # a session ZIP is built in memory, and this object has 128 MB
        if setting(self.env, "VFC_OLD_DATA_DOCTOR"):
            os.environ["VFC_OLD_DATA_DOCTOR"] = setting(self.env, "VFC_OLD_DATA_DOCTOR")
        token = setting(self.env, "UPLOAD_TOKEN")
        if token:
            os.environ["VFC_UPLOAD_TOKEN"] = token
        user, password = setting(self.env, "VFC_ADMIN_USER"), setting(self.env, "VFC_ADMIN_PASSWORD")
        if user and password:
            with open(CREDENTIALS, "w") as f:
                json.dump({"username": user, "password": password}, f)
            os.environ["VFC_CREDENTIALS_FILE"] = CREDENTIALS

        run_threads_inline()
        import datafiles
        from cloud_mirror import DoSql, Mirror

        self.mirror = Mirror(DoSql(self.ctx.storage.sql), DATA_DIR)
        restored = self.mirror.restore()
        datafiles.use(self.mirror)

        import app as server         # runs accounts.prepare() and close_open_segments() on the restored data

        self.server = server
        self.mirror.sync()
        if getattr(self.env, "DB", None) is not None:
            from d1_copy import D1Adapter, D1Copy
            self.d1 = D1Copy(os.path.join(DATA_DIR, "vfc.db"), D1Adapter(self.env.DB))
        print(f"[vfc] started: {restored} files restored from storage; D1 copy {'on' if self.d1 else 'off'}", flush=True)

    async def save(self):
        """Save changed files to the object's storage, then copy changed rows to D1 (participants, tests, trials...)."""
        if self.mirror.sync() and self.d1 is not None:
            async with self.d1_lock:
                try:
                    written = await self.d1.push()
                    if written:
                        print(f"[vfc] D1: {written} rows written", flush=True)
                except Exception as err:          # D1 trouble must never break the study; the next change retries
                    self.d1.copied.clear()
                    self.d1.ready.clear()
                    print(f"[vfc] D1 copy failed: {err}", flush=True)

    async def d1_status(self, request):
        """GET /api/d1-status (the admin only): rows per table in D1 and in the server's database."""
        import accounts
        cookie = SimpleCookie(request.headers.get("cookie") or "")
        token = cookie["session"].value if "session" in cookie else None
        user = accounts.signed_in(token)
        if not user or user["role"] != "admin":
            return Response(json.dumps({"detail": "Sign in as the admin first"}), status=401, headers={"content-type": "application/json"})
        if self.d1 is None:
            body = {"d1": "not connected: add the D1 binding DB in wrangler.toml"}
        else:
            await self.save()
            body = await self.d1.counts()
        return Response(json.dumps(body, indent=1), headers={"content-type": "application/json"})

    async def fetch(self, request):
        self.start()
        if urlparse(str(request.url)).path == "/api/d1-status":
            return await self.d1_status(request)
        try:
            if (request.headers.get("upgrade") or "").lower() == "websocket":
                response = await asgi.websocket(self.server.app, request, self.env)
                self.keep_syncing()
                return response
            return await asgi.fetch(self.server.app, request, self.env)
        finally:
            await self.save()

    def keep_syncing(self):
        if self.sync_task is None or self.sync_task.done():
            self.sync_task = asyncio.ensure_future(self.sync_while_connected())

    async def sync_while_connected(self):
        """Headset messages change the data outside HTTP requests, so save every few seconds while one is connected."""
        quiet = 0
        while quiet < 3:
            await asyncio.sleep(SYNC_EVERY_S)
            try:
                await self.save()
            except Exception as err:          # keep going; the next round tries again
                print(f"[vfc] sync failed: {err}", flush=True)
            quiet = 0 if self.server.hub.live else quiet + 1


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        # /api/* and /ws come here (wrangler.toml run_worker_first); everything goes to the one "lab" object.
        stub = self.env.VFC.getByName("lab")
        return await stub.fetch(request)
