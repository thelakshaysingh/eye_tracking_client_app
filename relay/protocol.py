"""Headset protocol v1 (handoff/PROTOCOL.md): the one place that knows what a message looks like.
Ported from ~/Claude/vr-vision-console/app/protocol.py on 30 Nov 2026; keep the two in step.

Every WebSocket message is one JSON "envelope":

    {"v": 1, "type": "test.progress", "id": "<uuid>", "sessionId": "<id or null>",
     "ts": <ms since 1970>, "payload": {...}}

Each payload is described by a small Pydantic class. Pydantic checks incoming JSON
against the class and raises an error if a field is missing or has the wrong type,
so the rest of the server can trust what it gets. Extra fields are allowed, because
the protocol may add optional fields without changing `v` (PROTOCOL.md §10).

The headset's message shapes are fixed by the Unity app. Change them only by
agreement with the Unity side.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError

PROTOCOL_VERSION = 1

Eye = Literal["left", "right", "both"]
Scene = Literal["login", "loading", "test"]
Status = Literal["idle", "confirmingCancel", "running", "paused", "done", "review"]
Phase = Literal["main", "retake"]


# --------------------------------------------------------------------------
# Error codes (PROTOCOL.md §7)
# --------------------------------------------------------------------------
class ErrorCode:
    INVALID_MESSAGE = "invalid_message"
    UNKNOWN_TYPE = "unknown_type"
    WRONG_STATE = "wrong_state"
    NOT_SUPPORTED = "not_supported"
    NOT_CONFIGURED = "not_configured"
    INVALID_USERNAME = "invalid_username"
    UNAUTHORIZED = "unauthorized"
    NOT_PAIRED = "not_paired"
    DEVICE_OFFLINE = "device_offline"
    BAD_CODE = "bad_code"
    RATE_LIMITED = "rate_limited"
    UPLOAD_FAILED = "upload_failed"
    INTERNAL = "internal"


# --------------------------------------------------------------------------
# The test (2 Dec 2026): a fixed set of 12 tests per eye, the same files for both eyes.
# Tests 1-6 are smooth pursuit, 7-12 saccadic. "both" = all of the left eye's tests, then the right eye's.
# The server builds the plan and sends it in test.configure; the website and the headset both read that plan,
# so this is the only place the set is defined. The files are in the Unity project:
# Assets/Resources/Trajectories/<trajectoryId>.csv
# --------------------------------------------------------------------------
TRIAL_SETS: dict[str, list[tuple[str, str]]] = {
    "vfc12-v1": [("smooth", f"meta_smooth_{i}") for i in range(1, 7)]
                + [("saccadic", f"meta_saccadic_{i}") for i in range(1, 7)],
}
TRIAL_SET = os.environ.get("VFC_TRIAL_SET", "vfc12-v1")


def plan_for(eye: str, set_id: str | None = None) -> list[dict[str, Any]]:
    """Trials 1..N in run order: [{trial, eye, test, kind, trajectoryId}]. `test` is 1-12 within the eye."""
    tests = TRIAL_SETS[set_id or TRIAL_SET]
    eyes = ["left", "right"] if eye == "both" else [eye]
    return [{"trial": e * len(tests) + k, "eye": side, "test": k, "kind": kind, "trajectoryId": traj}
            for e, side in enumerate(eyes) for k, (kind, traj) in enumerate(tests, 1)]


def file_label(item: dict[str, Any]) -> str:
    """A test's short name, used for its file and on the website: left_sm_1..6 (tests 1-6, smooth pursuit) and
    left_sa_1..6 (tests 7-12, saccadic); right_... for the right eye (18 Dec 2026). Same rule in static/js/core.js
    fileLabel and Unity's TestRunner.FileLabel."""
    saccadic, test = item["kind"] == "saccadic", item["test"]
    return f"{item['eye']}_{'sa' if saccadic else 'sm'}_{test - 6 if saccadic and test > 6 else test}"


def trials_for(eye: str) -> int:
    """How many trials a test on this eye has."""
    return len(plan_for(eye))


# --------------------------------------------------------------------------
# Usernames and device IDs: the same rules as the headset (Unity UsernameValidator)
# --------------------------------------------------------------------------
USERNAME_MAX = 20
DISPLAY_NAME_MAX = 60
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{4,100}$")


def check_username(raw: str | None) -> tuple[str | None, str | None]:
    """Return (clean username, None) or (None, the headset's own error message)."""
    value = (raw or "").strip()
    if not value:
        return None, "Enter a username"
    if len(value) > USERNAME_MAX:
        return None, "Max 20 characters"
    if any(ch.isspace() for ch in value):
        return None, "No spaces, use _ or -"
    if not _USERNAME_RE.match(value):
        return None, "Letters, numbers, _ and - only"
    return value, None


def is_valid_device_id(device_id: str | None) -> bool:
    return bool(device_id) and bool(_DEVICE_ID_RE.match(device_id))


# --------------------------------------------------------------------------
# Payloads
# --------------------------------------------------------------------------
class Payload(BaseModel):
    model_config = ConfigDict(extra="allow")


class Empty(Payload):
    pass


Battery = Optional[float]


# ----- sent by the headset (PROTOCOL.md §5) -----
class DeviceHello(Payload):
    deviceId: str
    deviceToken: Optional[str] = None
    appVersion: str
    model: str
    battery: Battery = Field(default=None, ge=0, le=1)
    appMode: Optional[Literal["quest", "desktop-editor", "desktop-app"]] = None


class HeadsetState(Payload):
    scene: Scene
    status: Status
    username: Optional[str]
    displayName: Optional[str]
    testId: Optional[str]
    trial: Optional[int]
    of: Optional[int]
    eye: Optional[Eye]
    battery: Battery = Field(default=None, ge=0, le=1)
    pauseReason: Optional[Literal["doctor", "headsetRemoved", "rest"]] = None
    phase: Optional[Phase] = None          # main run, or repeating chosen tests after it (review -> retake)
    attempt: Optional[int] = Field(default=None, ge=1)


class UserLoggedIn(Payload):
    username: str


class TestProgress(Payload):
    testId: str
    trial: int = Field(ge=1)
    of: int = Field(ge=1)
    eye: Eye
    attempt: int = Field(ge=1)


class GazePreview(Payload):
    t: float
    gaze: list[float] = Field(min_length=3, max_length=3)
    target: list[float] = Field(min_length=3, max_length=3)
    conf: list[float] = Field(min_length=2, max_length=2)
    valid: bool


class TrialCompleted(Payload):
    testId: str
    trial: int = Field(ge=1)
    trajectoryId: Optional[str] = None
    durationMs: Optional[int] = Field(default=None, ge=0)
    outcome: Literal["ok", "skipped", "repeated"]
    attempt: int = Field(ge=1)
    uploadId: Optional[str] = None


class TrialUploaded(Payload):
    testId: str
    trial: int = Field(ge=1)
    attempt: int = Field(ge=1)
    uploadId: str


class TestCompleted(Payload):
    testId: str
    trials: int
    summary: dict[str, Any] = Field(default_factory=dict)


class TestCancelled(Payload):
    testId: Optional[str]
    by: Literal["patient", "doctor"]


class Ack(Payload):
    replyTo: str


class ErrorPayload(Payload):
    code: str
    message: str = ""
    replyTo: Optional[str] = None


HEADSET_SENDS: dict[str, type[Payload]] = {
    "device.hello": DeviceHello,
    "state": HeadsetState,
    "user.loggedIn": UserLoggedIn,
    "test.progress": TestProgress,
    "gaze.preview": GazePreview,
    "trial.completed": TrialCompleted,
    "trial.uploaded": TrialUploaded,
    "test.completed": TestCompleted,
    "test.cancelled": TestCancelled,
    "ack": Ack,
    "error": ErrorPayload,
    "pong": Empty,
}

# Before pairing the server only listens to these (PROTOCOL.md §3.3).
ALLOWED_BEFORE_PAIRING = {"device.hello", "state"}


# ----- commands the website sends, relayed to the headset (PROTOCOL.md §4) -----
class PatientAssign(Payload):
    username: str
    displayName: Optional[str] = Field(default=None, min_length=1, max_length=DISPLAY_NAME_MAX)


class PlanItem(Payload):
    trial: int = Field(ge=1)
    eye: Literal["left", "right"]
    test: int = Field(ge=1)
    kind: Literal["smooth", "saccadic"]
    trajectoryId: str = Field(min_length=1, max_length=80)


class Resume(Payload):
    """Reopening a finished session to fill in tests (4 Dec 2026): the highest attempt number so far per trial."""
    attempts: dict[str, int] = Field(default_factory=dict)     # {"4": 4, "9": 1}


class TestConfigure(Payload):
    testId: str = Field(min_length=1, max_length=100)
    eye: Eye
    trialSetId: str = Field(min_length=1, max_length=50)
    trials: int = Field(ge=1, le=100)
    plan: Optional[list[PlanItem]] = None      # one entry per trial, in run order (2 Dec 2026)
    # With resume the headset continues the attempt numbers, skips test.start and goes straight to test/review;
    # the console then sends test.retake with the tests to fill in. An app without it reports test/idle instead.
    resume: Optional[Resume] = None


class TestRetake(Payload):
    trials: list[int] = Field(min_length=1, max_length=100)   # run these again, in this order, each as a new attempt


class TestCancel(Payload):
    reason: Literal["doctor"] = "doctor"


COMMANDS: dict[str, type[Payload]] = {
    "patient.assign": PatientAssign,
    "test.configure": TestConfigure,
    "test.start": Empty,
    "test.pause": Empty,
    "test.resume": Empty,
    "test.repeatTrial": Empty,
    "test.skipTrial": Empty,
    "test.retake": TestRetake,
    "test.cancel": TestCancel,
    "session.end": Empty,
    "ping": Empty,
}

# Everything the server itself sends to a headset.
SERVER_SENDS_HEADSET = {"pair.code", "session.paired", "device.unpaired", "device.info", "error", *COMMANDS}
# device.info {name} (2 Dec 2026): after pairing, on every reconnect and after a rename; the headset shows the name.

# Every type in the protocol, for telling "unknown type" from "not yours to send".
ALL_TYPES = set(HEADSET_SENDS) | SERVER_SENDS_HEADSET


# --------------------------------------------------------------------------
# Which commands each state allows (PROTOCOL.md §6). `ping` is always allowed.
# --------------------------------------------------------------------------
_ALLOWED: dict[str, list[str]] = {
    "login": ["patient.assign"],
    "loading": [],
    "test/idle": ["test.configure", "test.start", "test.cancel", "session.end"],
    "test/running": ["test.pause", "test.repeatTrial", "test.skipTrial", "test.cancel"],
    "test/paused": ["test.resume", "test.repeatTrial", "test.skipTrial", "test.cancel"],
    "test/confirmingCancel": ["test.cancel"],
    "test/done": ["session.end"],
    "test/review": ["test.retake", "session.end"],      # main run finished; chosen tests may be repeated
}


def allowed_commands(scene: str | None, status: str | None) -> list[str]:
    """The commands the headset accepts right now. The website enables its buttons from this."""
    if scene in ("login", "loading"):
        key = scene
    else:
        key = f"{scene}/{status}"
    return [*_ALLOWED.get(key, []), "ping"]


# --------------------------------------------------------------------------
# Building and reading envelopes
# --------------------------------------------------------------------------
class Envelope(BaseModel):
    v: Literal[1]
    type: str
    id: str = Field(min_length=1, max_length=100)
    sessionId: Optional[str] = None
    ts: float
    payload: dict[str, Any]


class ProtocolError(Exception):
    """A message we refuse. Becomes an `error` reply with this code."""

    def __init__(self, code: str, message: str, reply_to: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.reply_to = reply_to


def new_id() -> str:
    return str(uuid.uuid4())


def now_ms() -> int:
    return int(time.time() * 1000)


def make(type_: str, payload: dict[str, Any] | BaseModel | None = None,
         session_id: str | None = None, msg_id: str | None = None) -> dict[str, Any]:
    """A new envelope with a fresh id and timestamp."""
    if isinstance(payload, BaseModel):
        payload = payload.model_dump(exclude_none=True)
    return {"v": PROTOCOL_VERSION, "type": type_, "id": msg_id or new_id(),
            "sessionId": session_id, "ts": now_ms(), "payload": payload or {}}


def make_error(code: str, message: str, reply_to: str | None = None,
               session_id: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"code": code, "message": message}
    if reply_to:
        payload["replyTo"] = reply_to
    return make("error", payload, session_id)


def parse(raw: str, allowed: dict[str, type[Payload]]) -> tuple[Envelope, Payload]:
    """Read one text frame. Returns the envelope and its checked payload, or raises ProtocolError.

    `allowed` maps the types this sender may send to their payload class.
    """
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        raise ProtocolError(ErrorCode.INVALID_MESSAGE, "Not valid JSON")
    if not isinstance(data, dict):
        raise ProtocolError(ErrorCode.INVALID_MESSAGE, "A message must be a JSON object")

    reply_to = data.get("id") if isinstance(data.get("id"), str) else None
    type_ = data.get("type")
    if isinstance(type_, str) and type_ not in ALL_TYPES and type_ not in allowed:
        raise ProtocolError(ErrorCode.UNKNOWN_TYPE, f'Unknown message type "{type_}"', reply_to)
    if data.get("v") != PROTOCOL_VERSION:
        raise ProtocolError(ErrorCode.INVALID_MESSAGE, f"Unsupported protocol version {data.get('v')!r}", reply_to)
    if type_ not in allowed:
        raise ProtocolError(ErrorCode.INVALID_MESSAGE, f'"{type_}" may not be sent from this side', reply_to)

    try:
        envelope = Envelope.model_validate(data)
        payload = allowed[type_].model_validate(envelope.payload)
    except ValidationError as err:
        first = err.errors()[0]
        where = ".".join(str(p) for p in first["loc"]) or "message"
        raise ProtocolError(ErrorCode.INVALID_MESSAGE, f"{where}: {first['msg']}", reply_to)
    return envelope, payload


def encode(message: dict[str, Any]) -> str:
    return json.dumps(message, separators=(",", ":"))
