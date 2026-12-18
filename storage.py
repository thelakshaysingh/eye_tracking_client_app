from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
import bcrypt

import datafiles
import db

# Where the files (and, without DATABASE_URL, the SQLite database) live: ./data on the laptop, /var/lib/vfc on Azure.
DATA_DIR = Path(os.environ.get("VFC_DATA_DIR") or Path(__file__).resolve().parent / "data")
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "vfc.db"
REPORTS = DATA_DIR / "reports"
REPORT_TYPES = {".pdf", ".png", ".jpg", ".jpeg"}
MAX_REPORT_BYTES = 15 * 1024 * 1024
# Sign-in for the laptop server: {"username": ..., "password": ...}. Gitignored; copy credentials.example.json.
CREDENTIALS_FILE = Path(os.environ.get("VFC_CREDENTIALS_FILE") or Path(__file__).resolve().parent / "credentials.json")
LOGIN_HOURS = 12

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
        # Sign-ins (cookie token -> user), kept in the database so they survive a restart (and Cloudflare, 4 Dec 2026).
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS logins (
                token TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                expires REAL NOT NULL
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
        conn.commit()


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


# ---------------- sign-ins ----------------
def start_login(username):
    token = secrets.token_urlsafe(32)
    with get_connection() as conn:
        conn.execute("DELETE FROM logins WHERE expires < ?", (time.time(),))
        conn.execute("INSERT INTO logins (token, username, expires) VALUES (?, ?, ?)",
                     (token, username, time.time() + LOGIN_HOURS * 3600))
        conn.commit()
    return token


def login_user(token):
    """The username signed in with this cookie token, or None."""
    if not token:
        return None
    with get_connection() as conn:
        row = conn.execute("SELECT username FROM logins WHERE token = ? AND expires > ?", (token, time.time())).fetchone()
    return row["username"] if row else None


def end_login(token):
    if token:
        with get_connection() as conn:
            conn.execute("DELETE FROM logins WHERE token = ?", (token,))
            conn.commit()


def create_user(username, password):
    hashed = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    with get_connection() as conn:
        try:
            conn.execute("INSERT INTO users (username, password_hash) VALUES (?, ?)", (username, hashed))
            conn.commit()
            return True
        except db.IntegrityError:
            return False


def verify_user(username, password):
    with get_connection() as conn:
        user = conn.execute("SELECT password_hash FROM users WHERE username = ?", (username,)).fetchone()
        if not user:
            return False
        return bcrypt.checkpw(password.encode("utf-8"), user["password_hash"].encode("utf-8"))


def all_participants():
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM participants ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]


def get_participant(pid):
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM participants WHERE id = ?", (pid,)).fetchone()
        return dict(row) if row else None


def next_id():
    with get_connection() as conn:
        rows = conn.execute("SELECT id FROM participants").fetchall()
        numbers = [int(r["id"][1:]) for r in rows if ID_PATTERN.fullmatch(r["id"])]
        return f"P{(max(numbers) + 1) if numbers else 1:03d}"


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


def create(body):
    clean, errors = check(body)
    if errors:
        return None, errors
    pid = next_id()
    created = now()
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO participants (id, name, gender, age, va_right, va_left, remarks, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, '')
        """, (pid, clean["name"], clean["gender"], clean["age"], clean["va_right"], clean["va_left"], clean["remarks"], created))
        conn.commit()
    return get_participant(pid), {}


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


def reports_of(pid):
    folder = REPORTS / pid
    if not folder.is_dir():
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
    path = REPORTS / pid / safe_name(name)
    return path if path.is_file() else None


def save_report(pid, name, data):
    """Returns an error message, or None when the file was saved. Ported from VFC web v1."""
    name = safe_name(name)
    if not name or Path(name).suffix.lower() not in REPORT_TYPES:
        return "Reports must be PDF, PNG or JPG files"
    if len(data) > MAX_REPORT_BYTES:
        return f"{name} is over 15 MB"
    if not data:
        return f"{name} is empty"
    folder = REPORTS / pid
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


def apply_credentials_file():
    """Make credentials.json's user and password valid (added, or password replaced) at every server start."""
    # On a cloud server (Azure, 12 Dec 2026) the sign-in comes from the environment, not from a file.
    env_user = (os.environ.get("VFC_ADMIN_USERNAME") or os.environ.get("VFC_ADMIN_USER") or "").strip()   # USER: Cloudflare name
    env_password = os.environ.get("VFC_ADMIN_PASSWORD", "")
    if env_user or env_password:
        if not env_user or not env_password:
            raise SystemExit("Set both VFC_ADMIN_USERNAME and VFC_ADMIN_PASSWORD")
        username, password = env_user, env_password
    elif CREDENTIALS_FILE.is_file():
        creds = json.loads(CREDENTIALS_FILE.read_text())
        username, password = str(creds.get("username", "")).strip(), str(creds.get("password", ""))
        if not username or not password:
            raise SystemExit(f"{CREDENTIALS_FILE.name} needs a username and a password")
    else:
        return None
    if verify_user(username, password):          # already right: skip the slow re-hash (it counts on Cloudflare)
        return username
    hashed = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    with get_connection() as conn:
        if not conn.execute("UPDATE users SET password_hash = ? WHERE username = ?", (hashed, username)).rowcount:
            conn.execute("INSERT INTO users (username, password_hash) VALUES (?, ?)", (username, hashed))
        conn.commit()
    return username


def seed_if_empty():
    init_db()
    from_file = apply_credentials_file()
    with get_connection() as conn:
        if not from_file and not conn.execute("SELECT id FROM users WHERE username = 'admin'").fetchone():
            if db.using_postgres():   # a public server must never start with admin/admin
                raise SystemExit("No sign-in set: put VFC_ADMIN_USERNAME and VFC_ADMIN_PASSWORD in the environment")
            create_user("admin", "admin")
        if not conn.execute("SELECT id FROM participants").fetchone():
            conn.execute("""
                INSERT INTO participants VALUES 
                ('P001', 'Ananya Rao', 'Female', 34, '6/9', '6/6', 'Control subject', ?, '')
            """, (now(),))                       # lab time, like every other date (was SQLite's UTC datetime('now'))
            conn.commit()