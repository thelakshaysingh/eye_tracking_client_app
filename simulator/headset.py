"""What the fake headset does when it gets a command: the behaviour of the Unity app.

Ported from vr-vision-console/simulator/headset.py; here it also uploads a made-up CSV after each ok trial.

It knows nothing about sockets. It's given a `send(type, payload, reply_to=None)` function
and calls it whenever the real headset would send something. That keeps it easy to
read and easy to test. The network part is in __main__.py.
"""
from __future__ import annotations

import asyncio
import math
from typing import Any, Awaitable, Callable, Optional

from relay import protocol as p

Send = Callable[..., Awaitable[None]]
# upload(testId, trial, attempt, eye_occluded, rows) -> uploadId or None
Upload = Callable[[str, int, int, str, int], Awaitable[Optional[str]]]

# Commands that need the test runner, which the real Unity app doesn't have yet (milestone 1).
RUNNER_COMMANDS = {"test.configure", "test.start", "test.pause", "test.resume", "test.repeatTrial", "test.skipTrial",
                   "test.retake"}


def plan_of(config: dict[str, Any]) -> list[dict[str, Any]]:
    """The plan from test.configure, or (an older server) the standard plan for that eye, cut to `trials`."""
    if config.get("plan"):
        return config["plan"]
    plan = p.plan_for(config["eye"])
    return plan if len(plan) == config["trials"] else [
        {"trial": n, "eye": config["eye"] if config["eye"] != "both" else ("left" if n <= config["trials"] // 2 else "right"),
         "test": n, "kind": "smooth", "trajectoryId": f"T{n:02d}"} for n in range(1, config["trials"] + 1)]


class FakeHeadset:
    def __init__(self, send: Send, *, trial_seconds: float = 10.0, loading_seconds: float = 3.0, battery: Optional[float] = 0.82,
                 milestone1: bool = False, gaze: bool = False, log: Callable[[str], None] = print,
                 upload: Optional[Upload] = None):
        self.send = send
        self.upload = upload
        self.trial_seconds = trial_seconds
        self.loading_seconds = loading_seconds
        self.milestone1 = milestone1
        self.gaze = gaze
        self.log = log
        self.battery = battery
        self.config: Optional[dict[str, Any]] = None
        self.plan: list[dict[str, Any]] = []
        self.attempt = 1
        self.attempts: dict[int, int] = {}       # trial -> last attempt number, for the whole session
        self.retake_queue: list[int] = []
        self.retaking = False
        self.rest_between_eyes = True             # "both": pause after the left eye's last test, like the Unity app
        self.supports_resume = True               # False acts like a headset app from before 4 Dec 2026
        self.before_cancel: Optional[str] = None
        self._runner: Optional[asyncio.Task] = None
        self._loading: Optional[asyncio.Task] = None
        self.state = self._login_state()

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------
    def _login_state(self) -> dict[str, Any]:
        return {"scene": "login", "status": "idle", "username": None, "displayName": None,
                "testId": None, "trial": None, "of": None, "eye": None, "battery": self.battery,
                "phase": None, "attempt": None}

    async def send_state(self) -> None:
        state = dict(self.state)
        for optional in ("pauseReason", "phase", "attempt"):
            if state.get(optional) is None:
                state.pop(optional, None)
        await self.send("state", state)

    def _next_attempt(self, trial: int) -> int:
        self.attempts[trial] = self.attempts.get(trial, 0) + 1
        return self.attempts[trial]

    def _item(self, trial: int) -> dict[str, Any]:
        return self.plan[trial - 1]

    async def _set(self, **changes: Any) -> None:
        self.state.update(changes)
        await self.send_state()

    # ------------------------------------------------------------------
    # Commands from the server
    # ------------------------------------------------------------------
    async def handle(self, message: dict[str, Any]) -> None:
        type_, cmd_id, payload = message["type"], message["id"], message.get("payload", {})
        if type_ == "ping":
            await self.send("pong", {})
            return
        if type_ not in p.COMMANDS:
            return
        if type_ not in p.allowed_commands(self.state["scene"], self.state["status"]):
            await self._refuse(cmd_id, p.ErrorCode.WRONG_STATE, f"{type_} isn't allowed in {self.state['scene']}/{self.state['status']}")
            return
        if self.milestone1 and type_ in RUNNER_COMMANDS:
            await self._refuse(cmd_id, p.ErrorCode.NOT_SUPPORTED, "This app version has no test runner yet")
            return
        handler = getattr(self, "_" + type_.replace(".", "_"))
        await handler(cmd_id, payload)

    async def _ack(self, cmd_id: str) -> None:
        await self.send("ack", {"replyTo": cmd_id})

    async def _refuse(self, cmd_id: str, code: str, message: str) -> None:
        self.log(f"refused: {message}")
        await self.send("error", {"code": code, "message": message, "replyTo": cmd_id})

    async def _patient_assign(self, cmd_id: str, payload: dict[str, Any]) -> None:
        username, error = p.check_username(payload.get("username"))
        if error:
            await self._refuse(cmd_id, p.ErrorCode.INVALID_USERNAME, error)
            return
        await self._ack(cmd_id)
        await self.log_in(username, payload.get("displayName"))

    async def _test_configure(self, cmd_id: str, payload: dict[str, Any]) -> None:
        await self._ack(cmd_id)
        self.config = payload
        self.plan = plan_of(payload)
        self.attempts, self.retake_queue, self.retaking = {}, [], False
        resume = payload.get("resume") if self.supports_resume else None
        if resume is not None:
            # A finished session reopened to fill in tests (4 Dec 2026): attempts continue, straight to review.
            self.attempts = {int(t): n for t, n in (resume.get("attempts") or {}).items()}
            self.log(f"reopened {payload['testId']}: waiting in review")
            await self._set(testId=payload["testId"], eye=payload["eye"], of=payload["trials"], trial=None,
                            status="review", attempt=None, phase=None, pauseReason=None)
            return
        self.log(f"configured: {payload['eye']} eye, {payload['trials']} trials")
        await self._set(testId=payload["testId"], eye=payload["eye"], of=payload["trials"], trial=None)

    async def _test_start(self, cmd_id: str, payload: dict[str, Any]) -> None:
        if not self.config:
            await self._refuse(cmd_id, p.ErrorCode.NOT_CONFIGURED, "Send test.configure first")
            return
        await self._ack(cmd_id)
        self.attempt = self._next_attempt(1)
        await self._set(status="running", trial=1, phase="main", attempt=self.attempt)
        self._run()

    async def _test_pause(self, cmd_id: str, payload: dict[str, Any]) -> None:
        await self._ack(cmd_id)
        self._stop()
        await self._set(status="paused", pauseReason="doctor")

    async def _test_resume(self, cmd_id: str, payload: dict[str, Any]) -> None:
        await self._ack(cmd_id)
        await self._set(status="running", pauseReason=None)
        self._run()          # the interrupted trial starts again, same attempt

    async def _test_repeatTrial(self, cmd_id: str, payload: dict[str, Any]) -> None:
        await self._ack(cmd_id)
        self._stop()
        await self._trial_completed("repeated", duration_ms=0)
        self.attempt = self._next_attempt(self.state["trial"])
        self.state["attempt"] = self.attempt
        if self.state["status"] == "running":
            self._run()
        else:
            await self.send_state()

    async def _test_skipTrial(self, cmd_id: str, payload: dict[str, Any]) -> None:
        await self._ack(cmd_id)
        self._stop()
        await self._trial_completed("skipped", duration_ms=0)
        await self._next_trial()

    async def _test_retake(self, cmd_id: str, payload: dict[str, Any]) -> None:
        trials = payload.get("trials") or []
        if not trials or any(not 1 <= t <= len(self.plan) for t in trials):
            await self._refuse(cmd_id, p.ErrorCode.INVALID_MESSAGE, "trials must be trial numbers from this test's plan")
            return
        await self._ack(cmd_id)
        self.retake_queue, self.retaking = list(trials), True
        self.log(f"repeating trials {trials}")
        await self._next_trial()

    async def _test_cancel(self, cmd_id: str, payload: dict[str, Any]) -> None:
        await self._ack(cmd_id)
        if self.retaking:                        # stop repeating; the main run is already saved
            self._stop()
            await self._trial_completed("skipped", duration_ms=0)
            self.retake_queue = []
            await self._enter_review()
            return
        await self.cancel(by="doctor")

    async def _session_end(self, cmd_id: str, payload: dict[str, Any]) -> None:
        await self._ack(cmd_id)
        await self.back_to_login()

    # ------------------------------------------------------------------
    # Things the participant does on the headset
    # ------------------------------------------------------------------
    async def log_in(self, username: str, display_name: Optional[str] = None) -> None:
        if self.state["scene"] != "login":
            self.log("can only log in at the login panel")
            return
        await self.send("user.loggedIn", {"username": username})
        await self._set(scene="loading", username=username, displayName=display_name)
        self.log(f"welcome, {display_name or username}; loading the test room")
        self._loading = asyncio.create_task(self._finish_loading())

    async def _finish_loading(self) -> None:
        await asyncio.sleep(self.loading_seconds)
        await self._set(scene="test", status="idle")
        self.log("test room ready")

    async def open_cancel(self) -> None:
        if self.state["scene"] != "test" or self.state["status"] == "confirmingCancel":
            self.log("the Cancel button is only in the test room")
            return
        self.before_cancel = self.state["status"]
        self._stop()
        await self._set(status="confirmingCancel")
        self.log("participant opened Cancel: k = keep going, y = confirm")

    async def keep_going(self) -> None:
        if self.state["status"] != "confirmingCancel":
            return
        await self._set(status=self.before_cancel or "idle")
        if self.state["status"] == "running":
            self._run()

    async def confirm_cancel(self) -> None:
        if self.state["status"] == "confirmingCancel":
            await self.cancel(by="patient")

    async def cancel(self, by: str) -> None:
        self._stop()
        await self.send("test.cancelled", {"testId": self.state["testId"], "by": by})
        self.log(f"test cancelled by the {'researcher' if by == 'doctor' else 'participant'}")
        await self.back_to_login()

    async def back_to_login(self) -> None:
        self._stop()
        if self._loading:
            self._loading.cancel()
        self.config, self.attempt, self.plan, self.attempts = None, 1, [], {}
        self.retake_queue, self.retaking = [], False
        self.state = self._login_state()
        await self.send_state()

    # ------------------------------------------------------------------
    # The trial loop
    # ------------------------------------------------------------------
    def _run(self) -> None:
        self._stop()
        self._runner = asyncio.create_task(self._run_trials())

    def _stop(self) -> None:
        if self._runner and self._runner is not asyncio.current_task():
            self._runner.cancel()
        self._runner = None

    async def _run_trials(self) -> None:
        while self.state["status"] == "running":
            trial = self.state["trial"]
            item = self._item(trial)
            eye = item["eye"]
            await self.send("test.progress", {"testId": self.config["testId"], "trial": trial,
                                              "of": self.config["trials"], "eye": eye, "attempt": self.attempt,
                                              "test": item["test"], "kind": item["kind"],
                                              "trajectoryId": item["trajectoryId"],
                                              "phase": "retake" if self.retaking else "main"})
            self.log(f"trial {trial}/{self.config['trials']} ({eye} eye, attempt {self.attempt})")
            await self._play_trial()
            upload_id = None
            if self.upload:
                covered = {"left": "right", "right": "left"}[eye]          # testing the left eye = right eye covered
                upload_id = await self.upload(self.config["testId"], trial, self.attempt, covered,
                                              max(10, int(self.trial_seconds * 70)))
            await self._trial_completed("ok", duration_ms=int(self.trial_seconds * 1000), upload_id=upload_id)
            await self._next_trial(from_runner=True)

    async def _play_trial(self) -> None:
        if not self.gaze:
            await asyncio.sleep(self.trial_seconds)
            return
        steps = max(1, int(self.trial_seconds * 15))           # gaze.preview at about 15 Hz
        for i in range(steps):
            t = i / 15
            target = [0.4 * math.cos(t), 1.15 + 0.2 * math.sin(t), 1.3]
            gaze = [target[0] + 0.02 * math.sin(7 * t), target[1] + 0.02, 1.3]
            await self.send("gaze.preview", {"t": int(t * 1000), "gaze": gaze, "target": target,
                                             "conf": [0.95, 0.93], "valid": True})
            await asyncio.sleep(1 / 15)

    async def _trial_completed(self, outcome: str, duration_ms: int, upload_id: Optional[str] = None) -> None:
        trial = self.state["trial"]
        await self.send("trial.completed", {
            "testId": self.config["testId"], "trial": trial, "trajectoryId": self._item(trial)["trajectoryId"],
            "test": self._item(trial)["test"],
            "durationMs": duration_ms, "outcome": outcome, "attempt": self.attempt, "uploadId": upload_id})

    async def _next_trial(self, from_runner: bool = False) -> None:
        trial = self.state["trial"]
        if self.retaking:
            if not self.retake_queue:
                await self._enter_review()
                return
            nxt = self.retake_queue.pop(0)
        elif trial >= self.config["trials"]:
            await self.send("test.completed", {"testId": self.config["testId"], "trials": self.config["trials"],
                                               "summary": {"eye": self.config["eye"]}})
            self.log("main run finished; waiting in review")
            await self._enter_review()
            return
        else:
            nxt = trial + 1
        self.attempt = self._next_attempt(nxt)
        rest = (not self.retaking and self.rest_between_eyes
                and self._item(nxt)["eye"] != self._item(trial)["eye"])
        status = "running" if self.state["status"] == "review" else self.state["status"]   # a retake starts running
        self.state.update(trial=nxt, attempt=self.attempt, phase="retake" if self.retaking else "main", status=status)
        if rest:                                  # between the eyes: wait for Resume
            self._stop()
            await self._set(status="paused", pauseReason="rest")
            self.log("rest between the eyes: resume to start the right eye")
        elif status == "running" and not from_runner:
            await self.send_state()
            self._run()
        else:
            await self.send_state()                # paused stays paused (skip while paused)

    async def _enter_review(self) -> None:
        self._stop()
        self.retaking = False
        await self._set(status="review", trial=None, attempt=None, phase=None, pauseReason=None)
