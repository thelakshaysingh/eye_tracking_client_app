import secrets
import time
import uuid
import re
from datetime import datetime

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from workers import asgi

import storage

app = FastAPI()

sessions = {}  # session token -> username

ALLOWED = {
    "login": ["patient.assign"],
    "ready": ["test.start", "test.cancel", "session.end"],
    "running": ["test.pause", "test.skipTrial", "test.cancel"],
    "paused": ["test.resume", "test.skipTrial", "test.cancel"],
    "done": ["session.end"],
}[cite: 1]
TRIAL_SECONDS = 1[cite: 1]
AT_LOGIN = {"status": "login", "participant": None, "eye": None, "trial": 0, "total": 0, "results": [],
            "trial_started": 0, "test_id": None, "test_started": None}[cite: 1]

headsets = {
    "quest-7f3a9c2e": {"name": "Clinic room Quest", "online": True, "battery": 0.82,
                       "status": "running", "participant": "P004", "eye": "both", "trial": 8, "total": 24,
                       "results": ["ok", "ok", "skipped", "ok", "ok", "ok", "ok"], "trial_started": time.time(),
                       "test_id": "T-seed", "test_started": storage.now()},
    "desktop-1c9e4b7a": {"name": "Unity editor", "online": True, "battery": None, **AT_LOGIN},
    "quest-b2e05d4f": {"name": "Spare Quest", "online": False, "battery": 0.41, **AT_LOGIN},
}[cite: 1]

def require_user(request: Request):
    user = sessions.get(request.cookies.get("session"))
    if not user:
        raise HTTPException(401, "Sign in first")[cite: 1]
    return user

def get_db(request: Request):
    return request.scope["env"].DB

@app.post("/api/login")
async def login(body: dict, request: Request, response: Response):
    db = get_db(request)
    username = str(body.get("username", "")).strip()[cite: 1]
    password = str(body.get("password", ""))[cite: 1]
    
    if not await storage.verify_user(db, username, password):
        raise HTTPException(401, "Wrong username or password")[cite: 1]
        
    token = secrets.token_urlsafe(32)[cite: 1]
    sessions[token] = username[cite: 1]
    response.set_cookie("session", token, httponly=True, samesite="lax", max_age=12 * 3600)[cite: 1]
    return {"user": username}[cite: 1]

@app.post("/api/logout")
def logout(request: Request, response: Response):
    sessions.pop(request.cookies.get("session"), None)[cite: 1]
    response.delete_cookie("session")[cite: 1]
    return {"ok": True}[cite: 1]

@app.get("/api/me")
def me(request: Request):
    return {"user": require_user(request)}[cite: 1]

@app.get("/api/participants")
async def list_participants(request: Request):
    require_user(request)[cite: 1]
    db = get_db(request)
    tests = await storage.all_tests(db)
    today = datetime.now().date().isoformat()[cite: 1]
    people = []
    for p in await storage.all_participants(db):
        mine = [t for t in tests if t["participant_id"] == p["id"]][cite: 1]
        people.append({**p, "tests": len(mine), "last_test": max((t["started_at"] for t in mine), default="")})[cite: 1]
    return {"participants": people, "next_id": await storage.next_id(db),
            "tests_today": sum(t["started_at"][:10] == today for t in tests)}[cite: 1]

@app.post("/api/participants")
async def create_participant(body: dict, request: Request):
    require_user(request)[cite: 1]
    db = get_db(request)
    participant, errors = await storage.create(db, body)
    return {"participant": participant, "errors": errors}[cite: 1]

@app.get("/api/participants/{pid}")
async def get_participant(pid: str, request: Request):
    require_user(request)[cite: 1]
    db = get_db(request)
    participant = await storage.get_participant(db, pid)
    if not participant:
        raise HTTPException(404, "That participant doesn't exist")[cite: 1]
    return {"participant": participant, "reports": [], "tests": await storage.tests_of(db, pid),
            "options": {"genders": storage.GENDERS, "acuity": storage.ACUITY}}[cite: 1]

@app.get("/api/options")
async def options(request: Request):
    require_user(request)[cite: 1]
    db = get_db(request)
    return {"genders": storage.GENDERS, "acuity": storage.ACUITY, "next_id": await storage.next_id(db)}[cite: 1]

@app.put("/api/participants/{pid}")
async def update_participant(pid: str, body: dict, request: Request):
    require_user(request)[cite: 1]
    db = get_db(request)
    participant, errors = await storage.update(db, pid, body)
    return {"participant": participant, "errors": errors}[cite: 1]

def all_headsets():
    hidden = ("trial_started", "test_id", "test_started")[cite: 1]
    return [{"id": hid, **{k: v for k, v in h.items() if k not in hidden},
             "allowed": ALLOWED[h["status"]] if h["online"] else []}[cite: 1]
            for hid, h in headsets.items()][cite: 1]

@app.get("/api/headsets")
def list_headsets(request: Request):
    require_user(request)[cite: 1]
    return {"headsets": all_headsets()}[cite: 1]

# Mount entry point for Cloudflare Workers
entrypoint = asgi.entrypoint(app)
