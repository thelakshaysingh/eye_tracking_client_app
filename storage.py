from datetime import datetime
import re

GENDERS = ["Female", "Male", "Other", "Prefer not to say"][cite: 5]
ACUITY = ["6/5", "6/6", "6/9", "6/12", "6/18", "6/24", "6/36", "6/60", "Below 6/60"][cite: 5]
ID_PATTERN = re.compile(r"P\d{3,6}")[cite: 5]

def now():
    return datetime.now().isoformat(timespec="seconds")[cite: 5]

async def verify_user(db, username, password):
    res = await db.prepare("SELECT password FROM users WHERE username = ?").bind(username).first()
    if not res:
        return False
    return res["password"] == password

async def all_participants(db):
    res = await db.prepare("SELECT * FROM participants ORDER BY created_at DESC").all()
    return res.results or []

async def get_participant(db, pid):
    res = await db.prepare("SELECT * FROM participants WHERE id = ?").bind(pid).first()
    return dict(res) if res else None

async def next_id(db):
    res = await db.prepare("SELECT id FROM participants").all()
    rows = res.results or []
    numbers = [int(r["id"][1:]) for r in rows if ID_PATTERN.fullmatch(r["id"])][cite: 5]
    return f"P{(max(numbers) + 1) if numbers else 1:03d}"[cite: 5]

async def create(db, body):
    pid = await next_id(db)
    name = str(body.get("name", "")).strip()
    gender = str(body.get("gender", ""))
    age = int(body.get("age", 0)) if str(body.get("age", "")).isdigit() else 0
    va_right = str(body.get("va_right", ""))
    va_left = str(body.get("va_left", ""))
    remarks = str(body.get("remarks", "")).strip()
    created = now()

    await db.prepare("""
        INSERT INTO participants (id, name, gender, age, va_right, va_left, remarks, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, '')
    """).bind(pid, name, gender, age, va_right, va_left, remarks, created).run()

    return await get_participant(db, pid), {}

async def update(db, pid, body):
    await db.prepare("""
        UPDATE participants
        SET name = ?, gender = ?, age = ?, va_right = ?, va_left = ?, remarks = ?, updated_at = ?
        WHERE id = ?
    """).bind(
        body.get("name"), body.get("gender"), int(body.get("age", 0)),
        body.get("va_right", ""), body.get("va_left", ""), body.get("remarks", ""), now(), pid
    ).run()
    return await get_participant(db, pid), {}

async def all_tests(db):
    res = await db.prepare("SELECT * FROM tests").all()
    return res.results or []

async def tests_of(db, pid):
    res = await db.prepare("SELECT * FROM tests WHERE participant_id = ? ORDER BY started_at DESC").bind(pid).all()
    return res.results or []