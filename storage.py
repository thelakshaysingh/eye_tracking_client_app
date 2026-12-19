from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re

import datafiles
import db

# Where the files (and, without DATABASE_URL, the SQLite database) live: ./data on the laptop, /var/lib/vfc on Azure.
DATA_DIR = Path(os.environ.get("VFC_DATA_DIR") or Path(__file__).resolve().parent / "data")
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "vfc.db"
REPORT_TYPES = {".pdf", ".png", ".jpg", ".jpeg"}
MAX_REPORT_BYTES = 15 * 1024 * 1024

# A doctor's username is also the name of their folder, so it is kept to characters that are safe there. Lower case
# only: on a Mac, Doctor1 and doctor1 would be the same folder.
USERNAME = re.compile(r"[a-z0-9][a-z0-9_-]{2,29}")

GENDERS = ["Female", "Male", "Other", "Prefer not to say"]
ACUITY = ["6/5", "6/6", "6/9", "6/12", "6/18", "6/24", "6/36", "6/60", "Below 6/60"]
ID_PATTERN = re.compile(r"P\d{3,6}")


def get_connection():
    """SQLite (data/vfc.db) on the laptop; PostgreSQL when DATABASE_URL is set (Azure). See db.py."""
    return db.connect(DB_PATH)


def init_db():
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL
            )
        """)
        # Doctor accounts (19 Dec 2026). Accounts are disabled, never deleted, so a username is never reused.
        have = [r["name"] for r in cursor.execute("PRAGMA table_info(users)")]
        for column, kind in (("name", "TEXT"), ("role", "TEXT NOT NULL DEFAULT 'doctor'"), ("active", "INTEGER NOT NULL DEFAULT 1"),
                             ("must_change", "INTEGER NOT NULL DEFAULT 0"), ("created_at", "TEXT"), ("created_by", "TEXT")):
            if column not in have:
                cursor.execute(f"ALTER TABLE users ADD COLUMN {column} {kind}")
        # One sign-in per account (19 Dec 2026): the username is the primary key, so the database can't hold two.
        # Only hashes of the cookie's token are kept. previous_hash: the sign-in this one replaced, to say why it ended.
        cursor.execute("DROP TABLE IF EXISTS logins")
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS signins (
                username TEXT PRIMARY KEY,
                token_hash TEXT NOT NULL,
                previous_hash TEXT,
                started_at TEXT NOT NULL,
                last_seen REAL NOT NULL,
                expires REAL NOT NULL,
                client TEXT
            )
        """)
        # Who did what outside a session's own log: sign-ins, account changes, session starts, downloads. Admin only.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                at TEXT NOT NULL,
                by_user TEXT,
                action TEXT NOT NULL,
                target TEXT,
                details TEXT
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS participants (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                gender TEXT NOT NULL,
                age INTEGER NOT NULL,
                va_right TEXT,
                va_left TEXT,
                remarks TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT
            )
        """)
        # The doctor (username) a participant belongs to; '' = from before accounts, not given to a doctor yet.
        if "doctor" not in [r["name"] for r in cursor.execute("PRAGMA table_info(participants)")]:
            cursor.execute("ALTER TABLE participants ADD COLUMN doctor TEXT NOT NULL DEFAULT ''")
        # The highest participant number ever given, so a number is never given twice (even after a deletion).
        cursor.execute("CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL)")
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS tests (
                test_id TEXT PRIMARY KEY,
                participant_id TEXT NOT NULL,
                headset TEXT,
                eye TEXT,
                started_at TEXT,
                ended_at TEXT,
                outcome TEXT,
                results TEXT,
                device_id TEXT,
                FOREIGN KEY (participant_id) REFERENCES participants (id)
            )
        """)
        # databases made before step 2 lack device_id (the headset that ran the test)
        if "device_id" not in [r["name"] for r in cursor.execute("PRAGMA table_info(tests)")]:
            cursor.execute("ALTER TABLE tests ADD COLUMN device_id TEXT")
        # 12-test sessions (2 Dec 2026): the trial set and its plan (JSON), kept with the test so file names
        # and session.json never depend on code that changed later. Older tests have neither.
        have = [r["name"] for r in cursor.execute("PRAGMA table_info(tests)")]
        for column in ("trial_set", "plan"):
            if column not in have:
                cursor.execute(f"ALTER TABLE tests ADD COLUMN {column} TEXT")
        # One row per start of a test (trial), including skips and repeats, which have no file.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS attempts (
                test_id TEXT NOT NULL,
                trial INTEGER NOT NULL,
                attempt INTEGER NOT NULL,
                outcome TEXT NOT NULL,
                phase TEXT,
                trajectory_id TEXT,
                duration_ms INTEGER,
                completed_at TEXT NOT NULL,
                PRIMARY KEY (test_id, trial, attempt)
            )
        """)
        # Filling in a finished session (4 Dec 2026). A segment is one sitting of a session on one headset:
        # 1 = the main run, 2.. = later fill-ins of the same session. Only one may be open at a time (the index).
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS segments (
                test_id TEXT NOT NULL,
                segment INTEGER NOT NULL,
                kind TEXT NOT NULL,
                device_id TEXT,
                headset TEXT,
                app_version TEXT,
                opened_at TEXT NOT NULL,
                opened_by TEXT,
                reason TEXT,
                requested TEXT,
                closed_at TEXT,
                closed_how TEXT,
                PRIMARY KEY (test_id, segment)
            )
        """)
        cursor.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_open_segment ON segments(test_id) WHERE closed_at IS NULL")
        # Everything that happened to a session, oldest first. session.json shows it as "log".
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                test_id TEXT NOT NULL,
                at TEXT NOT NULL,
                event TEXT NOT NULL,
                segment INTEGER,
                by_user TEXT,
                details TEXT
            )
        """)
        if "segment" not in [r["name"] for r in cursor.execute("PRAGMA table_info(attempts)")]:
            cursor.execute("ALTER TABLE attempts ADD COLUMN segment INTEGER DEFAULT 1")
        # A follow-up session (a new session that runs tests missing from an earlier one) names that session here.
        if "follows" not in [r["name"] for r in cursor.execute("PRAGMA table_info(tests)")]:
            cursor.execute("ALTER TABLE tests ADD COLUMN follows TEXT")
        if not cursor.execute("SELECT value FROM counters WHERE name = 'participant'").fetchone():
            try:
                cursor.execute("INSERT INTO counters (name, value) VALUES ('participant', ?)", (highest_number_used(conn),))
            except db.IntegrityError:
                pass
        conn.commit()


def highest_number_used(conn):
    """Every participant number this server has ever used, as far as its tables and folders still show."""
    ids = [r[0] for r in conn.execute("SELECT id FROM participants").fetchall()]
    ids += [r[0] for r in conn.execute("SELECT DISTINCT participant_id FROM tests").fetchall()]
    for old in (DATA_DIR / "uploads", DATA_DIR / "reports"):
        ids += [f.name.split("_")[0] for f in old.iterdir() if f.is_dir()] if old.is_dir() else []
    return max((int(i[1:]) for i in ids if ID_PATTERN.fullmatch(i or "")), default=0)


def local_now():
    """The lab's local time. Cloudflare runs on UTC, so there VFC_UTC_OFFSET_MIN (330 = India) says the offset."""
    offset = os.environ.get("VFC_UTC_OFFSET_MIN")
    if offset:
        return (datetime.now(timezone.utc) + timedelta(minutes=int(offset))).replace(tzinfo=None)
    return datetime.now()


def local_from_timestamp(ts):
    offset = os.environ.get("VFC_UTC_OFFSET_MIN")
    if offset:
        return (datetime.fromtimestamp(ts, timezone.utc) + timedelta(minutes=int(offset))).replace(tzinfo=None)
    return datetime.fromtimestamp(ts)


def now():
    return local_now().isoformat(timespec="seconds")


# ---------------- participants ----------------
def participants_of(doctor):
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM participants WHERE doctor = ? ORDER BY created_at DESC, id DESC", (doctor,)).fetchall()
        return [dict(r) for r in rows]


def doctors_by_participant():
    """{participant ID: the doctor's username}, without names or details (for the admin console and the headset list)."""
    with get_connection() as conn:
        return {r["id"]: r["doctor"] for r in conn.execute("SELECT id, doctor FROM participants").fetchall()}


def get_participant(pid):
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM participants WHERE id = ?", (pid,)).fetchone()
        return dict(row) if row else None


def next_id():
    """The next number in the one series all doctors share."""
    with get_connection() as conn:
        given = conn.execute("SELECT value FROM counters WHERE name = 'participant'").fetchone()
        rows = conn.execute("SELECT id FROM participants").fetchall()
    numbers = [int(r["id"][1:]) for r in rows if ID_PATTERN.fullmatch(r["id"])]
    return f"P{max([given['value'] if given else 0, *numbers]) + 1:03d}"


def check(body):
    clean, errors = {}, {}
    name = " ".join(str(body.get("name", "")).split())
    if not name:
        errors["name"] = "Enter the participant's name"
    clean["name"] = name

    gender = str(body.get("gender", ""))
    if gender not in GENDERS:
        errors["gender"] = "Choose one"
    clean["gender"] = gender

    age = str(body.get("age", "")).strip()
    if not age.isdigit() or not 1 <= int(age) <= 120:
        errors["age"] = "Enter an age from 1 to 120"
    clean["age"] = int(age) if age.isdigit() else 0

    clean["va_right"] = str(body.get("va_right", ""))
    clean["va_left"] = str(body.get("va_left", ""))
    clean["remarks"] = str(body.get("remarks", "")).strip()
    return clean, errors


def create(body, doctor):
    clean, errors = check(body)
    if errors:
        return None, errors
    for _ in range(20):
        pid = next_id()
        try:
            with get_connection() as conn:
                conn.execute("""
                    INSERT INTO participants (id, name, gender, age, va_right, va_left, remarks, created_at, updated_at, doctor)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', ?)
                """, (pid, clean["name"], clean["gender"], clean["age"], clean["va_right"], clean["va_left"], clean["remarks"],
                      now(), doctor))
                conn.execute("UPDATE counters SET value = ? WHERE name = 'participant' AND value < ?", (int(pid[1:]), int(pid[1:])))
                conn.commit()
            return get_participant(pid), {}
        except db.IntegrityError:        # another doctor was given this number a moment ago: take the next one
            continue
    raise RuntimeError("Could not give the participant an ID")


def update(pid, body):
    clean, errors = check(body)
    if errors:
        return None, errors
    with get_connection() as conn:
        conn.execute("""
            UPDATE participants
            SET name = ?, gender = ?, age = ?, va_right = ?, va_left = ?, remarks = ?, updated_at = ?
            WHERE id = ?
        """, (clean["name"], clean["gender"], clean["age"], clean["va_right"], clean["va_left"], clean["remarks"], now(), pid))
        conn.commit()
    return get_participant(pid), {}


def all_tests():
    with get_connection() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM tests").fetchall()]


def tests_of(pid):
    with get_connection() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM tests WHERE participant_id = ? ORDER BY started_at DESC", (pid,)).fetchall()]


def start_test(test_id, pid, headset_name, device_id, eye, trial_set=None, plan=None, follows=None, by=None,
               app_version=None, reason=None):
    """A test the website just started on a headset. outcome stays 'running' until it completes or is cancelled.
    Opens segment 1 (the main run). `follows`: the earlier session this follow-up session makes tests up for."""
    at = now()
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO tests (test_id, participant_id, headset, eye, started_at, outcome, results, device_id, trial_set, plan, follows)
            VALUES (?, ?, ?, ?, ?, 'running', '', ?, ?, ?, ?)
        """, (test_id, pid, headset_name, eye, at, device_id, trial_set, json.dumps(plan) if plan else None, follows))
        conn.execute("""
            INSERT INTO segments (test_id, segment, kind, device_id, headset, app_version, opened_at, opened_by, reason, requested)
            VALUES (?, 1, 'main', ?, ?, ?, ?, ?, ?, NULL)
        """, (test_id, device_id, headset_name, app_version, at, by, reason))
        conn.commit()
    details = {"eye": eye, "headset": headset_name, "tests": len(plan) if plan else None}
    if follows:
        details.update(follows=follows, reason=reason)
    log_event(test_id, "follow-up session started" if follows else "session started", details, segment=1, by=by)


def update_results(test_id, results):
    """The final outcome per trial so far ("ok skipped - ..."), saved after every trial."""
    with get_connection() as conn:
        conn.execute("UPDATE tests SET results = ? WHERE test_id = ?", (results, test_id))
        conn.commit()


def plan_of(test_id):
    """The test's plan [{trial, eye, test, kind, trajectoryId}], or None for tests made before 2 Dec 2026."""
    with get_connection() as conn:
        row = conn.execute("SELECT plan FROM tests WHERE test_id = ?", (test_id,)).fetchone()
    if not row or not row["plan"]:
        return None
    plan = json.loads(row["plan"])
    for item in plan:             # the trajectory files were renamed fove_... -> meta_... on 18 Dec 2026
        if (item.get("trajectoryId") or "").startswith("fove_"):
            item["trajectoryId"] = "meta_" + item["trajectoryId"][len("fove_"):]
    return plan


def record_attempt(test_id, trial, attempt, outcome, phase=None, trajectory_id=None, duration_ms=None, segment=1):
    with get_connection() as conn:
        conn.execute("""
            INSERT OR REPLACE INTO attempts (test_id, trial, attempt, outcome, phase, trajectory_id, duration_ms, completed_at, segment)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (test_id, trial, attempt, outcome, phase, trajectory_id, duration_ms, now(), segment))
        conn.commit()
    item = next((i for i in plan_of(test_id) or [] if i["trial"] == trial), {})
    log_event(test_id, "attempt", {"trial": trial, "eye": item.get("eye"), "test": item.get("test"), "attempt": attempt,
                                   "outcome": outcome, "phase": phase}, segment=segment)


def attempts_of(test_id):
    with get_connection() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM attempts WHERE test_id = ? ORDER BY trial, attempt", (test_id,)).fetchall()]


def finish_test(test_id, outcome, results):
    """How the MAIN run ended. A later fill-in never calls this, so outcome and ended_at keep describing the main run."""
    with get_connection() as conn:
        conn.execute("UPDATE tests SET outcome = ?, results = ?, ended_at = ? WHERE test_id = ?",
                     (outcome, results, now(), test_id))
        conn.commit()
    log_event(test_id, f"main run {outcome}", {"results": results}, segment=1)


# ---------------- the session log and its sittings (segments), 4 Dec 2026 ----------------
def log_event(test_id, event, details=None, segment=None, by=None):
    """One line of a session's log (session.json "log"). Never rewritten or deleted."""
    with get_connection() as conn:
        conn.execute("INSERT INTO events (test_id, at, event, segment, by_user, details) VALUES (?, ?, ?, ?, ?, ?)",
                     (test_id, now(), event, segment, by,
                      json.dumps({k: v for k, v in (details or {}).items() if v is not None}) if details else None))
        conn.commit()


def events_of(test_id):
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM events WHERE test_id = ? ORDER BY id", (test_id,)).fetchall()
    out = []
    for r in rows:
        line = {"at": r["at"], "event": r["event"]}
        if r["segment"] is not None:
            line["segment"] = r["segment"]
        if r["by_user"]:
            line["by"] = r["by_user"]
        if r["details"]:
            line.update(json.loads(r["details"]))
        out.append(line)
    return out


def segments_of(test_id):
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM segments WHERE test_id = ? ORDER BY segment", (test_id,)).fetchall()
    return [dict(r) for r in rows]


def open_segments():
    """Every sitting open now, with its participant: for the admin's "Open now"."""
    with get_connection() as conn:
        rows = conn.execute("SELECT s.test_id, s.segment, s.device_id, s.opened_at, t.participant_id FROM segments s"
                            " JOIN tests t ON t.test_id = s.test_id WHERE s.closed_at IS NULL").fetchall()
    return [dict(r) for r in rows]


def open_segment_of(test_id):
    """The sitting of this session that is open now (main run or fill-in), or None."""
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM segments WHERE test_id = ? AND closed_at IS NULL", (test_id,)).fetchone()
    return dict(row) if row else None


def open_segment(test_id, device_id, headset_name, app_version, by, reason, requested):
    """Reopens a finished session to fill in tests: a new segment (2, 3 ...). None if one is already open."""
    try:
        with get_connection() as conn:
            last = conn.execute("SELECT MAX(segment) FROM segments WHERE test_id = ?", (test_id,)).fetchone()[0]
            segment = (last or 1) + 1
            conn.execute("""
                INSERT INTO segments (test_id, segment, kind, device_id, headset, app_version, opened_at, opened_by, reason, requested)
                VALUES (?, ?, 'fill', ?, ?, ?, ?, ?, ?, ?)
            """, (test_id, segment, device_id, headset_name, app_version, now(), by, reason, json.dumps(requested)))
            conn.commit()
    except db.IntegrityError:
        return None
    log_event(test_id, "reopened to fill in", {"headset": headset_name, "appVersion": app_version, "reason": reason,
                                               "trials": requested}, segment=segment, by=by)
    return segment


def close_segment(test_id, segment, how, note=None):
    """how: ended | interrupted. Logged once; closing a closed segment does nothing."""
    with get_connection() as conn:
        changed = conn.execute("UPDATE segments SET closed_at = ?, closed_how = ? WHERE test_id = ? AND segment = ? AND closed_at IS NULL",
                               (now(), how, test_id, segment)).rowcount
        conn.commit()
    if changed:
        what = "session ended" if segment == 1 else "fill-in ended"
        log_event(test_id, what if how == "ended" else f"{what.split()[0]} interrupted", {"note": note}, segment=segment)


def close_open_segments(note="the server restarted"):
    """At server start: nothing can still be running, so close what was left open."""
    with get_connection() as conn:
        rows = conn.execute("SELECT test_id, segment FROM segments WHERE closed_at IS NULL").fetchall()
    for r in rows:
        close_segment(r["test_id"], r["segment"], "interrupted", note)


def segment_devices(test_id):
    """Every headset that ran a sitting of this session (uploads are accepted from these)."""
    with get_connection() as conn:
        rows = conn.execute("SELECT device_id FROM segments WHERE test_id = ? UNION SELECT device_id FROM tests WHERE test_id = ?",
                            (test_id, test_id)).fetchall()
    return {r[0] for r in rows if r[0]}


def outcomes_by_trial(test_id):
    """{trial: [outcome per attempt, in order]} from the attempts table."""
    out = {}
    for a in attempts_of(test_id):
        out.setdefault(a["trial"], []).append(a["outcome"])
    return out


def last_attempts(test_id):
    """{trial: highest attempt number so far}, from attempts and uploaded files, so a reopened session never reuses one."""
    with get_connection() as conn:
        rows = list(conn.execute("SELECT trial, MAX(attempt) FROM attempts WHERE test_id = ? GROUP BY trial", (test_id,)))
        try:
            rows += list(conn.execute("SELECT trial, MAX(attempt) FROM trials WHERE test_id = ? GROUP BY trial", (test_id,)))
        except db.MissingTable:                    # no trials table yet
            pass
    out = {}
    for trial, attempt in rows:
        out[trial] = max(out.get(trial, 0), attempt or 0)
    return out


def linked_sessions(test_id):
    """Every follow-up of this session, and the follow-ups of those, in order."""
    found, todo = [], [test_id]
    while todo:
        for child in follow_ups_of(todo.pop(0)):
            if child != test_id and child not in found:
                found.append(child)
                todo.append(child)
    return found


def follow_ups_of(test_id):
    with get_connection() as conn:
        rows = conn.execute("SELECT test_id FROM tests WHERE follows = ? ORDER BY started_at", (test_id,)).fetchall()
    return [r[0] for r in rows]


def test_info(test_id):
    """participant_id and eye of a test the server started, or None."""
    with get_connection() as conn:
        row = conn.execute("SELECT participant_id, eye, started_at, ended_at, outcome, trial_set, follows FROM tests WHERE test_id = ?",
                           (test_id,)).fetchone()
    return dict(row) if row else None


def test_device(test_id):
    """(exists, device_id) for a test the server started."""
    with get_connection() as conn:
        row = conn.execute("SELECT device_id FROM tests WHERE test_id = ?", (test_id,)).fetchone()
    return (row is not None, row["device_id"] if row else None)


# ---------------- each doctor's own folder (19 Dec 2026) ----------------
#   data/doctors/<username>/<participant ID>/<YYYY-MM-DD_HH-MM-SS>/<eye>_<sm|sa>_<N>.csv and session.json
#   data/doctors/<username>/<participant ID>/reports/<file>
# The participant's name is never part of a path. Recordings from before headsets were paired stay in data/uploads/.
def doctor_folder(doctor):
    if not USERNAME.fullmatch(doctor or ""):
        raise ValueError(f"{doctor!r} can't have a folder")
    return DATA_DIR / "doctors" / doctor


def participant_folder(pid):
    """The participant's folder inside their doctor's folder, or None if they have no doctor (yet)."""
    person = get_participant(pid)
    if not person or not person["doctor"] or not ID_PATTERN.fullmatch(pid):
        return None
    return doctor_folder(person["doctor"]) / pid


def inside(path, folder):
    """True when path really lies in folder (links and .. followed)."""
    return folder is not None and Path(path).resolve().is_relative_to(Path(folder).resolve())


def old_data_doctor():
    """Who gets the participants from before doctor accounts (Ayush, 19 Dec 2026: doctor1)."""
    return (os.environ.get("VFC_OLD_DATA_DOCTOR") or "").strip() or "doctor1"


def give_old_participants():
    """Gives participants without a doctor to old_data_doctor(), once that account exists, and moves their recordings and
    reports into that doctor's folder. Runs at every server start and after an account is created; safe to run again
    after it was interrupted, and nothing is deleted. Returns how many participants were given."""
    doctor = old_data_doctor()
    if not USERNAME.fullmatch(doctor):                             # accounts.prepare() stops the start with a message
        return 0
    with get_connection() as conn:
        if not conn.execute("SELECT id FROM users WHERE username = ? AND role = 'doctor'", (doctor,)).fetchone():
            return 0
        given = conn.execute("UPDATE participants SET doctor = ? WHERE doctor = ''", (doctor,)).rowcount
        conn.commit()
    move_old_files()
    return given


def move_old_files():
    """Into the participant's folder, file by file: data/uploads/<ID>_<Name>/... and data/reports/<ID>/..., and
    data/uploads/<testId>/ of a console test whose recording arrived while its participant had no doctor yet."""
    from relay import uploads as up                                # here: uploads.py uses this file
    uploads, reports = DATA_DIR / "uploads", DATA_DIR / "reports"
    old_folders = sorted(f for f in uploads.iterdir() if f.is_dir()) if uploads.is_dir() else []
    for old in old_folders:
        pid, _, name = old.name.partition("_")
        folder = participant_folder(pid) if name and ID_PATTERN.fullmatch(pid) else None
        if folder:
            move_folder(old, folder)
    for old in old_folders:
        folder = up.folder_of(old.name) if old.is_dir() else None
        if folder:
            move_folder(old, folder)
            if folder.is_dir() and not (folder / ".testid").exists():
                (folder / ".testid").write_text(old.name + "\n")
            up.write_manifest(old.name)
    for old in sorted(reports.iterdir()) if reports.is_dir() else []:
        folder = participant_folder(old.name) if old.is_dir() and ID_PATTERN.fullmatch(old.name) else None
        if folder:
            move_folder(old, folder / "reports")
    # The saved paths. By row, from what is on disk, so a move that was interrupted is finished here.
    with get_connection() as conn:
        try:
            rows = conn.execute("SELECT test_id, trial, attempt, path FROM trials WHERE path LIKE 'uploads/%'").fetchall()
        except db.MissingTable:
            return
        for r in rows:
            _, owner, *rest = r["path"].split("/")
            folder = up.folder_of(owner) if owner == r["test_id"] else participant_folder(owner.split("_")[0]) if "_" in owner else None
            new = folder.joinpath(*rest) if folder and rest else None
            if new and new.is_file() and not (DATA_DIR / r["path"]).is_file():
                conn.execute("UPDATE trials SET path = ? WHERE test_id = ? AND trial = ? AND attempt = ?",
                             (new.relative_to(DATA_DIR).as_posix(), r["test_id"], r["trial"], r["attempt"]))
        conn.commit()


def move_folder(old, folder):
    """Moves every file of old into folder. A file that can't be moved (its owner, its rights) stays, is named in the
    server's output and is tried again at the next start: it must not keep the server from starting."""
    for file in sorted(f for f in old.rglob("*") if f.is_file() and f.name != ".DS_Store"):
        target = folder / file.relative_to(old)
        if target.exists():
            print(f"[folders] already there, left where it was: {file.relative_to(DATA_DIR)}", flush=True)
            continue
        try:
            datafiles.move(file, target)
        except OSError as err:
            print(f"[folders] can't move {file.relative_to(DATA_DIR)}: {err}", flush=True)
    for emptied in sorted([d for d in old.rglob("*") if d.is_dir()] + [old], reverse=True):
        try:
            if all(f.name == ".DS_Store" for f in emptied.iterdir()):
                (emptied / ".DS_Store").unlink(missing_ok=True)
                emptied.rmdir()
        except OSError:
            pass


# ---------------- reports ----------------
def reports_of(pid):
    home = participant_folder(pid)
    folder = home / "reports" if home else None
    if not folder or not folder.is_dir():
        return []
    files = [f for f in folder.iterdir() if f.is_file()]
    return [
        {
            "name": f.name,
            "bytes": datafiles.size(f),
            "added": local_from_timestamp(f.stat().st_mtime).isoformat(timespec="seconds"),
        }
        for f in sorted(files, key=lambda f: f.stat().st_mtime)
    ]


def safe_name(name):
    """A file name that can't climb out of the participant's folder or break the file system."""
    name = Path(str(name)).name                              # drop any folder part
    name = re.sub(r"[^A-Za-z0-9._ ()-]", "_", name).strip(" .")
    return name[:100]


def report_path(pid, name):
    home, name = participant_folder(pid), safe_name(name)
    path = home / "reports" / name if home and name else None
    return path if path and path.is_file() and inside(path, home) else None


def save_report(pid, name, data):
    """Returns an error message, or None when the file was saved. Ported from VFC web v1."""
    name = safe_name(name)
    if not name or Path(name).suffix.lower() not in REPORT_TYPES:
        return "Reports must be PDF, PNG or JPG files"
    if len(data) > MAX_REPORT_BYTES:
        return f"{name} is over 15 MB"
    if not data:
        return f"{name} is empty"
    folder = participant_folder(pid) / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    path, n = folder / name, 2
    while path.exists():                                     # never overwrite an earlier report
        path = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
        n += 1
    path.write_bytes(data)
    return None


def delete_report(pid, name):
    path = report_path(pid, name)
    if path:
        path.unlink()
    return path is not None


def add_sample_participant():
    """A new, empty server gets one made-up participant to try things with."""
    with get_connection() as conn:
        if not conn.execute("SELECT id FROM participants").fetchone():
            conn.execute("""
                INSERT INTO participants (id, name, gender, age, va_right, va_left, remarks, created_at, updated_at)
                VALUES ('P001', 'Ananya Rao', 'Female', 34, '6/9', '6/6', 'Control subject', ?, '')
            """, (now(),))                       # lab time, like every other date
            conn.execute("UPDATE counters SET value = 1 WHERE name = 'participant' AND value < 1")
            conn.commit()
