"""What the `monitor` command on the server shows (29 Dec 2026): tools/monitor.py reads GET /api/monitor once a second.

  - Watch counts the website's requests in memory: the last 500 (time, result, speed, who, address, page), and a count for
    every minute of the last hour. Nothing of this is written to a file or the database; a restart empties it.
  - /api/monitor answers only when VFC_MONITOR=1 is set (deploy/azure/vfc.service), and only to a program on the same machine
    that did not come through the web server (Caddy adds X-Forwarded-For). Everyone else gets the usual 404.
  - View only. Participants are IDs, never names; report file names and anything after "?" in an address are left out.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from collections import deque
from contextlib import closing
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request

import storage
from . import uploads
from .hub import HeadsetHub

KEEP_REQUESTS = 500
KEEP_NEWS = 200
RECORDINGS = 20                 # newest recordings sent to the monitor
EVENTS = 150                    # newest log lines sent to the monitor
SLOW_PARTS_S = 5                # the database and the disk are read this often, only while a monitor is open
POOR_GAZE = 80                  # valid gaze % under this is marked, as on the website (static/js/record.js)
FORWARDED = ("x-forwarded-for", "x-forwarded-host", "forwarded", "x-real-ip", "cf-connecting-ip")
OWN_PATH = "/api/monitor"
CHECKER = b"vfc-monitor"        # the monitor's own health checks are not counted
QUIET_EVENTS = {"attempt"}      # every finished test also gives "file received"
SAID_BY_SESSION = ("Started a ", "Reopened a ")      # account log lines that the session's own log has too


def clean_path(path: str) -> str:
    """A path safe to print in a terminal, without report names (they can hold a person's name)."""
    path = re.sub(r"(/reports/).+", r"\1…", path)
    path = re.sub(r"(/api/tests/[^/-]{1,20})[^/]*", r"\1…", path)          # P004-20261130-151204-3fa9 -> P004…
    path = re.sub(r"(/api/headsets/)[^/]+", r"\1…", path)
    return "".join(c if c.isprintable() else "?" for c in path[:120])


class Watch:
    def __init__(self) -> None:
        self.started = time.time()
        self.requests: deque[dict[str, Any]] = deque(maxlen=KEEP_REQUESTS)
        self.minutes: dict[int, dict[str, Any]] = {}
        self.errors: deque[float] = deque(maxlen=1000)      # times of answers 500 and up
        self.news: deque[dict[str, Any]] = deque(maxlen=KEEP_NEWS)
        self._slow: dict[str, Any] = {}
        self._slow_at = 0.0
        self._empty_rows: dict[tuple, int] = {}
        self._lock = threading.Lock()

    # ----- what happens -----
    def say(self, event: str, text: str, level: str = "") -> None:
        """A line for Activity that no log keeps: headsets connecting, wrong passwords."""
        last = self.news[-1] if self.news else None
        if last and (last["event"], last["text"]) == (event, text):
            last["at"], last["times"] = storage.now(), last["times"] + 1
        else:
            self.news.append({"at": storage.now(), "event": event, "text": text, "level": level, "times": 1})

    def note_request(self, scope: dict[str, Any], status: int, seconds: float) -> None:
        at, path = time.time(), scope.get("path", "")
        if path == OWN_PATH or (path == "/api/health" and dict(scope.get("headers") or ()).get(b"user-agent") == CHECKER):
            return
        address = (scope.get("client") or ("?",))[0]
        ms = round(seconds * 1000)
        entry = {"at": at, "status": status, "ms": ms, "who": scope.get("state", {}).get("who"), "address": str(address),
                 "method": scope.get("method", "?"), "path": clean_path(path)}
        self.requests.append(entry)
        minute = int(at // 60)
        if minute not in self.minutes:
            for old in [m for m in self.minutes if m < minute - 60]:
                del self.minutes[old]
            self.minutes[minute] = {"count": 0, "ms": 0, "failed": 0, "slowest": None}
        box = self.minutes[minute]
        box["count"] += 1
        box["ms"] += ms
        box["failed"] += status >= 400
        if box["slowest"] is None or ms > box["slowest"]["ms"]:
            box["slowest"] = entry
        if status >= 500:
            self.errors.append(at)
            self.say("server error", f"{entry['method']} {entry['path']}", "bad")
        if path == "/api/login" and status in (401, 429):
            self.say("wrong password" if status == 401 else "sign-in blocked", f"from {address}", "bad")

    # ----- what the monitor asks for -----
    def traffic(self) -> dict[str, Any]:
        now = int(time.time() // 60)
        boxes = {m: b for m, b in list(self.minutes.items()) if m > now - 60}
        last = [boxes[m] for m in (now, now - 1) if m in boxes]
        count = sum(b["count"] for b in last)
        slowest = max((b["slowest"] for b in boxes.values()), key=lambda e: e["ms"], default=None)
        minute_ago = time.time() - 60
        return {"minutes": [boxes[m]["count"] if m in boxes else 0 for m in range(now - 59, now + 1)],
                "lastMinute": sum(r["at"] >= minute_ago for r in list(self.requests)),
                "averageMs": round(sum(b["ms"] for b in last) / count) if count else None,
                "failed": sum(b["failed"] for b in boxes.values()),
                "slowest": {k: slowest[k] for k in ("ms", "method", "path")} if slowest else None}

    def request_list(self, names: dict[str, str]) -> list[dict[str, Any]]:
        out = []
        for r in reversed(list(self.requests)):
            who = r["who"]
            if who and who.startswith("headset:"):
                who = names.get(who[8:], "headset")
            out.append({**r, "at": storage.local_from_timestamp(r["at"]).strftime("%H:%M:%S"), "who": who})
        return out

    def slow_parts(self, hub: HeadsetHub) -> dict[str, Any]:
        with self._lock:
            if time.monotonic() - self._slow_at > SLOW_PARTS_S or not self._slow:
                self._slow = self.read_slow_parts(hub)
                self._slow_at = time.monotonic()
            return self._slow

    def read_slow_parts(self, hub: HeadsetHub) -> dict[str, Any]:
        with closing(storage.get_connection()) as conn:
            begun = time.perf_counter()
            conn.execute("SELECT 1").fetchone()
            db_ms = round((time.perf_counter() - begun) * 1000, 1)
            signed_in = [r["username"] for r in conn.execute("SELECT username FROM signins WHERE expires > ? ORDER BY last_seen DESC",
                                                             (time.time(),)).fetchall()]
            files = conn.execute("SELECT COUNT(*) AS n, SUM(bytes) AS size FROM trials").fetchone()
            newest = [dict(r) for r in conn.execute(
                "SELECT r.test_id, r.trial, r.samples, r.valid_percent, r.path, r.received_at, r.rate_hz, t.participant_id"
                " FROM trials r LEFT JOIN tests t ON t.test_id = r.test_id ORDER BY r.received_at DESC LIMIT ?", (RECORDINGS,)).fetchall()]
            events = [dict(r) for r in conn.execute(
                "SELECT e.at, e.event, e.by_user, e.details, t.participant_id FROM events e LEFT JOIN tests t ON t.test_id = e.test_id"
                " ORDER BY e.id DESC LIMIT ?", (EVENTS,)).fetchall()]
            account = [dict(r) for r in conn.execute("SELECT at, by_user, action, details FROM audit ORDER BY id DESC LIMIT ?",
                                                     (EVENTS,)).fetchall()]
            poor: dict[str, list[int]] = {}
            for run in list(hub.runs.values()):
                rows = conn.execute("SELECT trial FROM trials WHERE test_id = ? AND valid_percent < ?", (run.test_id, POOR_GAZE)).fetchall()
                poor[run.test_id] = [r["trial"] for r in rows]
        disk = shutil.disk_usage(storage.DATA_DIR)
        return {"databaseMs": db_ms, "signedIn": signed_in, "files": int(files["n"]), "bytes": int(files["size"] or 0),
                "disk": {"used": disk.used, "free": disk.free, "total": disk.used + disk.free},
                "records": hub.store.all(), "doctors": storage.doctors_by_participant(), "poor": poor,
                "recordings": [self.recording(r) for r in newest],
                "log": [line for line in map(event_line, events) if line] + [line for line in map(account_line, account) if line]}

    def recording(self, row: dict[str, Any]) -> dict[str, Any]:
        path, model = row["path"], None                  # model: rows without gaze in the model's file; None = there is no file
        if path.startswith("doctors/"):
            file = storage.DATA_DIR / "model_input" / path.removeprefix("doctors/")
            try:
                key = (path, file.stat().st_mtime_ns)
                if key not in self._empty_rows:
                    if len(self._empty_rows) > 200:
                        self._empty_rows.clear()
                    self._empty_rows[key] = file.read_bytes().split(b"\n").count(b",")
                model = self._empty_rows[key]
            except OSError:
                pass
        return {"at": row["received_at"], "id": row["participant_id"] or "–", "test": path.rsplit("/", 1)[-1].removesuffix(".csv"),
                "rows": row["samples"], "short": uploads.is_short(row["samples"], row["rate_hz"]), "valid": row["valid_percent"],
                "modelEmpty": model}

    def snapshot(self, hub: HeadsetHub) -> dict[str, Any]:
        slow = self.slow_parts(hub)
        sessions, idle = [], []
        for record in slow["records"]:
            view, seen, run = hub.view(record), hub.seen.get(record["device_id"]), hub.runs.get(record["device_id"])
            about = {k: view[k] for k in ("name", "online", "battery", "appVersion")}
            if not run and (view["status"] == "login" or not view["online"]):
                idle.append({**about, "lastSeen": storage.local_from_timestamp(view["lastSeen"] / 1000).isoformat(timespec="minutes")
                             if view["lastSeen"] else None})
                continue
            pid = run.participant if run else view["participant"]
            known = pid in slow["doctors"]               # a name typed on the headset is not one of our IDs: not shown
            since = seen.since if seen else None
            sessions.append({**about, "id": pid if known else None, "doctor": slow["doctors"].get(pid) or None, "status": view["status"],
                             "pauseReason": view["pauseReason"], "phase": view["phase"], "trial": view["trial"], "total": view["total"],
                             "seconds": max(0, round(time.time() - since / 1000)) if since and view["status"] == "running" else None,
                             "plan": [{"trial": i["trial"], "eye": i.get("eye"), "kind": i.get("kind"), "test": i.get("test"), "result": result}
                                      for i, result in zip(view["plan"], view["results"])],
                             "poor": slow["poor"].get(view["testId"], [])})
        log = sorted(slow["log"] + [dict(n) for n in list(self.news)], key=lambda line: line["at"], reverse=True)
        names = {r["device_id"]: r["name"] for r in slow["records"]}
        day_ago = time.time() - 86400
        return {"now": storage.now(), "upSeconds": round(time.time() - self.started), "memoryMb": memory_mb(),
                "sessions": sessions, "headsets": idle, "traffic": self.traffic(), "requests": self.request_list(names),
                "errors": sum(t >= day_ago for t in list(self.errors)), "log": log[:EVENTS],
                **{k: slow[k] for k in ("databaseMs", "signedIn", "files", "bytes", "disk", "recordings")}}


def event_line(e: dict[str, Any]) -> Optional[dict[str, Any]]:
    """One line of a session's log, in short. Reasons that a doctor typed are not repeated here."""
    more, event, level = json.loads(e["details"]) if e["details"] else {}, e["event"], ""
    text = e["participant_id"] or ""
    if event in QUIET_EVENTS and more.get("outcome") == "ok":
        return None
    if event == "attempt":
        event, text = f"test {more.get('outcome')}", f"{text} test {more.get('trial')}"
    elif event in ("file received", "file not kept"):
        valid = more.get("validPercent")
        text += f" {str(more.get('file') or '').removesuffix('.csv')}, {valid}% valid"
        level = "warn" if event == "file not kept" or (valid is not None and valid < POOR_GAZE) else "file"
    elif "started" in event or "reopened" in event:
        level = "good"
    elif event == "paused" or "interrupted" in event or "cancel" in event:
        level = "warn"
    if e["by_user"]:
        text += f" by {e['by_user']}"
    return {"at": e["at"], "event": event, "text": text, "level": level, "times": 1}


def account_line(a: dict[str, Any]) -> Optional[dict[str, Any]]:
    if a["action"] == "Session" and a["details"].startswith(SAID_BY_SESSION):
        return None
    level = "bad" if "wrong passwords" in a["details"] else ""
    return {"at": a["at"], "event": a["action"].lower(), "text": a["details"] + (f" ({a['by_user']})" if a["by_user"] else ""),
            "level": level, "times": 1}


def memory_mb() -> Optional[int]:
    try:
        with open("/proc/self/status") as f:
            return round(int(next(line for line in f if line.startswith("VmRSS")).split()[1]) / 1024)
    except (OSError, StopIteration):
        return None                                  # not Linux


class CountRequests:
    """Times every website request for Watch. It looks at nothing in the request or answer but the first line and the result."""

    def __init__(self, app, watch: Watch) -> None:
        self.app, self.watch = app, watch

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        scope.setdefault("state", {})                # accounts.require_user and the upload route write who it was here
        begun, status = time.perf_counter(), 500     # an error that nobody caught becomes a 500 further out

        async def note_status(message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, note_status)
        finally:
            try:
                self.watch.note_request(scope, status, time.perf_counter() - begun)
            except Exception as err:                 # counting must never cost a request
                print(f"[monitor] request not counted: {err!r}", flush=True)


def from_this_machine(request: Request) -> bool:
    return (os.environ.get("VFC_MONITOR", "").strip() == "1" and request.client is not None
            and request.client.host in ("127.0.0.1", "::1") and not any(h in request.headers for h in FORWARDED))


def create_router(watch: Watch, hub: HeadsetHub) -> APIRouter:
    router = APIRouter()

    @router.get(OWN_PATH, include_in_schema=False)
    def monitor(request: Request):
        if not from_this_machine(request):
            raise HTTPException(404, "Not Found")
        return watch.snapshot(hub)

    return router
