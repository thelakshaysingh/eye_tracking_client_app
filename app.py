import mimetypes
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

import datafiles
import storage
from relay.control import create_router as create_control_router
from relay.hub import HeadsetHub
from relay.uploads import create_router, session_record, to_fill_by_participant

HERE = Path(__file__).resolve().parent
app = FastAPI()
storage.seed_if_empty()
storage.close_open_segments()   # nothing runs before the server does: sittings left open were interrupted

def require_user(request: Request):
    user = storage.login_user(request.cookies.get("session"))   # sign-ins are in the database (logins table)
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

    token = storage.start_login(username)
    response.set_cookie("session", token, httponly=True, samesite="lax", max_age=12 * 3600)
    return {"user": username}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    storage.end_login(request.cookies.get("session"))
    response.delete_cookie("session")
    return {"ok": True}


@app.get("/api/me")
def me(request: Request):
    return {"user": require_user(request)}


@app.get("/api/participants")
def list_participants(request: Request):
    require_user(request)
    tests = storage.all_tests()
    today = storage.local_now().date().isoformat()
    to_fill = to_fill_by_participant(tests)       # 19 Dec 2026: tests skipped or never run, for "To fill in"
    people = []
    for p in storage.all_participants():
        mine = [t for t in tests if t["participant_id"] == p["id"]]
        people.append({**p, "tests": len(mine), "last_test": max((t["started_at"] for t in mine), default=""),
                       "to_fill": to_fill.get(p["id"], 0)})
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
        "tests": [with_completeness(t) for t in storage.tests_of(pid)],
        "options": {"genders": storage.GENDERS, "acuity": storage.ACUITY},
    }


def with_completeness(test):
    """A test row for the profile, plus how complete it is, whether a sitting is open now and its links (4 Dec 2026)."""
    record = session_record(test["test_id"]) if test.get("plan") else None
    if record:
        test["completeness"] = record["completeness"]
        test["states"] = [t["state"] for t in record["tests"]]          # plan order: recorded/followUp/skipped/missing
        test["fills"] = sum(s["kind"] == "fill" for s in record["segments"])
        test["followUps"] = [f["testId"] for f in record["followUps"]]
        test["lastFilled"] = max((s["openedAt"] for s in record["segments"] if s["kind"] == "fill"), default=None)
        opened = storage.open_segment_of(test["test_id"])
        test["openOn"] = opened["headset"] if opened else None
    return test


@app.get("/api/options")
def options(request: Request):
    require_user(request)
    return {"genders": storage.GENDERS, "acuity": storage.ACUITY, "next_id": storage.next_id()}


@app.put("/api/participants/{pid}")
def update_participant(pid: str, body: dict, request: Request):
    require_user(request)
    participant, errors = storage.update(pid, body)
    return {"participant": participant, "errors": errors}


def find_participant(pid: str):
    participant = storage.get_participant(pid)
    if not participant:
        raise HTTPException(404, "That participant doesn't exist")
    return participant


# ---------------- Reports (PDF / PNG / JPG per participant; ported from VFC web v1) ----------------
@app.put("/api/participants/{pid}/reports/{name}")
async def upload_report(pid: str, name: str, request: Request):
    """One file per request: the request's body is the file itself."""
    require_user(request)
    find_participant(pid)
    if int(request.headers.get("content-length", 0) or 0) > storage.MAX_REPORT_BYTES:
        return {"error": f"{name} is over 15 MB", "reports": storage.reports_of(pid)}
    error = storage.save_report(pid, name, await request.body())
    return {"error": error, "reports": storage.reports_of(pid)}


@app.get("/api/participants/{pid}/reports/{name}")
def download_report(pid: str, name: str, request: Request):
    require_user(request)
    find_participant(pid)
    path = storage.report_path(pid, name)
    if not path:
        raise HTTPException(404, "That report doesn't exist")
    kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return Response(datafiles.read_bytes(path), media_type=kind,      # bytes, not a file: works on Cloudflare too
                    headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(path.name)}"})


@app.delete("/api/participants/{pid}/reports/{name}")
def delete_report(pid: str, name: str, request: Request):
    require_user(request)
    find_participant(pid)
    storage.delete_report(pid, name)
    return {"reports": storage.reports_of(pid)}


# ---------------- Headsets: real ones, over WebSocket (relay/hub.py, relay/control.py) ----------------
hub = HeadsetHub()
app.include_router(create_control_router(hub, require_user))


# ---------------- Trial uploads from the headset (relay/uploads.py) ----------------
app.include_router(create_router(require_user))


# Static assets (on Cloudflare the asset CDN serves them and this folder isn't bundled)
if (HERE / "static").is_dir():
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")