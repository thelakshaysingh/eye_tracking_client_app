"""Receives trial recordings from the headset: Headset protocol v1, section 8 ("Trial upload").

    POST /api/tests/{testId}/trials/{n}?attempt={a}     the headset sends one trial's CSV (gzip or plain)
    GET  /api/device/ping                               headset checks the laptop and its token
    GET  /api/health                                    anyone can check the server is up (no data)
    GET  /api/tests/{testId}/trials                     the website lists a test's trials   (signed in)
    GET  /api/tests/{testId}/trials/{n}/file            the website downloads one trial     (signed in)
    GET  /api/tests/{testId}/trials/{n}/trace           the gaze of one trial in cm, for the graphs       (signed in)
    GET  /api/trials/recent                             the 50 newest uploads               (signed in)
    GET  /api/tests/{testId}/session                    the session record (session.json)  (signed in)
    GET  /api/tests/{testId}/download                   everything about one session, as a ZIP (bundle.py)  (signed in)

"Signed in" means: as the doctor the session's participant belongs to. Anyone else gets 404 (accounts.own_test).

The headset has no login, so it proves itself with a token:  Authorization: Bearer <token>. Either:
  - its own device token from pairing (step 2). Then the test must be one the server started on THAT headset
    (404 otherwise, protocol section 8), and the device ID is taken from the pairing, not from X-Device-Id.
  - the shared upload token (step 1 apps): VFC_UPLOAD_TOKEN if set, else data/upload_token.txt. Any safe test ID.
    Kept so the current APK keeps working; remove once the Unity app pairs.

Where files go (doctor folders since 19 Dec 2026; file names by kind since 18 Dec 2026):
  - a test started from the console: the doctor's folder, in it a folder per participant (the ID only, never the name),
    in it a folder per session (one test), in it one CSV per test run, named by the eye TESTED, the kind (sm smooth,
    sa saccadic) and its number, 1-6 (from the plan):
        data/doctors/<username>/<ID>/<YYYY-MM-DD_HH-MM-SS>/<left|right>_<sm|sa>_<N>.csv
        e.g. data/doctors/doctor1/P002/2026-12-02_10-15-00/left_sm_3.csv; trial 15 of a both-eyes test is right_sm_3.csv
    The server chooses the folder: session -> participant -> doctor. The headset has no say in it.
    The session folder is when the test started (from its testId; if two tests start in the same second, the
    second gets the testId's 4-letter code added). A repeat keeps the
    file name (Ayush, 19 Dec 2026): left_sa_3.csv is always the newest attempt, and it OVERWRITES the earlier
    recording. That every attempt was made, its rows and its valid % stay in session.json and the log.
    Files saved before that keep their _a<attempt> names until tools/discard_old_attempts.py is run.
    Files from before 18 Dec 2026 keep their names (left_t01..left_t12); the trials table holds each file's path.
    session.json in the same folder lists every test, every attempt (skips too) and the attempt that counts.
    Tests started before 2 Dec 2026 have no stored plan and keep the old names (<eye>_t<trial>.csv).
  - anything else (step 1 headset-made IDs such as test01-...): data/uploads/<testId>/t<NN>_a<attempt>.csv. These have
    no participant, so no account sees them on the website.
  - for the model (29 Dec 2026): beside each new recording in data/doctors/, the tested eye's gaze on the screen, x and y
    in cm, under the same folders and name in data/model_input/ (save_model_input):
        data/model_input/<username>/<ID>/<YYYY-MM-DD_HH-MM-SS>/<left|right>_<sm|sa>_<N>.csv
Every file is listed in the `trials` table of data/vfc.db (path relative to data/). Sending the same trial and
attempt again replaces the earlier file, as the protocol says.
Recordings are health data: keep data/ out of git (see .gitignore) and off public servers.
"""
from __future__ import annotations

import csv
import gzip
import hmac
import io
import json
import math
import os
import re
import secrets
import statistics
import zlib
from contextlib import closing
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

import accounts
import datafiles
import storage

from .protocol import file_label

MAX_BODY_BYTES = 50 * 1024 * 1024        # what may arrive over the wire
MAX_CSV_BYTES = 200 * 1024 * 1024        # what it may unpack to (stops a "zip bomb")
VALID_CONFIDENCE = 0.5                   # a row is valid when max(conf_l, conf_r) >= 0.5 (protocol section 8)
SCREEN_CM = 120                          # the plane the ball moves on, ahead of the eye (z in the trajectory files)

# The first 27 columns, in this order, are the protocol. The Unity app adds 10 extra columns after them
# (ball and gaze relative to the head); extra columns are accepted and kept.
PROTOCOL_COLUMNS = [
    "t_ms", "trial", "eye_occluded", "ball_pos_x", "ball_pos_y", "ball_pos_z",
    "gaze_origin_l_x", "gaze_origin_l_y", "gaze_origin_l_z", "gaze_dir_l_x", "gaze_dir_l_y", "gaze_dir_l_z", "conf_l",
    "gaze_origin_r_x", "gaze_origin_r_y", "gaze_origin_r_z", "gaze_dir_r_x", "gaze_dir_r_y", "gaze_dir_r_z", "conf_r",
    "head_pos_x", "head_pos_y", "head_pos_z", "head_rot_x", "head_rot_y", "head_rot_z", "head_rot_w",
]

TEST_ID = re.compile(r"[A-Za-z0-9_.-]{1,80}")
PARTICIPANT = re.compile(r"[A-Za-z0-9_-]{1,20}")
DEVICE_ID = re.compile(r"[A-Za-z0-9_.:-]{4,100}")


def safe_folder_name(text: str) -> str:
    """Text as a folder name: letters, digits, _ and -; spaces and the rest become -."""
    slug = re.sub(r"[^\w-]+", "-", text or "", flags=re.UNICODE).strip("-_")
    return slug[:40] or "participant"


SESSION_STAMP = re.compile(r"-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})-([0-9a-f]+)$")


def session_stamp(test_id: str) -> str | None:
    """P002-20261130-180046-1c3e -> 2026-11-30_18-00-46; None for IDs of another form."""
    m = SESSION_STAMP.search(test_id)
    return "{}-{}-{}_{}-{}-{}".format(*m.groups()[:6]) if m else None


def session_folder(person_folder, test_id: str):
    """<YYYY-MM-DD_HH-MM-SS> from the testId (P002-20261130-180046-1c3e). A folder already used by another test
    started in the same second gets the testId's code added; each folder keeps a .testid file saying whose it is."""
    stamp = session_stamp(test_id)
    if not stamp:
        return person_folder / safe_folder_name(test_id)
    for name in (stamp, f"{stamp}_{test_id.rsplit('-', 1)[-1]}"):
        folder = person_folder / name
        marker = folder / ".testid"
        if not folder.exists() or (marker.is_file() and marker.read_text().strip() == test_id):
            return folder
    return person_folder / safe_folder_name(test_id)


def plan_item(test_id: str, trial: int) -> dict | None:
    """The plan entry {trial, eye, test, kind, trajectoryId} for one trial, or None (older tests, unknown trial)."""
    return next((i for i in storage.plan_of(test_id) or [] if i["trial"] == trial), None)


def folder_of(test_id: str):
    """The session folder of a test the server started, or None."""
    info = storage.test_info(test_id)
    home = storage.participant_folder(info["participant_id"]) if info else None
    return session_folder(home, test_id) if home else None


def destination(test_id: str, trial: int, attempt: int, eye_occluded: str):
    """Where the newest attempt of a trial is saved (see the folder convention at the top of this file)."""
    folder = folder_of(test_id)
    if folder is None:
        return storage.DATA_DIR / "uploads" / test_id / f"t{trial:02d}_a{attempt}.csv"
    item = plan_item(test_id, trial)
    if item:
        return folder / f"{file_label(item)}.csv"
    tested = {"right": "left", "left": "right"}.get(eye_occluded, "both")
    return folder / f"{tested}_t{trial}.csv"


def earlier_recordings(test_id: str, trial: int, attempt: int) -> tuple[str | None, dict[int, str], int]:
    """(this attempt's path if it was sent before, {earlier attempt: path}, the newest attempt that has a recording)."""
    with closing(storage.get_connection()) as conn:
        paths = {r["attempt"]: r["path"] for r in conn.execute(
            "SELECT attempt, path FROM trials WHERE test_id = ? AND trial = ?", (test_id, trial)).fetchall()}
    return paths.get(attempt), {n: p for n, p in paths.items() if n < attempt}, max(paths, default=0)


def discard(paths: list[str], keep) -> None:
    """Deletes recordings that a repeat replaced (paths relative to data/), except the file that now has the name."""
    for path in (storage.DATA_DIR / p for p in paths):
        if path == keep:
            continue
        try:
            path.unlink(missing_ok=True)
            if path.parent.parent.name == "replaced":      # 19 Dec 2026, for an hour: replaced/attempt_<N>/
                path.parent.rmdir()
                path.parent.parent.rmdir()
        except OSError:                                    # a folder that isn't empty, or a file that can't be deleted
            pass


def name_in_session(path: str) -> str:
    """A recording's place in its session folder: left_sm_1.csv (or, for an hour on 19 Dec 2026, replaced/attempt_1/...)."""
    parts = path.split("/")
    return "/".join(parts[-3:] if "replaced" in parts[-3:-2] else parts[-1:])


def is_short(samples: int, rate_hz: int | None) -> bool:
    """Fewer rows than a full 20 s test: 1200 at 60 rows a second, 1400 at 70. The last row falls just before 20 s, so
    19.98 s is asked for (that leaves room for one row). Files from before 27 Dec 2026 have no rate saved: they are 70."""
    return samples < int(19.98 * (rate_hz or 70)) + 1


def final_attempt(attempts: list[dict]) -> dict | None:
    """The attempt that counts: the latest one that finished ok; else the latest skip (no file); else None."""
    oks = [a for a in attempts if a["outcome"] == "ok"]
    if oks:
        return oks[-1]
    done = [a for a in attempts if a["outcome"] != "repeated"]
    return done[-1] if done else None


def tests_with_attempts(test_id: str, plan: list[dict]) -> list[dict]:
    """The plan, each test with every attempt (its file, sitting and date) and the attempt that counts."""
    with closing(storage.get_connection()) as conn:
        files = {(r["trial"], r["attempt"]): dict(r) for r in conn.execute(
            "SELECT trial, attempt, path, samples, rate_hz, valid_percent, received_at FROM trials WHERE test_id = ?", (test_id,))}
    by_trial: dict[int, list[dict]] = {}
    for a in storage.attempts_of(test_id):
        by_trial.setdefault(a["trial"], []).append(a)
    for (trial, attempt), f in files.items():           # an upload that arrived before its trial.completed
        if not any(a["attempt"] == attempt for a in by_trial.get(trial, [])):
            by_trial.setdefault(trial, []).append({"trial": trial, "attempt": attempt, "outcome": "ok", "phase": None,
                                                   "completed_at": f["received_at"]})
    tests = []
    for item in plan:
        attempts = []
        for a in sorted(by_trial.get(item["trial"], []), key=lambda a: a["attempt"]):
            f = files.get((item["trial"], a["attempt"]))
            when = a.get("completed_at") or (f["received_at"] if f else None)
            attempts.append({"attempt": a["attempt"], "segment": a.get("segment") or 1, "recordedOn": when[:10] if when else None,
                             "phase": a.get("phase"), "outcome": a["outcome"],
                             "file": name_in_session(f["path"]) if f else None,
                             "samples": f["samples"] if f else None,
                             "short": is_short(f["samples"], f["rate_hz"]) if f else None, "validPercent": f["valid_percent"] if f else None})
        for a in attempts:                             # recorded, then overwritten by a later attempt
            if a["outcome"] == "ok" and not a["file"] and any(b["file"] and b["attempt"] > a["attempt"] for b in attempts):
                a["replaced"] = True
        final = final_attempt(attempts)
        tests.append({**item, "attempts": attempts,
                      "final": {k: final[k] for k in ("attempt", "outcome", "file", "segment", "recordedOn")} if final else None})
    return tests


def completeness(tests: list[dict]) -> dict:
    """How complete a session is, from tests_with_attempts() + the `state` session_record() gives each test:
    recorded (an ok attempt here), followUp (recorded in a follow-up session), skipped, missing (never run)."""
    count = lambda s: sum(t["state"] == s for t in tests)
    to_fill = [t["trial"] for t in tests if t["state"] in ("skipped", "missing")]
    return {"of": len(tests), "recorded": count("recorded"), "inFollowUp": count("followUp"), "skipped": count("skipped"),
            "missing": count("missing"), "toFill": to_fill, "complete": not to_fill}


def to_fill_by_participant(tests: list[dict]) -> dict[str, int]:
    return {pid: n["toFill"] for pid, n in progress_by_participant(tests).items()}


def progress_by_participant(tests: list[dict]) -> dict[str, dict]:
    """{participant: {planned, toFill}}: how many tests their finished sessions planned, and how many of those still
    have to be filled in (skipped or never run), for the participants list and the admin console (19 Dec 2026).
    `tests`: every row of the tests table. Sessions that are running or open now don't count, nor do follow-up
    sessions: what a follow-up didn't record is still missing from the session it follows."""
    counts: dict[str, dict] = {}
    per_session = progress_by_session(tests)
    for t in tests:
        s = per_session.get(t["test_id"])
        if not s or s["open"] or t.get("follows"):
            continue
        count = counts.setdefault(t["participant_id"], {"planned": 0, "toFill": 0})
        count["planned"] += s["planned"]
        count["toFill"] += s["toFill"]
    return counts


def progress_by_session(tests: list[dict]) -> dict[str, dict]:
    """{session: {planned, toFill, open}} for every session in `tests` that has a plan: how many tests it planned, how
    many are still skipped or never run (not recorded here nor in a follow-up), and whether it is running or open now.
    Three queries instead of one session_record() per session (sessions list, 21 Dec 2026)."""
    with closing(storage.get_connection()) as conn:
        attempts = {(r["test_id"], r["trial"], r["attempt"]): r["outcome"]
                    for r in conn.execute("SELECT test_id, trial, attempt, outcome FROM attempts").fetchall()}
        files = [(r["test_id"], r["trial"], r["attempt"])
                 for r in conn.execute("SELECT test_id, trial, attempt FROM trials").fetchall()]
        open_now = {r["test_id"] for r in conn.execute("SELECT test_id FROM segments WHERE closed_at IS NULL").fetchall()}
    recorded = {key[:2] for key, outcome in attempts.items() if outcome == "ok"}
    recorded |= {key[:2] for key in files if key not in attempts}      # as in tests_with_attempts(): a file with no row yet

    plans = {t["test_id"]: json.loads(t["plan"]) for t in tests if t.get("plan")}
    covered: dict[str, set] = {}                                       # session -> (eye, test) its follow-ups recorded
    for t in tests:
        if t.get("follows"):
            covered.setdefault(t["follows"], set()).update(
                (i["eye"], i["test"]) for i in plans.get(t["test_id"], []) if (t["test_id"], i["trial"]) in recorded)
    sessions: dict[str, dict] = {}
    for t in tests:
        tid = t["test_id"]
        if tid not in plans:
            continue
        missing = sum((tid, i["trial"]) not in recorded and (i["eye"], i["test"]) not in covered.get(tid, ()) for i in plans[tid])
        sessions[tid] = {"planned": len(plans[tid]), "toFill": missing, "open": t["outcome"] == "running" or tid in open_now}
    return sessions


def session_record(test_id: str, links: bool = True) -> dict | None:
    """Everything about one session: the plan, every attempt and its file, the attempt that counts, how complete it
    is, its sittings (segments), linked follow-up sessions and the log of everything that happened."""
    info = storage.test_info(test_id)
    plan = storage.plan_of(test_id)
    if not info or not plan:
        return None
    tests = tests_with_attempts(test_id, plan)

    follow_ups, covered = [], {}
    for child in storage.follow_ups_of(test_id) if links else []:
        child_plan, child_info = storage.plan_of(child), storage.test_info(child)
        if not child_plan or not child_info:
            continue
        child_tests = tests_with_attempts(child, child_plan)
        ok = [t for t in child_tests if t["final"] and t["final"]["outcome"] == "ok"]
        for t in ok:
            covered.setdefault((t["eye"], t["test"]), child)
        follow_ups.append({"testId": child, "started": child_info["started_at"], "outcome": child_info["outcome"],
                           "tests": [file_label(t) for t in child_tests],
                           "recorded": [file_label(t) for t in ok]})
    for t in tests:
        final = t["final"]
        if final and final["outcome"] == "ok":
            t["state"] = "recorded"
        elif (t["eye"], t["test"]) in covered:
            t["state"], t["recordedIn"] = "followUp", covered[(t["eye"], t["test"])]
        else:
            t["state"] = "skipped" if final else "missing"

    segments = [{"segment": s["segment"], "kind": s["kind"], "openedAt": s["opened_at"], "closedAt": s["closed_at"],
                 "closedHow": s["closed_how"], "headset": s["headset"], "appVersion": s["app_version"],
                 "openedBy": s["opened_by"], "reason": s["reason"],
                 "requested": json.loads(s["requested"]) if s["requested"] else None}
                for s in storage.segments_of(test_id)]
    if not segments:                                  # a session from before 4 Dec 2026: its main run only
        segments = [{"segment": 1, "kind": "main", "openedAt": info.get("started_at"), "closedAt": info.get("ended_at")}]
    return {"testId": test_id, "participant": info["participant_id"], "eye": info["eye"],
            "trialSet": info.get("trial_set"), "started": info.get("started_at"), "outcome": info.get("outcome"),
            "follows": info.get("follows"), "followUps": follow_ups,
            "completeness": completeness(tests), "segments": segments,
            "tests": tests, "log": storage.events_of(test_id)}


def write_manifest(test_id: str, parent: bool = True) -> None:
    """Writes session.json into the session folder (only for tests with a plan). Never raises: it's a convenience.
    A follow-up session also rewrites the session it follows, whose completeness may have changed."""
    try:
        follows = (storage.test_info(test_id) or {}).get("follows")
        if follows and parent:
            write_manifest(follows, parent=False)
        record = session_record(test_id)
        folder = folder_of(test_id)
        if record is None or folder is None:
            return
        folder.mkdir(parents=True, exist_ok=True)
        marker = folder / ".testid"
        if not marker.exists():
            marker.write_text(test_id + "\n")
        temporary = folder / "session.json.tmp"
        temporary.write_text(json.dumps(record, indent=1) + "\n")
        temporary.replace(folder / "session.json")
    except Exception as err:                      # a manifest problem must never break a test or an upload
        print(f"[session.json] {test_id}: {err}", flush=True)


class UploadError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def reply_error(err: UploadError) -> JSONResponse:
    """Errors are JSON {code, message}, so the headset can log them (protocol section 7)."""
    return JSONResponse({"code": err.code, "message": err.message}, status_code=err.status)


# ---------------- the token ----------------
def upload_token() -> str:
    env = os.environ.get("VFC_UPLOAD_TOKEN", "").strip()
    if env:
        return env
    path = storage.DATA_DIR / "upload_token.txt"
    if path.exists() and path.read_text().strip():
        return path.read_text().strip()
    token = secrets.token_urlsafe(24)
    storage.DATA_DIR.mkdir(exist_ok=True)
    path.write_text(token + "\n")
    return token


def check_token(request: Request) -> str | None:
    """Returns the paired headset's deviceId for a device token, None for the shared token; 401 otherwise."""
    from .devices import DeviceStore   # here, not at the top: devices imports storage, which tests patch
    header = request.headers.get("authorization", "")
    given = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if given:
        device_id = DeviceStore().device_for_token(given)
        if device_id:
            return device_id
        if hmac.compare_digest(given.encode(), upload_token().encode()):
            return None
    raise UploadError(401, "unauthorized", "Missing or wrong upload token")


# ---------------- the database ----------------
def ensure_tables() -> None:
    with closing(storage.get_connection()) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trials (
                test_id TEXT NOT NULL,
                trial INTEGER NOT NULL,
                attempt INTEGER NOT NULL,
                participant TEXT,
                device_id TEXT,
                eye_occluded TEXT,
                samples INTEGER NOT NULL,
                valid_percent REAL NOT NULL,
                bytes INTEGER NOT NULL,
                path TEXT NOT NULL,
                received_at TEXT NOT NULL,
                client TEXT,
                PRIMARY KEY (test_id, trial, attempt)
            )
        """)
        have = [r[1] for r in conn.execute("PRAGMA table_info(trials)")]
        for column, kind in (("test_no", "INTEGER"), ("kind", "TEXT"), ("trajectory_id", "TEXT"),   # 2 Dec 2026
                             ("rate_hz", "INTEGER")):                                             # 27 Dec 2026
            if column not in have:
                conn.execute(f"ALTER TABLE trials ADD COLUMN {column} {kind}")
        conn.commit()


def refuse_overwrite(test_id: str, trial: int, attempt: int) -> None:
    """While a session is reopened to fill in tests, a file from an earlier sitting is never replaced: that would
    mean the headset reused an attempt number (resume.attempts should prevent it). 409 then."""
    opened = storage.open_segment_of(test_id)
    if not opened or opened["segment"] == 1:
        return
    with closing(storage.get_connection()) as conn:
        row = conn.execute("SELECT received_at FROM trials WHERE test_id = ? AND trial = ? AND attempt = ?",
                           (test_id, trial, attempt)).fetchone()
    if row and row["received_at"] < opened["opened_at"]:
        raise UploadError(409, "upload_failed", "That attempt already has a file from an earlier sitting")


# ---------------- reading the upload ----------------
def to_int(text: str, name: str, low: int, high: int) -> int:
    if not re.fullmatch(r"\d{1,4}", text or "") or not low <= int(text) <= high:
        raise UploadError(400, "invalid_message", f"{name} must be a number from {low} to {high}")
    return int(text)


async def read_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise UploadError(413, "upload_failed", "That file is too large")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise UploadError(413, "upload_failed", "That file is too large")
        chunks.append(chunk)
    return b"".join(chunks)


def unpack(body: bytes) -> tuple[bytes, bytes]:
    """Returns (csv bytes, csv bytes to store). Accepts gzip (the protocol) or plain CSV; files are saved as plain CSV."""
    if not body:
        raise UploadError(400, "invalid_message", "The upload is empty")
    if body[:2] == b"\x1f\x8b":
        unpacker = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            text = unpacker.decompress(body, MAX_CSV_BYTES + 1)
        except zlib.error:
            raise UploadError(400, "invalid_message", "The body is not valid gzip") from None
        if len(text) > MAX_CSV_BYTES or unpacker.unconsumed_tail:
            raise UploadError(413, "upload_failed", "That file unpacks to something too large")
        if not unpacker.eof:
            raise UploadError(400, "invalid_message", "The gzip data is cut short")
        return text, text
    return body, body


def read_csv(text: bytes, trial: int) -> tuple[int, int, str, int | None]:
    """Checks the header and every row. Returns (rows, valid rows, eye_occluded, rows per second or None)."""
    try:
        rows = csv.reader(io.StringIO(text.decode("utf-8-sig"), newline=""))
    except UnicodeDecodeError:
        raise UploadError(400, "invalid_message", "The CSV must be UTF-8 text") from None
    try:
        header = next(rows, None)
    except (UnicodeDecodeError, csv.Error):
        raise UploadError(400, "invalid_message", "The CSV could not be read") from None
    if not header or header[:len(PROTOCOL_COLUMNS)] != PROTOCOL_COLUMNS:
        raise UploadError(400, "invalid_message", "The CSV header must start with the 27 protocol columns, in order")
    col = {name: i for i, name in enumerate(header)}

    samples = valid = 0
    eye = ""
    times: list[float] = []
    try:
        for row in rows:
            if not row:
                continue
            if len(row) != len(header):
                raise UploadError(400, "invalid_message", f"Row {samples + 1} has {len(row)} values, expected {len(header)}")
            if samples == 0:
                eye = row[col["eye_occluded"]]
                if eye not in ("left", "right", "none"):
                    raise UploadError(400, "invalid_message", "eye_occluded must be left, right or none")
                if row[col["trial"]] != str(trial):
                    raise UploadError(400, "invalid_message", f"The CSV is for trial {row[col['trial']]}, not trial {trial}")
            samples += 1
            try:
                if max(float(row[col["conf_l"]]), float(row[col["conf_r"]])) >= VALID_CONFIDENCE:
                    valid += 1
            except ValueError:
                pass   # an unreadable confidence counts as not valid
            try:
                times.append(float(row[col["t_ms"]]))
            except ValueError:
                pass
    except csv.Error:
        raise UploadError(400, "invalid_message", "The CSV could not be read") from None
    if samples == 0:
        raise UploadError(400, "invalid_message", "The CSV has a header but no rows")
    steps = [b - a for a, b in zip(times, times[1:]) if b > a]
    return samples, valid, eye, round(1000 / statistics.median(steps)) if steps else None   # the median ignores gaps


def path_rate(rows: list[dict]) -> int:
    """How many trajectory rows a second the headset played (70; 60 once the paths have 1200 rows), read from how fast
    `sample` rises while the ball moves. 70 if under a second of motion was recorded."""
    moving, last = [], None
    for row in rows:
        try:
            sample, t = float(row["sample"]), float(row["t_ms"]) / 1000
        except (TypeError, ValueError):
            continue
        if sample > 0 and sample != last:            # leaves out the holds before and after the path (before 2 Dec 2026)
            moving.append((t, sample))
        last = sample
    if len(moving) < 2 or moving[-1][0] - moving[0][0] < 0.9:
        return 70
    return max(1, round((moving[-1][1] - moving[0][1]) / (moving[-1][0] - moving[0][0])))


def gaze_trace(text: bytes, eye: str) -> dict | None:
    """The gaze of one eye, for the website's graphs: {eye, t: [...], x: [...], y: [...]}. t = seconds along
    the ball's path, from the trajectory row on screen at that moment, so it holds for any recording rate and for
    paths of 1400 or 1200 rows. x/y = centimetres right/up of the point straight ahead of the tested eye, where its
    line of sight meets the plane the ball moves on (120 cm away): the same centimetres as the trajectory files.
    None where the gaze wasn't valid.
    None if the recording has no head-relative columns (only very old or foreign files)."""
    rows = csv.DictReader(io.StringIO(text.decode("utf-8-sig"), newline=""))
    side = "r" if eye == "right" else "l"
    gx, gy, gz, conf = (f"gaze_dir_head_{side}_x", f"gaze_dir_head_{side}_y", f"gaze_dir_head_{side}_z", f"conf_{side}")
    if not {"sample", "ball_head_z", gx, gy, gz} <= set(rows.fieldnames or []):
        return None
    rows = list(rows)
    rate = path_rate(rows)
    out: dict = {"eye": eye, "t": [], "x": [], "y": []}
    for row in rows:
        try:
            sample = round(float(row["sample"]))
        except (TypeError, ValueError):
            continue                                  # the ball's row is unknown: nothing to compare with
        x = y = None
        try:
            ahead = float(row[gz])
            if float(row[conf]) >= VALID_CONFIDENCE and ahead > 0:
                plane = float(row["ball_head_z"]) * 100      # metres in the file
                x = round(plane * float(row[gx]) / ahead, 2)
                y = round(plane * float(row[gy]) / ahead, 2)
        except (TypeError, ValueError):
            pass
        out["t"].append(round(sample / rate, 3))
        out["x"].append(x)
        out["y"].append(y)
    return out


# ---------------- the model's input (29 Dec 2026) ----------------
def model_input(text: bytes, eye: str, rate: int) -> bytes:
    """The gaze of the tested eye on the screen, for the model: a CSV with only x and y, in cm right/up of the point
    straight ahead of that eye (the trajectory files' centimetres):  x = 120 * gx / gz,  y = 120 * gy / gz, where
    (gx, gy, gz) is its gaze direction relative to the head. Row k is the gaze at k / rate seconds, so it pairs with row k
    of a path at that rate (trajectories_60hz/). A moment without gaze, or that the headset didn't record, keeps its row
    with x and y empty, so the rows after it stay in time. ValueError if the recording can't be used."""
    rows = csv.DictReader(io.StringIO(text.decode("utf-8-sig"), newline=""))
    side = "r" if eye == "right" else "l"
    gx, gy, gz, conf = (f"gaze_dir_head_{side}_x", f"gaze_dir_head_{side}_y", f"gaze_dir_head_{side}_z", f"conf_{side}")
    if not {gx, gy, gz} <= set(rows.fieldnames or []):
        raise ValueError("it has no head-relative gaze columns")
    if not rate:
        raise ValueError("its rows a second are unknown")
    points: dict[int, str] = {}
    count = 0
    for row in rows:
        count += 1
        k = round(float(row["t_ms"]) * rate / 1000)
        points[k] = ","
        try:
            x, y, ahead = float(row[gx]), float(row[gy]), float(row[gz])
            if float(row[conf]) >= VALID_CONFIDENCE and ahead > 0:
                x, y = SCREEN_CM * x / ahead, SCREEN_CM * y / ahead
                if math.isfinite(x) and math.isfinite(y):
                    points[k] = f"{x:.4f},{y:.4f}"
        except ValueError:
            pass                                      # an unreadable gaze counts as no gaze
    if not points or min(points) < 0 or max(points) > 10 * count + 1000:
        raise ValueError("its times can't be right")
    return "\n".join(["x,y", *(points.get(k, ",") for k in range(max(points) + 1))]).encode() + b"\n"


def save_model_input(recording, text: bytes, eye: str | None, rate: int | None) -> None:
    """Saves model_input() of a recording in data/doctors/ under the same folders and name in data/model_input/. It must
    never cost a recording: if it fails, that is printed, and the file of an earlier attempt goes, as it no longer matches."""
    doctors = storage.DATA_DIR / "doctors"
    if eye not in ("left", "right") or not storage.inside(recording, doctors):
        return
    target = storage.DATA_DIR / "model_input" / recording.relative_to(doctors)
    try:
        made = model_input(text, eye, rate or 0)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(".tmp")
        temporary.write_bytes(made)
        temporary.replace(target)
    except Exception as err:
        print(f"[model input] not made for {recording.relative_to(storage.DATA_DIR)}: {err}", flush=True)
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass


# ---------------- the routes ----------------
def create_router() -> APIRouter:
    ensure_tables()
    router = APIRouter()

    @router.get("/api/health")
    def health():
        return {"ok": True}

    @router.get("/api/device/ping")
    def ping(request: Request):
        try:
            check_token(request)
        except UploadError as err:
            return reply_error(err)
        return {"ok": True, "time": storage.now()}

    @router.post("/api/tests/{test_id}/trials/{n}")
    async def upload_trial(test_id: str, n: str, request: Request, attempt: str = "1"):
        try:
            paired_device = check_token(request)
            request.state.who = f"headset:{paired_device}" if paired_device else None      # for the server's `monitor`
            if not TEST_ID.fullmatch(test_id):
                raise UploadError(400, "invalid_message", "testId: letters, numbers, . _ - only, up to 80")
            if paired_device is not None:
                exists, owner = storage.test_device(test_id)
                # any headset that ran a sitting of this session (a fill-in may use another headset, 4 Dec 2026)
                if not exists or (owner != paired_device and paired_device not in storage.segment_devices(test_id)):
                    raise UploadError(404, "upload_failed", "This headset has no test with that ID")
            trial, attempt_no = to_int(n, "trial", 1, 99), to_int(attempt, "attempt", 1, 99)
            refuse_overwrite(test_id, trial, attempt_no)

            csv_bytes, stored = unpack(await read_body(request))
            samples, valid, eye, rate = read_csv(csv_bytes, trial)
        except UploadError as err:
            return reply_error(err)

        participant = request.headers.get("x-participant", "")
        device_id = paired_device or request.headers.get("x-device-id", "")
        percent = round(100 * valid / samples, 1)
        reply = {"uploadId": f"{test_id}-t{trial:02d}-a{attempt_no}", "samples": samples, "validPercent": percent}
        dest, again, earlier, opened = destination(test_id, trial, attempt_no, eye), None, {}, storage.open_segment_of(test_id)
        if folder_of(test_id) is not None:                # a console test: a repeat overwrites the earlier recording
            again, earlier, newest = earlier_recordings(test_id, trial, attempt_no)
            if newest > attempt_no and not again:         # it came late: a newer one is already here. Say ok, or the headset sends it for ever
                storage.log_event(test_id, "file not kept", {"trial": trial, "attempt": attempt_no, "samples": samples,
                                                             "validPercent": percent, "newerAttempt": newest},
                                  segment=opened["segment"] if opened else None)
                write_manifest(test_id)
                return reply
            if again:
                dest = storage.DATA_DIR / again
        marker = (folder_of(test_id) or dest.parent) / ".testid"          # which test this session folder belongs to
        dest.parent.mkdir(parents=True, exist_ok=True)
        if storage.inside(dest, storage.DATA_DIR / "doctors") and not marker.exists():
            marker.write_text(test_id + "\n")
        temporary = dest.with_suffix(".tmp")
        temporary.write_bytes(stored)
        temporary.replace(dest)   # swap in at once, so a crash never leaves half a file

        # If the server stops right here, the headset sends this attempt again, and the rows are put right then.
        item = plan_item(test_id, trial) or {}
        with closing(storage.get_connection()) as conn:
            if earlier:
                conn.execute("DELETE FROM trials WHERE test_id = ? AND trial = ? AND attempt < ?", (test_id, trial, attempt_no))
            conn.execute(
                "INSERT OR REPLACE INTO trials (test_id, trial, attempt, participant, device_id, eye_occluded, samples,"
                " valid_percent, bytes, path, received_at, client, test_no, kind, trajectory_id, rate_hz)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (test_id, trial, attempt_no, participant if PARTICIPANT.fullmatch(participant) else None,
                 device_id if DEVICE_ID.fullmatch(device_id) else None, eye, samples, percent, len(stored),
                 dest.relative_to(storage.DATA_DIR).as_posix(), storage.now(), request.client.host if request.client else None,
                 item.get("test"), item.get("kind"), item.get("trajectoryId"), rate))
            conn.commit()
        discard(list(earlier.values()), keep=dest)        # files with other names (_a2, from before)
        save_model_input(dest, stored, item.get("eye") or {"right": "left", "left": "right"}.get(eye), rate)
        storage.log_event(test_id, "file received", {"trial": trial, "attempt": attempt_no, "file": dest.name,
                                                     "samples": samples, "validPercent": percent,
                                                     **({"replacedAttempt": max(earlier)} if earlier else {})},
                          segment=opened["segment"] if opened else None)
        write_manifest(test_id)
        print(f"[upload] {test_id} trial {trial} attempt {attempt_no}: {samples} rows, {percent}% valid, "
              f"{len(stored) // 1024} KB, from {request.client.host if request.client else '?'}", flush=True)
        return reply

    def rows_to_json(rows):
        return [dict(r) for r in rows]

    @router.get("/api/tests/{test_id}/trials")
    def list_trials(test_id: str, request: Request):
        accounts.own_test(accounts.require_doctor(request), test_id)
        with closing(storage.get_connection()) as conn:
            rows = conn.execute("SELECT * FROM trials WHERE test_id = ? ORDER BY trial, attempt", (test_id,)).fetchall()
        return {"trials": rows_to_json(rows)}

    def saved_trial(user: dict, test_id: str, n: int, attempt: int):
        """(path, eye_occluded) of an uploaded trial; 404 if there is none, or it isn't this doctor's. Checked twice: the
        session's participant belongs to the doctor, and the file lies in the doctor's own folder."""
        accounts.own_test(user, test_id)
        with closing(storage.get_connection()) as conn:
            row = conn.execute("SELECT path, eye_occluded FROM trials WHERE test_id = ? AND trial = ? AND attempt = ?",
                               (test_id, n, attempt)).fetchone()
        path = storage.DATA_DIR / row["path"] if row else None
        if not path or not path.is_file() or not storage.inside(path, storage.doctor_folder(user["username"])):
            raise HTTPException(404, "That trial hasn't been uploaded")
        return path, row["eye_occluded"]

    @router.get("/api/tests/{test_id}/trials/{n}/trace")
    def trial_trace(test_id: str, n: int, request: Request, attempt: int = 1):
        path, covered = saved_trial(accounts.require_doctor(request), test_id, n, attempt)
        item = plan_item(test_id, n)
        eye = item["eye"] if item else {"left": "right"}.get(covered, "left")
        trace = gaze_trace(datafiles.read_bytes(path), eye)
        if trace is None:
            raise HTTPException(404, "That recording has no head-relative gaze to draw")
        return trace

    @router.get("/api/tests/{test_id}/trials/{n}/file")
    def download_trial(test_id: str, n: int, request: Request, attempt: int = 1):
        path, _ = saved_trial(accounts.require_doctor(request), test_id, n, attempt)
        # bytes, not a file: on Cloudflare large files are kept in Durable Object storage (datafiles.py)
        return Response(datafiles.read_bytes(path), media_type="text/csv",
                        headers={"Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="{path.name}"'})

    @router.get("/api/tests/{test_id}/session")
    def session(test_id: str, request: Request):
        accounts.own_test(accounts.require_doctor(request), test_id)
        record = session_record(test_id)
        if record is None:
            raise HTTPException(404, "No session record for that test (tests before 2 Dec 2026 have none)")
        return record

    @router.get("/api/tests/{test_id}/download")
    def download_session(test_id: str, request: Request):
        from . import bundle                       # here: bundle uses this file
        user = accounts.require_doctor(request)
        info = accounts.own_test(user, test_id)
        if storage.open_segment_of(test_id):
            raise HTTPException(409, "This session is still open on a headset. Download it after it ends")
        if any(storage.open_segment_of(t) for t in storage.linked_sessions(test_id)):
            raise HTTPException(409, "A follow-up of this session is still open on a headset. Download it after it ends")
        name, data = bundle.build(test_id, user["username"])
        accounts.note("Download", f"Downloaded the session of {info['participant_id']} from {(info['started_at'] or '')[:16].replace('T', ' ')}",
                      by=user["username"], target=info["participant_id"])
        return Response(data, media_type="application/zip",
                        headers={"Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="{name}"'})

    @router.get("/api/trials/recent")
    def recent_trials(request: Request):
        user = accounts.require_doctor(request)
        with closing(storage.get_connection()) as conn:
            rows = conn.execute("SELECT r.* FROM trials r JOIN tests t ON t.test_id = r.test_id"
                                " JOIN participants p ON p.id = t.participant_id WHERE p.doctor = ?"
                                " ORDER BY r.received_at DESC LIMIT 50", (user["username"],)).fetchall()
        return {"trials": rows_to_json(rows)}

    return router
