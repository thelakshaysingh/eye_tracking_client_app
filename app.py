from datetime import datetime
from pathlib import Path
import re
import secrets
import time
import uuid

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

import storage

HERE = Path(__file__).resolve().parent
app = FastAPI()
storage.seed_if_empty()

sessions = {}  # session token -> username

ALLOWED = {
    "login": ["patient.assign"],
    "ready": ["test.start", "test.cancel", "session.end"],
    "running": ["test.pause", "test.skipTrial", "test.cancel"],
    "paused": ["test.resume", "test.skipTrial", "test.cancel"],
    "done": ["session.end"],
}
TRIAL_SECONDS = 1
AT_LOGIN = {
    "status": "login",
    "participant": None,
    "eye": None,
    "trial": 0,
    "total": 0,
    "results": [],
    "trial_started": 0,
    "test_id": None,
    "test_started": None,
}

headsets = {
    "quest-7f3a9c2e": {
        "name": "Clinic room Quest",
        "online": True,
        "battery": 0.82,
        "status": "running",
        "participant": "P004",
        "eye": "both",
        "trial": 8,
        "total": 24,
        "results": ["ok", "ok", "skipped", "ok", "ok", "ok", "ok"],
        "trial_started": time.time(),
        "test_id": "T-seed",
        "test_started": storage.now(),
    },
    "desktop-1c9e4b7a": {"name": "Unity editor", "online": True, "battery": None, **AT_LOGIN},
    "quest-b2e05d4f": {"name": "Spare Quest", "online": False, "battery": 0.41, **AT_LOGIN},
}


def require_user(request: Request):
    user = sessions.get(request.cookies.get("session"))
    if not user:
        raise HTTPException(401, "Sign in first")
    return user


# ---------------- Web Routes ----------------
@app.get("/")
def home():
    return FileResponse(HERE / "static" / "index.html")


@app.post("/api/login")
def login(body: dict, response: Response):
    username = str(body.get("username", "")).strip()
    password = str(body.get("password", ""))

    if not storage.verify_user(username, password):
        raise HTTPException(401, "Wrong username or password")

    token = secrets.token_urlsafe(32)
    sessions[token] = username
    response.set_cookie("session", token, httponly=True, samesite="lax", max_age=12 * 3600)
    return {"user": username}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    sessions.pop(request.cookies.get("session"), None)
    response.delete_cookie("session")
    return {"ok": True}


@app.get("/api/me")
def me(request: Request):
    return {"user": require_user(request)}


@app.get("/api/participants")
def list_participants(request: Request):
    require_user(request)
    tests = storage.all_tests()
    today = datetime.now().date().isoformat()
    people = []
    for p in storage.all_participants():
        mine = [t for t in tests if t["participant_id"] == p["id"]]
        people.append({**p, "tests": len(mine), "last_test": max((t["started_at"] for t in mine), default="")})
    return {
        "participants": people,
        "next_id": storage.next_id(),
        "tests_today": sum(t["started_at"][:10] == today for t in tests),
    }


@app.post("/api/participants")
def create_participant(body: dict, request: Request):
    require_user(request)
    participant, errors = storage.create(body)
    return {"participant": participant, "errors": errors}


@app.get("/api/participants/{pid}")
def get_participant(pid: str, request: Request):
    require_user(request)
    participant = storage.get_participant(pid)
    if not participant:
        raise HTTPException(404, "That participant doesn't exist")
    return {
        "participant": participant,
        "reports": storage.reports_of(pid),
        "tests": storage.tests_of(pid),
        "options": {"genders": storage.GENDERS, "acuity": storage.ACUITY},
    }


@app.get("/api/options")
def options(request: Request):
    require_user(request)
    return {"genders": storage.GENDERS, "acuity": storage.ACUITY, "next_id": storage.next_id()}


@app.put("/api/participants/{pid}")
def update_participant(pid: str, body: dict, request: Request):
    require_user(request)
    participant, errors = storage.update(pid, body)
    return {"participant": participant, "errors": errors}


# ---------------- Headsets ----------------
def all_headsets():
    hidden = ("trial_started", "test_id", "test_started")
    return [
        {"id": hid, **{k: v for k, v in h.items() if k not in hidden}, "allowed": ALLOWED[h["status"]] if h["online"] else []}
        for hid, h in headsets.items()
    ]


@app.get("/api/headsets")
def list_headsets(request: Request):
    require_user(request)
    return {"headsets": all_headsets()}


# Static assets
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")