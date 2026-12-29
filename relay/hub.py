"""The headset side of the relay: one object that knows every headset (PROTOCOL.md §1-6).

A headset connects to  /ws?role=device&deviceId=<id>  and stays connected. This file:
  - checks the deviceId and waits up to 10 s for `device.hello`
  - recognises a paired headset by its token, or keeps giving it fresh pairing codes
  - keeps the last `state` each headset reported (shown even while it is offline)
  - sends the website's commands and waits for the headset's ack or error
  - follows the running test (trial.completed, test.completed, test.cancelled) and saves it to `tests`

Ported from vr-vision-console/app/headsets.py. The difference: the website here polls REST routes
(relay/control.py) instead of holding its own socket, so a command waits for its reply here.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from fastapi import WebSocket, WebSocketDisconnect

import storage
from . import protocol as p
from . import uploads
from .devices import DeviceStore, now_ms
from .pairing import PairingCodes

log = logging.getLogger("vfc.hub")

CLOSE_REPLACED = 4000       # the same deviceId connected again
CLOSE_NO_HELLO = 4001
CLOSE_BAD_HELLO = 4002


@dataclass
class Settings:
    hello_timeout_s: float = 10.0
    pair_code_ttl_s: float = 300.0
    max_wrong_codes: int = 5
    wrong_code_window_s: float = 300.0
    reply_timeout_s: float = 5.0        # how long a command waits for the headset's ack/error
    ready_timeout_s: float = 20.0       # patient.assign -> state test/idle (about 3 s on a Quest)


class PairError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class CommandError(Exception):
    """A command the headset refused, or that never got an answer."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


@dataclass
class Connection:
    device_id: str
    socket: WebSocket
    paired: bool = False
    session_id: Optional[str] = None
    code_task: Optional[asyncio.Task] = None
    code: Optional[str] = None          # the code shown now (for the server log only)

    async def send(self, message: dict[str, Any]) -> bool:
        try:
            await self.socket.send_text(p.encode(message))
            return True
        except Exception:               # the socket closed under us; the read loop will notice
            return False


@dataclass
class Seen:
    """What we know about a headset, connected or not (memory only)."""
    model: Optional[str] = None
    app_version: Optional[str] = None
    app_mode: Optional[str] = None
    battery: Optional[float] = None
    state: Optional[dict[str, Any]] = None
    state_at: Optional[int] = None
    since: Optional[int] = None         # when it began what it does now (this test, this attempt)


@dataclass
class Run:
    """The test a headset is running, as the server knows it. It stays open after test.completed, while the
    headset is in review and chosen tests are repeated, until the session ends (the headset goes back to login)."""
    test_id: str
    participant: str
    eye: str
    trials: int
    plan: list[dict[str, Any]] = field(default_factory=list)  # [{trial, eye, test, kind, trajectoryId}]
    attempts: dict[int, list[str]] = field(default_factory=dict)   # trial -> outcomes in attempt order
    finished: Optional[str] = None                            # completed | cancelled (the main run)
    segment: int = 1                                          # 1 = main run; 2.. = a later fill-in of this session

    def final(self, trial: int) -> str:
        """ok if any attempt was ok, else the last skip, else - (not run yet)."""
        tries = self.attempts.get(trial, [])
        if "ok" in tries:
            return "ok"
        return next((t for t in reversed(tries) if t != "repeated"), "-")

    def result_list(self) -> list[str]:
        if self.plan:
            return [self.final(item["trial"]) for item in self.plan]
        last = max(self.attempts, default=0)
        return [self.final(n) for n in range(1, last + 1)]


# The website's words for a headset's scene/status.
def page_status(state: Optional[dict[str, Any]]) -> str:
    if not state:
        return "login"
    if state["scene"] in ("login", "loading"):
        return state["scene"]
    return "ready" if state["status"] == "idle" else state["status"]


class HeadsetHub:
    def __init__(self, settings: Optional[Settings] = None, store: Optional[DeviceStore] = None):
        self.settings = settings or Settings()
        self.store = store or DeviceStore()
        self.codes = PairingCodes(self.settings.pair_code_ttl_s, self.settings.max_wrong_codes,
                                  self.settings.wrong_code_window_s)
        self.live: dict[str, Connection] = {}
        self.seen: dict[str, Seen] = {}
        self.runs: dict[str, Run] = {}
        self.say: Callable[..., None] = lambda *_: None                # tells the server's `monitor` (relay/watch.py)
        self._replies: dict[str, asyncio.Future] = {}                  # command id -> future(message)
        self._state_waits: list[tuple[str, Callable[[dict], bool], asyncio.Future]] = []

    # ------------------------------------------------------------------
    # One headset connection, from accept to close
    # ------------------------------------------------------------------
    async def serve(self, ws: WebSocket, device_id: str) -> None:
        await ws.accept()
        old = self.live.get(device_id)
        conn = Connection(device_id, ws)
        self.live[device_id] = conn
        if old is not None:
            with contextlib.suppress(Exception):
                await old.socket.close(CLOSE_REPLACED, "replaced by a newer connection")
        try:
            if not await self._hello(conn):
                return
            while True:
                await self._handle(conn, await ws.receive_text())
        except WebSocketDisconnect:
            pass
        finally:
            self._closed(conn)

    async def _hello(self, conn: Connection) -> bool:
        try:
            raw = await asyncio.wait_for(conn.socket.receive_text(), self.settings.hello_timeout_s)
        except asyncio.TimeoutError:
            await conn.socket.close(CLOSE_NO_HELLO, "no device.hello within 10 s")
            return False
        try:
            envelope, hello = p.parse(raw, {"device.hello": p.DeviceHello})
        except p.ProtocolError as err:
            await conn.send(p.make_error(err.code, f"The first message must be device.hello. {err.message}", err.reply_to))
            await conn.socket.close(CLOSE_BAD_HELLO, "expected device.hello")
            return False
        if hello.deviceId != conn.device_id:
            await conn.send(p.make_error(p.ErrorCode.INVALID_MESSAGE, "deviceId differs from the one in the URL", envelope.id))
            await conn.socket.close(CLOSE_BAD_HELLO, "deviceId mismatch")
            return False

        seen = self.seen.setdefault(conn.device_id, Seen())
        seen.model, seen.app_version, seen.app_mode, seen.battery = hello.model, hello.appVersion, hello.appMode, hello.battery

        if self.store.token_matches(conn.device_id, hello.deviceToken):
            record = self.store.get(conn.device_id)
            conn.paired, conn.session_id = True, record["session_id"]
            self.store.note_seen(conn.device_id, model=hello.model, app_version=hello.appVersion, app_mode=hello.appMode)
            await conn.send(p.make("session.paired", {}, conn.session_id))
            await self.send_info(conn.device_id)
            log.info("headset %s reconnected (%s)", conn.device_id, record["name"])
            self.say("headset connected", record["name"], "good")
        else:
            if hello.deviceToken:
                await conn.send(p.make_error(p.ErrorCode.NOT_PAIRED, "This headset's token is no longer valid; pair it again", envelope.id))
            self._start_codes(conn)
            log.info("headset %s connected, waiting to be paired", conn.device_id)
        return True

    async def _handle(self, conn: Connection, raw: str) -> None:
        try:
            envelope, payload = p.parse(raw, p.HEADSET_SENDS)
        except p.ProtocolError as err:
            await conn.send(p.make_error(err.code, err.message, err.reply_to, conn.session_id))
            return
        type_ = envelope.type
        if not conn.paired and type_ not in p.ALLOWED_BEFORE_PAIRING:
            await conn.send(p.make_error(p.ErrorCode.NOT_PAIRED, "Pair this headset first", envelope.id))
            return

        seen = self.seen.setdefault(conn.device_id, Seen())
        if type_ == "device.hello":                    # a repeat hello: just refresh the battery
            seen.battery = payload.battery
        elif type_ == "state":
            old, new = seen.state or {}, payload.model_dump()
            if any(old.get(k) != new.get(k) for k in ("status", "testId", "trial", "attempt")):
                seen.since = now_ms()
            seen.state, seen.state_at, seen.battery = new, now_ms(), payload.battery
            if conn.paired:
                self._state_changed(conn.device_id, seen.state)
        elif type_ in ("ack", "error"):
            future = self._replies.pop(payload.replyTo or "", None)
            if future and not future.done():
                future.set_result({"type": type_, "payload": payload.model_dump()})
            elif type_ == "error":
                log.warning("headset %s error: %s %s", conn.device_id, payload.code, payload.message)
        elif type_ == "trial.completed":
            run = self.runs.get(conn.device_id)
            if run and run.test_id == payload.testId:
                run.attempts.setdefault(payload.trial, []).append(payload.outcome)
                phase = (seen.state or {}).get("phase")
                storage.record_attempt(run.test_id, payload.trial, payload.attempt, payload.outcome, phase,
                                       payload.trajectoryId, payload.durationMs, run.segment)
                storage.update_results(run.test_id, " ".join(run.result_list()))   # saved as it goes
                uploads.write_manifest(run.test_id)
        elif type_ == "test.completed":
            self._finish(conn.device_id, payload.testId, "completed")
        elif type_ == "test.cancelled":
            self._finish(conn.device_id, payload.testId, "cancelled")
        # user.loggedIn, test.progress, trial.uploaded, gaze.preview, pong: nothing to keep yet

    def _closed(self, conn: Connection) -> None:
        if conn.code_task:
            conn.code_task.cancel()
        if self.live.get(conn.device_id) is conn:      # not already replaced by a newer socket
            del self.live[conn.device_id]
            self.codes.revoke(conn.device_id)
            if conn.paired:
                self.store.note_seen(conn.device_id)
                self.say("headset disconnected", (self.store.get(conn.device_id) or {}).get("name", "Headset"), "warn")
            log.info("headset %s disconnected", conn.device_id)

    # ------------------------------------------------------------------
    # The running test
    # ------------------------------------------------------------------
    def begin_run(self, device_id: str, test_id: str, participant: str, eye: str, trials: int,
                  plan: Optional[list[dict[str, Any]]] = None, segment: int = 1,
                  attempts: Optional[dict[int, list[str]]] = None, finished: Optional[str] = None) -> None:
        """A fill-in (segment 2..) starts with the session's earlier attempts and its main-run outcome already set,
        so results count what was recorded before, and the main run's outcome is never rewritten."""
        self.runs[device_id] = Run(test_id, participant, eye, trials, plan or [], dict(attempts or {}), finished, segment)

    def _finish(self, device_id: str, test_id: Optional[str], outcome: str) -> None:
        run = self.runs.get(device_id)
        if not run or run.finished or (test_id and test_id != run.test_id):
            return
        run.finished = outcome
        storage.finish_test(run.test_id, outcome, " ".join(run.result_list()))
        uploads.write_manifest(run.test_id)
        log.info("test %s %s", run.test_id, outcome)

    def _state_changed(self, device_id: str, state: dict[str, Any]) -> None:
        if state["scene"] == "login":                  # session over: forget the run (it is saved already)
            run = self.runs.pop(device_id, None)
            if run and run.segment == 1 and not run.finished:   # left without completed/cancelled: keep what was done
                run.finished = "cancelled"
                storage.finish_test(run.test_id, "cancelled", " ".join(run.result_list()))
            elif run and run.segment > 1:              # a fill-in: the main run's outcome stays as it was
                storage.update_results(run.test_id, " ".join(run.result_list()))
            if run:
                storage.close_segment(run.test_id, run.segment, "ended")
                uploads.write_manifest(run.test_id)
        for entry in list(self._state_waits):
            dev, wanted, future = entry
            if dev == device_id and not future.done() and wanted(state):
                future.set_result(True)
                self._state_waits.remove(entry)

    async def wait_for_state(self, device_id: str, wanted: Callable[[dict], bool], timeout: float) -> bool:
        current = self.seen.get(device_id, Seen()).state
        if current and wanted(current):
            return True
        future = asyncio.get_running_loop().create_future()
        entry = (device_id, wanted, future)
        self._state_waits.append(entry)
        try:
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            return False
        finally:
            if entry in self._state_waits:
                self._state_waits.remove(entry)

    # ------------------------------------------------------------------
    # Pairing
    # ------------------------------------------------------------------
    def _start_codes(self, conn: Connection) -> None:
        conn.code_task = asyncio.create_task(self._keep_code_fresh(conn))

    async def _keep_code_fresh(self, conn: Connection) -> None:
        while True:
            conn.code, expires_at = self.codes.issue(conn.device_id)
            await conn.send(p.make("pair.code", {"code": conn.code, "expiresAt": expires_at}))
            await asyncio.sleep(self.settings.pair_code_ttl_s)

    async def pair(self, code: str, name: Optional[str], client: str) -> str:
        """The website typed a code. Pairs that headset; returns its deviceId."""
        if not self.codes.may_try(client):
            raise PairError(p.ErrorCode.RATE_LIMITED, "Too many wrong codes. Wait 5 minutes and try again")
        device_id = self.codes.claim(code, client)
        conn = self.live.get(device_id) if device_id else None
        if conn is None:
            raise PairError(p.ErrorCode.BAD_CODE, "That code is wrong or has expired")
        if conn.code_task:
            conn.code_task.cancel()
            conn.code_task = None

        seen = self.seen.get(device_id, Seen())
        record, token = self.store.add(device_id, (name or "").strip()[:40] or self.default_name(seen),
                                       model=seen.model, app_version=seen.app_version, app_mode=seen.app_mode)
        conn.paired, conn.session_id = True, record["session_id"]
        await conn.send(p.make("session.paired", {"deviceToken": token}, record["session_id"]))
        await self.send_info(device_id)
        log.info("headset %s paired as %r", device_id, record["name"])
        self.say("headset paired", record["name"], "good")
        return device_id

    async def unpair(self, device_id: str) -> bool:
        if not self.store.remove(device_id):
            return False
        run = self.runs.pop(device_id, None)
        if run:
            storage.close_segment(run.test_id, run.segment, "interrupted", "the headset was unpaired")
        conn = self.live.get(device_id)
        if conn is not None:
            conn.paired, conn.session_id = False, None
            await conn.send(p.make("device.unpaired", {}))
            self._start_codes(conn)
        return True

    # Headset names (2 Dec 2026): the model ("Meta Quest Pro"), unless a name is typed at pairing; renamable on the
    # website. The headset hears its name (device.info) and shows it on its panel. The deviceId stays the key.
    @staticmethod
    def default_name(seen: Seen) -> str:
        if seen.app_mode == "desktop-editor":
            return "Unity editor"
        if seen.app_mode == "desktop-app":
            return "Mac build"
        return seen.model or "Headset"

    async def send_info(self, device_id: str) -> None:
        """Tell a connected, paired headset what it is called (shown on its panel)."""
        conn, record = self.live.get(device_id), self.store.get(device_id)
        if conn is not None and conn.paired and record is not None:
            await conn.send(p.make("device.info", {"name": record["name"]}, conn.session_id))

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------
    def is_online(self, device_id: str) -> bool:
        conn = self.live.get(device_id)
        return conn is not None and conn.paired

    async def command(self, device_id: str, type_: str, payload: Optional[dict[str, Any]] = None) -> None:
        """Send one command and wait for its ack. Raises CommandError on error, refusal or silence."""
        conn = self.live.get(device_id)
        if conn is None or not conn.paired:
            raise CommandError(p.ErrorCode.DEVICE_OFFLINE, "The headset is off or asleep")
        state = self.seen.get(device_id, Seen()).state
        if state and type_ not in p.allowed_commands(state["scene"], state["status"]):
            raise CommandError(p.ErrorCode.WRONG_STATE, f"The headset can't do that now ({page_status(state)})")
        try:
            body = p.COMMANDS[type_].model_validate(payload or {}).model_dump(exclude_none=True)
        except Exception as err:
            raise CommandError(p.ErrorCode.INVALID_MESSAGE, str(err)) from None

        message = p.make(type_, body, conn.session_id)
        future = asyncio.get_running_loop().create_future()
        self._replies[message["id"]] = future
        if not await conn.send(message):
            self._replies.pop(message["id"], None)
            raise CommandError(p.ErrorCode.DEVICE_OFFLINE, "The headset is off or asleep")
        try:
            reply = await asyncio.wait_for(future, self.settings.reply_timeout_s)
        except asyncio.TimeoutError:
            self._replies.pop(message["id"], None)
            raise CommandError("timeout", "The headset didn't answer. Check it is awake and on the same Wi-Fi") from None
        if reply["type"] == "error":
            raise CommandError(reply["payload"].get("code", "error"), reply["payload"].get("message") or "The headset refused")

    # ------------------------------------------------------------------
    # Whose session is open (doctor accounts, 19 Dec 2026)
    # ------------------------------------------------------------------
    def session_participant(self, device_id: str) -> Optional[str]:
        """The participant on this headset now: from the session the server runs, or from what the headset reports
        (after a server restart the server has no run, but the headset may still be in the test room)."""
        run = self.runs.get(device_id)
        if run:
            return run.participant
        state = self.seen.get(device_id, Seen()).state
        return state.get("username") if state and state["scene"] != "login" else None

    def session_owner(self, device_id: str, doctors: Optional[dict[str, str]] = None) -> Optional[str]:
        """The doctor whose participant is on this headset ('' = a participant without a doctor). None: nobody is on it,
        or a name typed on the headset that isn't a participant here."""
        pid = self.session_participant(device_id)
        if not pid:
            return None
        if doctors is not None:
            return doctors.get(pid)
        person = storage.get_participant(pid)
        return person["doctor"] if person else None

    def hidden_from(self, user: dict[str, Any], device_id: str, doctors: Optional[dict[str, str]] = None) -> bool:
        owner = self.session_owner(device_id, doctors)
        return user["role"] == "doctor" and owner is not None and owner != user["username"]

    async def end_session(self, device_id: str) -> Optional[str]:
        """The admin ends whatever session is open here. Returns a problem in words, or None. Recorded tests are kept."""
        run = self.runs.get(device_id)
        if not self.is_online(device_id):              # it can't hear us: close the session on the server
            self.runs.pop(device_id, None)
            if run:
                if run.segment == 1 and not run.finished:
                    storage.finish_test(run.test_id, "cancelled", " ".join(run.result_list()))
                storage.close_segment(run.test_id, run.segment, "interrupted", "ended by the admin while the headset was offline")
                uploads.write_manifest(run.test_id)
            if device_id in self.seen:
                self.seen[device_id].state = None      # what it last said is over; it reports again when it is back
            return None
        for _ in range(2):                             # stopping repeats leads back to review, which still has to be ended
            state = self.seen.get(device_id, Seen()).state
            if not state or state["scene"] == "login":
                return None
            allowed = p.allowed_commands(state["scene"], state["status"])
            step = next((c for c in ("session.end", "test.cancel") if c in allowed), None)
            if step is None:
                return "The headset can't end the session at this moment. Try again in a few seconds"
            try:
                await self.command(device_id, step, {"reason": "doctor"} if step == "test.cancel" else {})
            except CommandError as err:
                return err.message
            await self.wait_for_state(device_id, lambda s, cancelling=step == "test.cancel": s["scene"] == "login" or (cancelling and s["status"] == "review"),
                                      self.settings.reply_timeout_s)
        state = self.seen.get(device_id, Seen()).state
        return None if not state or state["scene"] == "login" else "The headset didn't end the session. Try again"

    # ------------------------------------------------------------------
    # What the website shows
    # ------------------------------------------------------------------
    def view(self, record: dict[str, Any]) -> dict[str, Any]:
        device_id = record["device_id"]
        seen = self.seen.get(device_id, Seen())
        online = self.is_online(device_id)
        state = seen.state or {}
        run = self.runs.get(device_id)
        allowed = p.allowed_commands(state["scene"], state["status"]) if online and state else []
        return {
            "id": device_id,
            "name": record["name"],
            "model": seen.model or record["model"],
            "appMode": seen.app_mode or record["app_mode"],
            "appVersion": seen.app_version or record["app_version"],
            "online": online,
            "lastSeen": now_ms() if online else record["last_seen"],
            "battery": seen.battery,
            "status": page_status(seen.state),
            "pauseReason": state.get("pauseReason"),
            "participant": state.get("username"),
            "eye": state.get("eye") or (run.eye if run else None),
            "trial": state.get("trial") or 0,
            "total": state.get("of") or (run.trials if run else 0),
            "testId": run.test_id if run else None,
            "results": run.result_list() if run else [],
            "plan": run.plan if run else [],
            "phase": state.get("phase"),
            "attempt": state.get("attempt"),
            "attempts": {str(t): a for t, a in run.attempts.items()} if run else {},
            "allowed": [c for c in allowed if c != "ping"],
        }

    # What a session is about. Blank for everyone but its own doctor.
    PRIVATE = {"pauseReason": None, "participant": None, "eye": None, "trial": 0, "total": 0, "testId": None, "results": [],
               "plan": [], "phase": None, "attempt": None, "attempts": {}, "allowed": []}

    def views(self, user: dict[str, Any]) -> list[dict[str, Any]]:
        """The headsets as this user may see them. Another doctor's session shows only as status "inUse"; the admin sees
        whose session it is, the participant's ID and how far it is."""
        doctors = storage.doctors_by_participant()
        out = []
        for record in self.store.all():
            view, device_id = self.view(record), record["device_id"]
            if user["role"] == "admin":
                live = {k: view[k] for k in ("participant", "trial", "total", "pauseReason")}
                owner = self.session_owner(device_id, doctors)
                if owner is None:
                    live["participant"] = None         # a name typed on the headset: not one of our IDs
                view = {**view, **self.PRIVATE, **live, "doctor": owner}
            elif self.hidden_from(user, device_id, doctors):
                view = {**view, **self.PRIVATE, "status": "inUse"}
            out.append(view)
        return out
