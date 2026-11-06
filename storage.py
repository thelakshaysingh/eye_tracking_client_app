from datetime import datetime
from pathlib import Path
import re
import sqlite3
import bcrypt

DATA_DIR = Path(__file__).resolve().parent / "data"
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "vfc.db"
REPORTS = DATA_DIR / "reports"
REPORT_TYPES = {".pdf", ".png", ".jpg", ".jpeg"}
MAX_REPORT_BYTES = 15 * 1024 * 1024

GENDERS = ["Female", "Male", "Other", "Prefer not to say"]
ACUITY = ["6/5", "6/6", "6/9", "6/12", "6/18", "6/24", "6/36", "6/60", "Below 6/60"]
ID_PATTERN = re.compile(r"P\d{3,6}")


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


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
                FOREIGN KEY (participant_id) REFERENCES participants (id)
            )
        """)
        conn.commit()


def now():
    return datetime.now().isoformat(timespec="seconds")


def create_user(username, password):
    hashed = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    with get_connection() as conn:
        try:
            conn.execute("INSERT INTO users (username, password_hash) VALUES (?, ?)", (username, hashed))
            conn.commit()
            return True
        except sqlite3.IntegrityError:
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


def reports_of(pid):
    folder = REPORTS / pid
    if not folder.is_dir():
        return []
    files = [f for f in folder.iterdir() if f.is_file()]
    return [
        {
            "name": f.name,
            "bytes": f.stat().st_size,
            "added": datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds"),
        }
        for f in sorted(files, key=lambda f: f.stat().st_mtime)
    ]


def seed_if_empty():
    init_db()
    with get_connection() as conn:
        if not conn.execute("SELECT id FROM users WHERE username = 'admin'").fetchone():
            create_user("admin", "admin")
        if not conn.execute("SELECT id FROM participants").fetchone():
            conn.execute("""
                INSERT INTO participants VALUES 
                ('P001', 'Ananya Rao', 'Female', 34, '6/9', '6/6', 'Control subject', datetime('now'), '')
            """)
            conn.commit()