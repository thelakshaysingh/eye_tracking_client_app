"""Accounts, sign-ins and the account log (19 Dec 2026).

Two roles:
  doctor  registers participants and tests them; sees only their own participants
  admin   manages doctors and headsets; sees participant IDs and counts, never names or recordings (admin.py)

The main admin is the one in credentials.json (laptop), /etc/vfc.env (Azure) or the Cloudflare secrets. Its password is
set again at every server start, so it is changed there, not on the website. Doctors are created on the admin console.

One sign-in per account: a new sign-in replaces the account's row in `signins`, so the earlier computer's cookie stops
working at its next request (the website asks every 3 s). Signing in where the account is already open needs a yes
(`takeover`). A running test is not touched: the server runs it, not the browser.

Two cookies (21 Dec 2026), so the admin console and a doctor's pages can be open side by side in one browser: the admin's
sign-in is kept in `admin_session`, a doctor's in `session`. The admin console's requests say which one they mean with
the header X-VFC-Console: admin (and every /api/admin/... route reads the admin cookie).

    POST /api/login        {username, password, takeover?}   409 {openElsewhere} when a yes is needed
    POST /api/logout
    GET  /api/me                                             {user, name, role, mustChange}
    POST /api/me/password  {current, new}                    doctors only
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from pathlib import Path

import bcrypt
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

import db
import storage

# Sign-in of the laptop server: {"username": ..., "password": ...}. Gitignored; copy credentials.example.json.
CREDENTIALS_FILE = Path(os.environ.get("VFC_CREDENTIALS_FILE") or Path(__file__).resolve().parent / "credentials.json")
LOGIN_HOURS = 12
QUIET_S = 300                 # a sign-in silent for this long (closed laptop) is replaced without asking
SAVE_SEEN_S = 60              # "last active" is written at most this often (on Cloudflare each write saves the database)
MIN_PASSWORD, MAX_PASSWORD_BYTES = 12, 72      # bcrypt reads at most 72 bytes
MAX_WRONG, WRONG_WINDOW_S = 5, 300

DOCTOR_COOKIE, ADMIN_COOKIE = "session", "admin_session"

_seen: dict[str, float] = {}                   # username -> last request, newer than the saved last_seen
_wrong: dict[tuple, list[float]] = {}          # (username, client) -> times of recent wrong passwords


# ---------------- the account log ----------------
def note(action: str, details: str, by: str | None = None, target: str | None = None) -> None:
    """One line of the account log. action: Sign-in | Account | Session | Download. Never a participant's name."""
    with storage.get_connection() as conn:
        conn.execute("INSERT INTO audit (at, by_user, action, target, details) VALUES (?, ?, ?, ?, ?)",
                     (storage.now(), by, action, target, details))
        conn.commit()


# ---------------- users ----------------
def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


NOBODY = hash_password(secrets.token_urlsafe(16))      # checked for unknown usernames, so they take as long as real ones


def get_user(username: str) -> dict | None:
    with storage.get_connection() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    return dict(row) if row else None


def all_doctors() -> list[dict]:
    with storage.get_connection() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM users WHERE role = 'doctor' ORDER BY id").fetchall()]


def verify_user(username: str, password: str) -> dict | None:
    """The account, when the password is right (also if it is disabled)."""
    user = get_user(username)
    raw = password.encode("utf-8")
    if len(raw) > MAX_PASSWORD_BYTES:
        return None
    right = bcrypt.checkpw(raw, (user["password_hash"] if user else NOBODY).encode("utf-8"))
    return user if user and right else None


def password_problem(password: str) -> str | None:
    if len(password) < MIN_PASSWORD:
        return f"The password needs at least {MIN_PASSWORD} characters"
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return f"The password can have at most {MAX_PASSWORD_BYTES} characters"
    return None


def create_user(username: str, password: str, *, name: str = "", role: str = "doctor", must_change: bool = False,
                by: str | None = None) -> bool:
    """False when the username is taken (also by a disabled account)."""
    with storage.get_connection() as conn:
        try:
            conn.execute("INSERT INTO users (username, password_hash, name, role, active, must_change, created_at, created_by)"
                         " VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
                         (username, hash_password(password), name, role, int(must_change), storage.now(), by))
            conn.commit()
        except db.IntegrityError:
            return False
    if role == "doctor":
        storage.give_old_participants()
    return True


def set_password(username: str, password: str, must_change: bool = False) -> None:
    with storage.get_connection() as conn:
        conn.execute("UPDATE users SET password_hash = ?, must_change = ? WHERE username = ?",
                     (hash_password(password), int(must_change), username))
        conn.commit()


# ---------------- sign-ins ----------------
def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def signin_of(username: str) -> dict | None:
    """The account's sign-in that still works, with its newest last_seen; or None."""
    with storage.get_connection() as conn:
        row = conn.execute("SELECT * FROM signins WHERE username = ? AND expires > ?", (username, time.time())).fetchone()
    if not row:
        return None
    return {**dict(row), "last_seen": max(row["last_seen"], _seen.get(username, 0))}


def start_signin(username: str, client: str | None) -> str:
    """Replaces whatever sign-in the account had. Returns the new token, which only the browser's cookie keeps."""
    token, at, old = secrets.token_urlsafe(32), time.time(), signin_of(username)
    with storage.get_connection() as conn:
        conn.execute("INSERT OR REPLACE INTO signins (username, token_hash, previous_hash, started_at, last_seen, expires, client)"
                     " VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (username, hash_token(token), old["token_hash"] if old else None, storage.now(), at, at + LOGIN_HOURS * 3600, client))
        conn.commit()
    _seen[username] = at
    return token


def end_signin(username: str) -> bool:
    with storage.get_connection() as conn:
        ended = conn.execute("DELETE FROM signins WHERE username = ?", (username,)).rowcount
        conn.commit()
    _seen.pop(username, None)
    return bool(ended)


def signed_in(token: str | None) -> dict | None:
    """The active account this cookie belongs to, or None."""
    if not token:
        return None
    at = time.time()
    with storage.get_connection() as conn:
        row = conn.execute("SELECT u.*, s.last_seen AS last_seen FROM signins s JOIN users u ON u.username = s.username"
                           " WHERE s.token_hash = ? AND s.expires > ? AND u.active = 1", (hash_token(token), at)).fetchone()
        if not row:
            return None
        user = dict(row)
        if at - user["last_seen"] > SAVE_SEEN_S:
            conn.execute("UPDATE signins SET last_seen = ? WHERE token_hash = ?", (at, hash_token(token)))
            conn.commit()
    _seen[user["username"]] = at
    return user


def was_replaced(token: str | None) -> bool:
    """This cookie's sign-in ended because the account was opened on another computer."""
    if not token:
        return False
    with storage.get_connection() as conn:
        return conn.execute("SELECT 1 FROM signins WHERE previous_hash = ?", (hash_token(token),)).fetchone() is not None


# ---------------- the checks every route uses ----------------
def from_console(request: Request) -> bool:
    """A request from the admin console: it reads and writes the admin's cookie, not the doctor's."""
    return request.headers.get("x-vfc-console") == "admin" or request.url.path.startswith("/api/admin")


def cookie_name(request: Request) -> str:
    return ADMIN_COOKIE if from_console(request) else DOCTOR_COOKIE


def session_token(request: Request) -> str | None:
    return request.cookies.get(cookie_name(request))


def require_user(request: Request) -> dict:
    """Anyone signed in (doctor or admin). While a doctor still has to choose their own password, nothing else works."""
    token = session_token(request)
    user = signed_in(token)
    if not user:
        raise HTTPException(401, "You were signed out because this account was signed in on another computer."
                            if was_replaced(token) else "Sign in first")
    if user["must_change"]:
        raise HTTPException(403, "Choose your own password first")
    request.state.who = user["username"]             # for the server's `monitor` (relay/watch.py)
    return user


def require_doctor(request: Request) -> dict:
    user = require_user(request)
    if user["role"] != "doctor":
        raise HTTPException(403, "The admin account doesn't open participants or run tests. Sign in as a doctor")
    return user


def require_admin(request: Request) -> dict:
    user = require_user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "Only the admin can do this")
    return user


def own_participant(user: dict, pid: str) -> dict:
    """The participant, only if they belong to this doctor. Otherwise 404, which doesn't say whether the ID exists."""
    person = storage.get_participant(pid)
    if not person or person["doctor"] != user["username"]:
        raise HTTPException(404, "That participant doesn't exist")
    return person


def own_test(user: dict, test_id: str) -> dict:
    """The session's row, only if its participant belongs to this doctor."""
    info = storage.test_info(test_id)
    person = storage.get_participant(info["participant_id"]) if info else None
    if not person or person["doctor"] != user["username"]:
        raise HTTPException(404, "That session doesn't exist")
    return info


# ---------------- wrong passwords ----------------
def client_of(request: Request) -> str:
    if request.client and request.client.host:
        return request.client.host
    return request.headers.get("cf-connecting-ip", "unknown")      # Cloudflare sets it; there request.client is empty


def blocked(key: tuple) -> bool:
    recent = [t for t in _wrong.get(key, []) if time.time() - t < WRONG_WINDOW_S]
    if recent:
        _wrong[key] = recent
    else:
        _wrong.pop(key, None)
    return len(recent) >= MAX_WRONG


def wrong_password(key: tuple, user: dict | None) -> None:
    if len(_wrong) > 5000:                                          # someone is trying many names: forget the oldest
        for old in list(_wrong)[:1000]:
            del _wrong[old]
    _wrong.setdefault(key, []).append(time.time())
    if len(_wrong[key]) == MAX_WRONG:
        # a name nobody has is not written down: people type passwords into the wrong box
        who = user["username"] if user else "an unknown username"
        note("Sign-in", f"{MAX_WRONG} wrong passwords for {who}. Blocked for {WRONG_WINDOW_S // 60} minutes",
             target=user["username"] if user else None)


# ---------------- the routes ----------------
def me_of(user: dict) -> dict:
    return {"user": user["username"], "name": user["name"] or user["username"], "role": user["role"],
            "mustChange": bool(user["must_change"])}


def create_router() -> APIRouter:
    router = APIRouter()

    @router.post("/api/login")
    def login(body: dict, request: Request, response: Response):
        username, password = str(body.get("username", "")).strip(), str(body.get("password", ""))
        client = client_of(request)
        key = (username[:80], client)
        if blocked(key):
            raise HTTPException(429, "Too many wrong passwords. Wait 5 minutes and try again")
        user = verify_user(username, password)
        if not user:
            wrong_password(key, get_user(username))
            raise HTTPException(401, "Wrong username or password")
        if not user["active"]:
            raise HTTPException(403, "This account is disabled. Ask the admin")
        _wrong.pop(key, None)

        name = ADMIN_COOKIE if user["role"] == "admin" else DOCTOR_COOKIE       # the other role's sign-in stays
        old, cookie = signin_of(username), request.cookies.get(name)
        elsewhere = old is not None and not (cookie and hash_token(cookie) == old["token_hash"])
        quiet = time.time() - old["last_seen"] if old else 0
        if elsewhere and quiet < QUIET_S and body.get("takeover") is not True:
            return JSONResponse({"openElsewhere": True, "quietSeconds": int(quiet),
                                 "detail": "This account is signed in on another computer"}, status_code=409)
        token = start_signin(username, client)
        request.state.who = username
        note("Sign-in", "Signed in, and signed out another computer" if elsewhere and quiet < QUIET_S else "Signed in", by=username)
        response.set_cookie(name, token, httponly=True, samesite="lax", max_age=LOGIN_HOURS * 3600,
                            secure=request.url.scheme == "https")
        return me_of(user)

    @router.post("/api/logout")
    def logout(request: Request, response: Response):
        user = signed_in(session_token(request))
        if user:
            end_signin(user["username"])
        response.delete_cookie(cookie_name(request))
        return {"ok": True}

    @router.get("/api/me")
    def me(request: Request):
        user = signed_in(session_token(request))
        if not user:
            require_user(request)                  # the 401, with its reason
        request.state.who = user["username"]
        return me_of(user)

    @router.post("/api/me/password")
    def change_password(body: dict, request: Request):
        user = signed_in(session_token(request))
        if not user:
            require_user(request)
        if user["role"] != "doctor":
            raise HTTPException(400, "The admin's password is changed in the server's settings")
        key = (user["username"], client_of(request))
        if blocked(key):
            raise HTTPException(429, "Too many wrong passwords. Wait 5 minutes and try again")
        current, new = str(body.get("current", "")), str(body.get("new", ""))
        if not verify_user(user["username"], current):
            wrong_password(key, user)
            return {"error": "The current password is wrong"}
        problem = password_problem(new) or ("Choose a password that differs from the current one" if new == current else None)
        if problem:
            return {"error": problem}
        set_password(user["username"], new)
        note("Account", "Changed their own password", by=user["username"], target=user["username"])
        return {"ok": True}

    return router


# ---------------- at server start ----------------
def apply_credentials() -> str | None:
    """Make the configured admin's username and password valid (added, or password replaced) at every server start."""
    # On a cloud server the sign-in comes from the environment, not from a file.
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
    # An earlier configured admin, or the laptop's first admin/admin, must not stay open next to the new one.
    with storage.get_connection() as conn:
        conn.execute("UPDATE users SET active = 0 WHERE username <> ? AND (role = 'admin' OR username = 'admin')"
                     " AND (created_by IS NULL OR created_by = 'server settings')", (username,))
        conn.commit()
    user = get_user(username)
    if not user:
        create_user(username, password, role="admin", by="server settings")
        return username
    if user["role"] != "admin" and storage.participants_of(username):
        raise SystemExit(f"The admin in the server's settings ({username}) is a doctor who has participants. Choose another admin username")
    if not verify_user(username, password):      # already right: skip the slow re-hash (it counts on Cloudflare)
        set_password(username, password)
    with storage.get_connection() as conn:
        conn.execute("UPDATE users SET role = 'admin', active = 1, must_change = 0 WHERE username = ?", (username,))
        conn.commit()
    return username


def prepare() -> None:
    """Tables, the admin account, the sample participant, and the one-time move of participants from before accounts."""
    if not storage.USERNAME.fullmatch(storage.old_data_doctor()):
        raise SystemExit(f"VFC_OLD_DATA_DOCTOR={storage.old_data_doctor()} can't be a folder name. Use a doctor's username:"
                         " 3 to 30 small letters, digits, _ or -")
    storage.init_db()
    with storage.get_connection() as conn:       # 21 Dec 2026: nobody is asked to choose their own password any more
        conn.execute("UPDATE users SET must_change = 0 WHERE must_change <> 0")
        conn.commit()
    if not apply_credentials():
        admin = get_user("admin")
        if not admin:
            if db.using_postgres():              # a public server must never start with admin/admin
                raise SystemExit("No sign-in set: put VFC_ADMIN_USERNAME and VFC_ADMIN_PASSWORD in the environment")
            create_user("admin", "admin", role="admin")
        elif admin["role"] != "admin" or not admin["active"]:      # made before accounts had roles
            with storage.get_connection() as conn:
                conn.execute("UPDATE users SET role = 'admin', active = 1 WHERE username = 'admin'")
                conn.commit()
    storage.add_sample_participant()
    storage.give_old_participants()
