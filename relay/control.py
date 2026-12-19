"""Routes that connect the website to real headsets (step 2). The website polls these; the headsets
hold a WebSocket to /ws. Every website route needs a signed-in user; the ones about a participant or a session need
the doctor they belong to (accounts.py). Headsets are shared: pairing and names are for everyone, but a session on a
headset is shown to its own doctor only (hub.view).

    /ws?role=device&deviceId=...                  headset socket (PROTOCOL.md)          -> hub.py
    GET    /api/headsets                          paired headsets and what each is doing
    POST   /api/pair                {code, name?} pair the headset showing that code
    PATCH  /api/headsets/{id}       {name}        rename
    DELETE /api/headsets/{id}                     unpair
    POST   /api/headsets/{id}/command {command}   test.pause / resume / skipTrial / repeatTrial / cancel, session.end,
                                   {command: "test.retake", trials: [9, 21]}   repeat chosen tests (headset in review)
    GET    /api/trial-sets/current?eye=           the plan a new test on that eye would run (setup screen)
    POST   /api/participants/{pid}/start {headset, eye}
                                                  assign the participant, wait for the test room, configure, start
    POST   /api/tests/{testId}/fill {headset, trials, reason, mode}       (4 Dec 2026)
             mode "reopen":   reopen that finished session on the headset (same testId, test.configure + resume),
                              then test.retake the chosen trials; files continue the attempt numbers (_a2 ...)
             mode "followup": start a NEW session with only the chosen tests, linked to that one (tests.follows)

Replies keep the shape the website already uses: {headsets: [...]} plus `error` (words) when something failed.
"""
from __future__ import annotations

import contextlib
import re
import secrets
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, WebSocket

import accounts
import storage
from . import protocol as p
from . import uploads
from .hub import CommandError, HeadsetHub, PairError

# Commands the website may send directly. patient.assign / test.configure / test.start go through /start.
DIRECT_COMMANDS = {"test.pause", "test.resume", "test.skipTrial", "test.repeatTrial", "test.retake", "test.cancel",
                   "session.end"}
EYES = ("left", "right", "both")
# What the session's log says when a doctor pressed a button (19 Dec 2026), with who it was.
PRESSED = {"test.pause": "paused", "test.resume": "resumed", "test.skipTrial": "test skipped", "test.repeatTrial": "test started over",
           "test.retake": "chosen tests repeated", "test.cancel": "cancel pressed", "session.end": "end pressed"}
IN_USE = "is in use by another doctor"


def new_test_id(pid: str) -> str:
    """Readable and unique: P004-20261130-151204-3fa9. Safe as a folder name and in upload URLs."""
    return f"{pid}-{storage.local_now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


def create_router(hub: HeadsetHub) -> APIRouter:
    router = APIRouter()

    require_user, require_doctor = accounts.require_user, accounts.require_doctor

    def reply(user: dict, error: str | None = None, **extra):
        body = {"headsets": hub.views(user), "user": user["username"], **extra}
        if error:
            body["error"] = error
        return body

    # ----- the headset socket -----
    @router.websocket("/ws")
    async def socket(ws: WebSocket, role: str = "", deviceId: str = ""):
        if role != "device":
            await ws.close(code=1008, reason="role must be device")
            return
        if not p.is_valid_device_id(deviceId):
            await ws.close(code=1008, reason="deviceId must be 4-100 of A-Z a-z 0-9 _ . : -")
            return
        await hub.serve(ws, deviceId)

    # ----- headsets -----
    @router.get("/api/headsets")
    def list_headsets(request: Request):
        user = require_user(request)
        return reply(user)

    @router.post("/api/pair")
    async def pair(body: dict, request: Request):
        user = require_user(request)
        code = re.sub(r"\s", "", str(body.get("code", "")))
        if not re.fullmatch(r"\d{6}", code):
            return reply(user, "Enter all 6 digits")
        client = request.client.host if request.client else "unknown"
        try:
            device_id = await hub.pair(code, str(body.get("name") or ""), client)
        except PairError as err:
            return reply(user, err.message)
        return reply(user, paired=device_id)

    @router.patch("/api/headsets/{device_id}")
    async def rename(device_id: str, body: dict, request: Request):
        user = require_user(request)
        name = " ".join(str(body.get("name", "")).split())[:40]
        if not name:
            raise HTTPException(400, "Enter a name")
        if not hub.store.rename(device_id, name):
            raise HTTPException(404, "No paired headset with that ID")
        await hub.send_info(device_id)                  # the headset shows its new name at once
        return reply(user)

    @router.delete("/api/headsets/{device_id}")
    async def unpair(device_id: str, request: Request):
        user = require_user(request)
        record = hub.store.get(device_id)
        if record is None:
            raise HTTPException(404, "No paired headset with that ID")
        if hub.hidden_from(user, device_id) or (user["role"] == "admin" and hub.session_owner(device_id) is not None):
            return reply(user, f"{record['name']} has a session open. Unpair it after that session ends")
        await hub.unpair(device_id)
        return reply(user)

    @router.post("/api/headsets/{device_id}/command")
    async def command(device_id: str, body: dict, request: Request):
        user = require_doctor(request)
        if hub.store.get(device_id) is None:
            raise HTTPException(404, "No paired headset with that ID")
        name = str(body.get("command", ""))
        if name not in DIRECT_COMMANDS:
            raise HTTPException(400, f'"{name}" is not a command the website can send')
        if hub.hidden_from(user, device_id):
            return reply(user, f"{hub.store.get(device_id)['name']} {IN_USE}")
        payload: dict = {"reason": "doctor"} if name == "test.cancel" else {}
        if name == "test.retake":
            run = hub.runs.get(device_id)
            in_plan = {item["trial"] for item in run.plan} if run else set()
            chosen = body.get("trials")
            if not isinstance(chosen, list) or not chosen or not all(isinstance(t, int) and t in in_plan for t in chosen):
                return reply(user, "Choose tests from this session to repeat")
            payload = {"trials": list(dict.fromkeys(chosen))}          # no duplicates, order kept
        run = hub.runs.get(device_id)                  # before the command: ending a session forgets it
        try:
            await hub.command(device_id, name, payload)
        except CommandError as err:
            return reply(user, err.message)
        if run:
            storage.log_event(run.test_id, PRESSED[name], payload if name == "test.retake" else None, segment=run.segment,
                              by=user["username"])
            uploads.write_manifest(run.test_id)
        return reply(user)

    @router.get("/api/trial-sets/current")
    def current_trial_set(request: Request, eye: str = "left"):
        require_doctor(request)
        if eye not in EYES:
            raise HTTPException(400, "eye must be left, right or both")
        return {"id": p.TRIAL_SET, "plan": p.plan_for(eye)}

    # ----- starting a test -----
    def check_headset(user: dict, device_id: str, pid: str):
        """(record, username, None) when the headset can take this participant now, else (None, None, words)."""
        record = hub.store.get(device_id)
        if record is None:
            return None, None, "Choose a paired headset"
        if hub.hidden_from(user, device_id):
            return None, None, f"{record['name']} {IN_USE}. Choose another headset"
        username, problem = p.check_username(pid)
        if problem:
            return None, None, f"This participant ID can't be used on the headset: {problem}"
        if not hub.is_online(device_id):
            return None, None, f"{record['name']} is off or asleep"
        return record, username, None

    async def to_test_room(user: dict, device_id: str, record: dict, username: str) -> str | None:
        """patient.assign (if the headset is at login) and wait for test/idle. Returns a problem in words, or None."""
        seen = hub.seen.get(device_id)
        state = (seen.state if seen else None) or {}
        ready = lambda s: s["scene"] == "test" and s["status"] == "idle"
        if state.get("scene") == "login":
            await hub.command(device_id, "patient.assign", {"username": username})     # only the ID, never the name (Ayush, 19 Dec 2026)
            if not await hub.wait_for_state(device_id, lambda s: ready(s) and s.get("username") == username,
                                            hub.settings.ready_timeout_s):
                return f"{record['name']} didn't reach the test room. Check the headset"
        elif not (ready(state) and state.get("username") == username):
            if hub.hidden_from(user, device_id):
                return f"{record['name']} {IN_USE}. Choose another headset"
            who = state.get("username")
            return f"{record['name']} is busy{f' with {who}' if who else ''}. End that session first"
        return None

    async def run_new_session(device_id: str, record: dict, pid: str, eye: str, plan: list, trial_set: str, *,
                              by: str | None = None, follows: str | None = None, reason: str | None = None) -> str:
        """configure + start a new session on a headset that is in the test room. Returns its testId."""
        test_id = new_test_id(pid)
        await hub.command(device_id, "test.configure",
                          {"testId": test_id, "eye": eye, "trialSetId": trial_set, "trials": len(plan), "plan": plan})
        seen = hub.seen.get(device_id)
        storage.start_test(test_id, pid, record["name"], device_id, eye, trial_set, plan, follows=follows, by=by,
                           app_version=seen.app_version if seen else None, reason=reason)
        hub.begin_run(device_id, test_id, pid, eye, len(plan), plan)
        try:
            await hub.command(device_id, "test.start", {})
        except CommandError:
            storage.finish_test(test_id, "cancelled", "")    # never started: don't leave it "running"
            storage.close_segment(test_id, 1, "interrupted", "test.start was refused")
            hub.runs.pop(device_id, None)
            raise
        return test_id

    @router.post("/api/participants/{pid}/start")
    async def start(pid: str, body: dict, request: Request):
        user = require_doctor(request)
        accounts.own_participant(user, pid)
        device_id, eye = str(body.get("headset", "")), body.get("eye")
        if hub.store.get(device_id) is None:
            return reply(user, "Choose a paired headset")
        if eye not in EYES:
            return reply(user, "Choose left, right or both")
        record, username, problem = check_headset(user, device_id, pid)
        if problem:
            return reply(user, problem)
        try:
            problem = await to_test_room(user, device_id, record, username)
            if problem:
                return reply(user, problem)
            test_id = await run_new_session(device_id, record, pid, eye, p.plan_for(eye), p.TRIAL_SET, by=user["username"])
        except CommandError as err:
            return reply(user, err.message)
        accounts.note("Session", f"Started a session for {pid} on {record['name']}", by=user["username"], target=pid)
        return reply(user, testId=test_id)

    # ----- filling in a finished session (4 Dec 2026) -----
    @router.post("/api/tests/{test_id}/fill")
    async def fill(test_id: str, body: dict, request: Request):
        user = require_doctor(request)
        info, plan = accounts.own_test(user, test_id), storage.plan_of(test_id)
        if not plan:
            return reply(user, "Sessions from before 2 Dec 2026 have no plan, so they can't be filled in")
        pid = info["participant_id"]
        mode = body.get("mode", "reopen")
        if mode not in ("reopen", "followup"):
            return reply(user, "mode must be reopen or followup")
        in_plan = [item["trial"] for item in plan]
        chosen = body.get("trials")
        if not isinstance(chosen, list) or not chosen or not all(isinstance(t, int) and t in in_plan for t in chosen):
            return reply(user, "Choose tests from this session")
        chosen = [t for t in in_plan if t in chosen]                        # plan order, no duplicates
        reason = " ".join(str(body.get("reason") or "").split())[:200]
        if not reason:
            return reply(user, "Give a reason for filling in")
        if any(run.test_id == test_id for run in hub.runs.values()):
            return reply(user, "This session is still open on a headset. Use Repeat selected there")
        busy = storage.open_segment_of(test_id)
        if busy:
            return reply(user, f"Being filled in on {busy['headset']} since {busy['opened_at'][11:16]}")
        device_id = str(body.get("headset", ""))
        record, username, problem = check_headset(user, device_id, pid)
        if problem:
            return reply(user, problem)
        seen = hub.seen.get(device_id)
        app_version = seen.app_version if seen else None
        trial_set = info.get("trial_set") or p.TRIAL_SET

        if mode == "followup":
            items = [item for item in plan if item["trial"] in chosen]
            new_plan = [{**item, "trial": n} for n, item in enumerate(items, 1)]
            eyes = {item["eye"] for item in new_plan}
            eye = "both" if len(eyes) > 1 else eyes.pop()
            try:
                problem = await to_test_room(user, device_id, record, username)
                if problem:
                    return reply(user, problem)
                new_id = await run_new_session(device_id, record, pid, eye, new_plan, trial_set,
                                               by=user["username"], follows=test_id, reason=reason)
            except CommandError as err:
                return reply(user, err.message)
            storage.log_event(test_id, "follow-up session started",
                              {"followUp": new_id, "tests": [p.file_label(i) for i in items], "reason": reason}, by=user["username"])
            uploads.write_manifest(test_id)
            accounts.note("Session", f"Started a follow-up session for {pid} on {record['name']}", by=user["username"], target=pid)
            return reply(user, testId=new_id, follows=test_id)

        segment = None
        try:
            problem = await to_test_room(user, device_id, record, username)
            if problem:
                return reply(user, problem)
            segment = storage.open_segment(test_id, device_id, record["name"], app_version, user["username"], reason, chosen)
            if segment is None:
                return reply(user, "Someone else just reopened this session")
            resume = {"attempts": {str(t): n for t, n in storage.last_attempts(test_id).items()}}
            await hub.command(device_id, "test.configure", {"testId": test_id, "eye": info["eye"], "trialSetId": trial_set,
                                                           "trials": len(plan), "plan": plan, "resume": resume})
            mine = lambda s: s.get("testId") == test_id and s["scene"] == "test" and s["status"] in ("review", "idle")
            await hub.wait_for_state(device_id, mine, hub.settings.reply_timeout_s)
            state = (hub.seen.get(device_id).state or {})
            if state.get("status") != "review":         # an app from before 4 Dec ignores resume and waits in idle
                with contextlib.suppress(CommandError):
                    await hub.command(device_id, "session.end", {})
                storage.close_segment(test_id, segment, "interrupted", "the headset app can't reopen sessions")
                return reply(user, f"Update the app on {record['name']}: this version can't reopen a session")
            hub.begin_run(device_id, test_id, pid, info["eye"], len(plan), plan, segment=segment,
                          attempts=storage.outcomes_by_trial(test_id), finished=info["outcome"] or "completed")
            await hub.command(device_id, "test.retake", {"trials": chosen})
        except CommandError as err:
            if segment:
                storage.close_segment(test_id, segment, "interrupted", err.message)
                run = hub.runs.get(device_id)
                if run and run.test_id == test_id:
                    hub.runs.pop(device_id, None)
            return reply(user, err.message)
        uploads.write_manifest(test_id)
        accounts.note("Session", f"Reopened a session of {pid} on {record['name']}", by=user["username"], target=pid)
        return reply(user, testId=test_id, segment=segment)

    return router
