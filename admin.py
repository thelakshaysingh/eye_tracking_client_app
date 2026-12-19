"""The admin console's routes (19 Dec 2026). Every one needs the admin role; the page itself is static/admin/.

The admin manages doctors and watches what is going on. These answers never hold a participant's name, details, remarks,
reports or recordings: participants appear by ID, with counts. The headset routes (list, pair, rename, unpair) are
shared with the doctors, in relay/control.py.

    GET    /api/admin/overview                          who is signed in, open sessions, this week, what needs attention
    GET    /api/admin/doctors                           every doctor with their counts
    POST   /api/admin/doctors {name, username, password, mustChange}
    GET    /api/admin/doctors/{username}                one doctor: 8 weeks, participants by ID, recent activity
    PATCH  /api/admin/doctors/{username} {name}         the shown name (the username never changes: it names the folder)
    POST   /api/admin/doctors/{username}/password {password, mustChange}
    POST   /api/admin/doctors/{username}/signout
    POST   /api/admin/doctors/{username}/active {active}
    POST   /api/admin/headsets/{id}/end                 end the session that is open on that headset
    GET    /api/admin/log?kind=&before=                 the account log, newest first, 100 at a time
"""
from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Request

import accounts
import storage
from accounts import note, require_admin
from relay import uploads
from relay.hub import HeadsetHub

LOG_KINDS = ("Account", "Session", "Sign-in", "Download")
LOG_PAGE = 100
WEEKS = 8
LOW_BATTERY = 0.3


def log_lines(where: str = "", args: tuple = (), limit: int = LOG_PAGE) -> list[dict]:
    with storage.get_connection() as conn:
        rows = conn.execute(f"SELECT * FROM audit {where} ORDER BY id DESC LIMIT {int(limit)}", args).fetchall()
    return [{"id": r["id"], "at": r["at"], "by": r["by_user"], "kind": r["action"], "text": r["details"]} for r in rows]


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def clean_name(body: dict) -> str:
    return " ".join(str(body.get("name", "")).split())[:60]


def counts_by_doctor() -> dict[str, dict]:
    """{username: {participants: [...], weeks: [8 numbers, oldest first]}} from the participants and tests tables."""
    owners, tests = storage.doctors_by_participant(), storage.all_tests()
    progress = uploads.progress_by_participant(tests)
    this_week = monday(storage.local_now().date())
    out: dict[str, dict] = {}
    people: dict[str, dict] = {}
    for pid, doctor in owners.items():
        n = progress.get(pid, {"planned": 0, "toFill": 0})
        people[pid] = {"id": pid, "sessions": 0, "last": None, "planned": n["planned"], "recorded": n["planned"] - n["toFill"],
                       "toFill": n["toFill"]}
        out.setdefault(doctor, {"participants": [], "weeks": [0] * WEEKS})["participants"].append(people[pid])
    for t in tests:
        person = people.get(t["participant_id"])
        if not person or not t["started_at"]:
            continue
        person["sessions"] += 1
        person["last"] = max(person["last"] or "", t["started_at"])
        ago = (this_week - monday(date.fromisoformat(t["started_at"][:10]))).days // 7
        if 0 <= ago < WEEKS:
            out[owners[person["id"]]]["weeks"][WEEKS - 1 - ago] += 1
    for d in out.values():
        d["participants"].sort(key=lambda p: (p["last"] or "", p["id"]), reverse=True)
    return out


def create_router(hub: HeadsetHub) -> APIRouter:
    router = APIRouter(prefix="/api/admin")

    def doctor_or_404(username: str) -> dict:
        user = accounts.get_user(username)
        if not user or user["role"] != "doctor":
            raise HTTPException(404, "There is no doctor with that username")
        return user

    def row(user: dict, counts: dict) -> dict:
        """One doctor as the console shows them."""
        mine = counts.get(user["username"], {"participants": [], "weeks": [0] * WEEKS})
        signin, people = accounts.signin_of(user["username"]), mine["participants"]
        planned, to_fill = sum(p["planned"] for p in people), sum(p["toFill"] for p in people)
        with storage.get_connection() as conn:
            last = conn.execute("SELECT MAX(at) FROM audit WHERE by_user = ? AND action = 'Sign-in'", (user["username"],)).fetchone()[0]
        seen = storage.local_from_timestamp(signin["last_seen"]).isoformat(timespec="seconds") if signin else None
        return {"username": user["username"], "name": user["name"] or user["username"], "active": bool(user["active"]),
                "mustChange": bool(user["must_change"]), "signedIn": signin is not None,
                "lastActive": max(filter(None, (seen, last)), default=None), "participants": len(people),
                "weeks": mine["weeks"], "planned": planned, "recorded": planned - to_fill, "toFill": to_fill}

    def rows() -> list[dict]:
        counts = counts_by_doctor()
        return [row(u, counts) for u in accounts.all_doctors()]

    def open_sessions(admin: dict) -> list[dict]:
        since = {s["test_id"]: s["opened_at"] for s in storage.open_segments()}
        return [{"headset": h["id"], "headsetName": h["name"], "doctor": h["doctor"], "participant": h["participant"],
                 "status": h["status"], "pauseReason": h["pauseReason"], "online": h["online"], "trial": h["trial"], "total": h["total"],
                 "since": since.get(hub.runs[h["id"]].test_id) if h["id"] in hub.runs else None}
                for h in hub.views(admin) if h["doctor"] is not None]

    def has_open_session(username: str) -> bool:
        return any(hub.session_owner(h["device_id"]) == username for h in hub.store.all())

    @router.get("/overview")
    def overview(request: Request):
        admin = require_admin(request)
        doctors, headsets, live = rows(), hub.views(admin), open_sessions(admin)
        attention = []
        waiting = sum(d == "" for d in storage.doctors_by_participant().values())
        old = storage.old_data_doctor()
        if waiting and accounts.get_user(old) is None:
            attention.append({"kind": "oldData", "text": f"{waiting} participant{'s' if waiting != 1 else ''} from before accounts"
                              f" will go to {old}. Create that account", "username": old})
        for d in doctors:
            if d["active"] and not d["lastActive"]:
                attention.append({"kind": "doctor", "text": f"{d['name']} has never signed in", "username": d["username"]})
        today = storage.local_now().date()
        with storage.get_connection() as conn:
            wrong = conn.execute("SELECT at, details FROM audit WHERE action = 'Sign-in' AND by_user IS NULL AND at >= ?"
                                 " ORDER BY id DESC LIMIT 3", ((today - timedelta(days=1)).isoformat(),)).fetchall()
        attention += [{"kind": "log", "text": w["details"], "at": w["at"]} for w in wrong]
        attention += [{"kind": "headset", "text": f"{h['name']} is at {round(h['battery'] * 100)} % battery"}
                      for h in headsets if h["online"] and h["battery"] is not None and h["battery"] < LOW_BATTERY]
        return {"today": today.isoformat(), "signedIn": sum(d["signedIn"] for d in doctors), "active": sum(d["active"] for d in doctors),
                "doctors": len(doctors), "names": {d["username"]: d["name"] for d in doctors}, "open": live,
                "headsetsOnline": sum(h["online"] for h in headsets), "headsets": len(headsets),
                "thisWeek": sum(d["weeks"][-1] for d in doctors), "lastWeek": sum(d["weeks"][-2] for d in doctors),
                "toFill": sum(d["toFill"] for d in doctors), "attention": attention, "log": log_lines(limit=5)}

    @router.get("/doctors")
    def list_doctors(request: Request):
        require_admin(request)
        return {"doctors": rows()}

    @router.post("/doctors")
    def add_doctor(body: dict, request: Request):
        admin = require_admin(request)
        name, username, password = clean_name(body), str(body.get("username", "")).strip(), str(body.get("password", ""))
        if not name:
            return {"error": "Enter the doctor's name", "field": "name"}
        if not storage.USERNAME.fullmatch(username) or username == "admin":
            return {"error": "Username: 3 to 30 small letters, digits, _ or -, starting with a letter or digit", "field": "username"}
        problem = accounts.password_problem(password)
        if problem:
            return {"error": problem, "field": "password"}
        if not accounts.create_user(username, password, name=name, must_change=body.get("mustChange") is not False, by=admin["username"]):
            return {"error": "That username is taken. Usernames are never used twice", "field": "username"}
        note("Account", f"Created the account {username}", by=admin["username"], target=username)
        return {"username": username}

    @router.get("/doctors/{username}")
    def one_doctor(username: str, request: Request):
        require_admin(request)
        user, counts = doctor_or_404(username), counts_by_doctor()
        this_week = monday(storage.local_now().date())
        return {"doctor": row(user, counts), "createdAt": user["created_at"],
                "weekStarts": [(this_week - timedelta(weeks=WEEKS - 1 - i)).isoformat() for i in range(WEEKS)],
                "participants": counts.get(username, {"participants": []})["participants"],
                "log": log_lines("WHERE by_user = ? OR target = ?", (username, username), 8)}

    @router.patch("/doctors/{username}")
    def rename(username: str, body: dict, request: Request):
        admin = require_admin(request)
        doctor_or_404(username)
        name = clean_name(body)
        if not name:
            return {"error": "Enter the doctor's name", "field": "name"}
        with storage.get_connection() as conn:
            conn.execute("UPDATE users SET name = ? WHERE username = ?", (name, username))
            conn.commit()
        note("Account", f"Changed the shown name of {username}", by=admin["username"], target=username)
        return {"ok": True}

    @router.post("/doctors/{username}/password")
    def new_password(username: str, body: dict, request: Request):
        admin = require_admin(request)
        doctor_or_404(username)
        password = str(body.get("password", ""))
        problem = accounts.password_problem(password)
        if problem:
            return {"error": problem, "field": "password"}
        accounts.set_password(username, password, must_change=body.get("mustChange") is not False)
        accounts.end_signin(username)
        note("Account", f"Set a new password for {username}", by=admin["username"], target=username)
        return {"ok": True}

    @router.post("/doctors/{username}/signout")
    def sign_out(username: str, request: Request):
        admin = require_admin(request)
        doctor_or_404(username)
        if accounts.end_signin(username):
            note("Account", f"Signed out {username}", by=admin["username"], target=username)
        return {"ok": True}

    @router.post("/doctors/{username}/active")
    def set_active(username: str, body: dict, request: Request):
        admin = require_admin(request)
        doctor_or_404(username)
        active = body.get("active") is True
        if not active and has_open_session(username):
            return {"error": "This doctor has a session open. End it first, or wait until it finishes"}
        with storage.get_connection() as conn:
            conn.execute("UPDATE users SET active = ? WHERE username = ?", (int(active), username))
            conn.commit()
        if not active:
            accounts.end_signin(username)
        note("Account", f"{'Enabled' if active else 'Disabled'} {username}", by=admin["username"], target=username)
        return {"ok": True}

    @router.post("/headsets/{device_id}/end")
    async def end_session(device_id: str, request: Request):
        admin = require_admin(request)
        record, owner = hub.store.get(device_id), hub.session_owner(device_id)
        if record is None:
            raise HTTPException(404, "No paired headset with that ID")
        if owner is None:
            return {"error": "No session is open on that headset"}
        pid, run = hub.session_participant(device_id), hub.runs.get(device_id)
        problem = await hub.end_session(device_id)
        if problem:
            return {"error": problem}
        if run:
            storage.log_event(run.test_id, "ended by the admin", segment=run.segment, by=admin["username"])
            uploads.write_manifest(run.test_id)
        note("Session", f"Ended the session of {pid} on {record['name']}, run by {owner or 'nobody'}", by=admin["username"], target=owner)
        return {"ok": True}

    @router.get("/log")
    def log(request: Request, kind: str = "", before: int = 0):
        require_admin(request)
        where, args = [], []
        if kind in LOG_KINDS:
            where.append("action = ?")
            args.append(kind)
        if before > 0:
            where.append("id < ?")
            args.append(before)
        lines = log_lines(f"WHERE {' AND '.join(where)}" if where else "", tuple(args))
        return {"log": lines, "kinds": LOG_KINDS, "more": len(lines) == LOG_PAGE}

    return router
