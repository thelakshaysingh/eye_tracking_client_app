import mimetypes
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

import accounts
import admin
import datafiles
import storage
from accounts import own_participant, require_doctor
from relay import vfc
from relay.control import create_router as create_control_router
from relay.hub import HeadsetHub
from relay.uploads import create_router, progress_by_session, session_record, to_fill_by_participant
from relay.watch import CountRequests, Watch, create_router as create_watch_router

HERE = Path(__file__).resolve().parent
app = FastAPI()
accounts.prepare()
storage.close_open_segments()   # nothing runs before the server does: sittings left open were interrupted


# Browsers ask each time whether a website file changed (unchanged ones aren't sent again). Without this, Safari kept an
# old core.js next to new files after an update, and the phone's tabs stayed hidden (19 Dec 2026).
FRESH = {"Cache-Control": "no-cache"}


class FreshFiles(StaticFiles):
    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers.update(FRESH)
        return response


# ---------------- Web Routes ----------------
@app.get("/")
def home():
    return FileResponse(HERE / "static" / "index.html", headers=FRESH)


@app.get("/admin")
def admin_page():
    return FileResponse(HERE / "static" / "admin" / "index.html", headers=FRESH)     # only the empty page; its data needs the admin role


# ---------------- Accounts and sign-in (accounts.py) ----------------
app.include_router(accounts.create_router())


# ---------------- Participants: a doctor sees only their own ----------------
@app.get("/api/participants")
def list_participants(request: Request):
    user = require_doctor(request)
    mine_only = storage.participants_of(user["username"])
    ids = {p["id"] for p in mine_only}
    tests = [t for t in storage.all_tests() if t["participant_id"] in ids]
    today = storage.local_now().date().isoformat()
    to_fill = to_fill_by_participant(tests)       # 19 Dec 2026: tests skipped or never run, for "To fill in"
    people = []
    for p in mine_only:
        mine = [t for t in tests if t["participant_id"] == p["id"]]
        people.append({**p, "tests": len(mine), "last_test": max((t["started_at"] for t in mine), default=""),
                       "to_fill": to_fill.get(p["id"], 0), "running": any(t["outcome"] == "running" for t in mine)})
    return {
        "participants": people,
        "next_id": storage.next_id(),
        "tests_today": sum(t["started_at"][:10] == today for t in tests),
    }


# ---------------- Sessions: every session of this doctor's participants, newest first (21 Dec 2026) ----------------
@app.get("/api/sessions")
def list_sessions(request: Request):
    user = require_doctor(request)
    people = {p["id"]: p for p in storage.participants_of(user["username"])}
    tests = [t for t in storage.all_tests() if t["participant_id"] in people]
    progress = progress_by_session(tests)
    sessions = []
    for t in sorted(tests, key=lambda t: t["started_at"], reverse=True):
        s = progress.get(t["test_id"])
        sessions.append({"test_id": t["test_id"], "participant_id": t["participant_id"], "name": people[t["participant_id"]]["name"],
                         "started_at": t["started_at"], "ended_at": t.get("ended_at"), "eye": t["eye"], "headset": t["headset"],
                         "outcome": t["outcome"], "follows": t.get("follows"), "has_plan": bool(t.get("plan")),
                         "planned": s["planned"] if s else None, "to_fill": s["toFill"] if s else None,
                         "open": s["open"] if s else t["outcome"] == "running"})
    return {"sessions": sessions}


@app.post("/api/participants")
def create_participant(body: dict, request: Request):
    user = require_doctor(request)
    if not storage.USERNAME.fullmatch(user["username"]):      # an old account whose name can't be a folder name
        raise HTTPException(400, "This account can't have participants. Ask the admin for a new doctor account")
    participant, errors = storage.create(body, user["username"])
    return {"participant": participant, "errors": errors}


@app.get("/api/participants/{pid}")
def get_participant(pid: str, request: Request):
    participant = own_participant(require_doctor(request), pid)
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
    require_doctor(request)
    return {"genders": storage.GENDERS, "acuity": storage.ACUITY, "next_id": storage.next_id()}


@app.put("/api/participants/{pid}")
def update_participant(pid: str, body: dict, request: Request):
    own_participant(require_doctor(request), pid)
    participant, errors = storage.update(pid, body)
    return {"participant": participant, "errors": errors}


# ---------------- Reports (PDF / PNG / JPG per participant; ported from VFC web v1) ----------------
@app.put("/api/participants/{pid}/reports/{name}")
async def upload_report(pid: str, name: str, request: Request):
    """One file per request: the request's body is the file itself."""
    own_participant(require_doctor(request), pid)
    if int(request.headers.get("content-length", 0) or 0) > storage.MAX_REPORT_BYTES:
        return {"error": f"{name} is over 15 MB", "reports": storage.reports_of(pid)}
    error = storage.save_report(pid, name, await request.body())
    return {"error": error, "reports": storage.reports_of(pid)}


@app.get("/api/participants/{pid}/reports/{name}")
def download_report(pid: str, name: str, request: Request):
    own_participant(require_doctor(request), pid)
    path = storage.report_path(pid, name)
    if not path:
        raise HTTPException(404, "That report doesn't exist")
    kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return Response(datafiles.read_bytes(path), media_type=kind,      # bytes, not a file: works on Cloudflare too
                    headers={"Cache-Control": "no-store", "Content-Disposition": f"inline; filename*=UTF-8''{quote(path.name)}"})


@app.delete("/api/participants/{pid}/reports/{name}")
def delete_report(pid: str, name: str, request: Request):
    own_participant(require_doctor(request), pid)
    storage.delete_report(pid, name)
    return {"reports": storage.reports_of(pid)}


# ---------------- Headsets: real ones, over WebSocket (relay/hub.py, relay/control.py) ----------------
hub = HeadsetHub()
app.include_router(create_control_router(hub))
app.include_router(admin.create_router(hub))


# ---------------- Trial uploads from the headset (relay/uploads.py) ----------------
app.include_router(create_router())

# ---------------- The visual field chart (relay/vfc.py) ----------------
app.include_router(vfc.create_router())

# ---------------- The `monitor` command on the server (relay/watch.py, tools/monitor.py) ----------------
watch = Watch()
hub.say = watch.say
app.include_router(create_watch_router(watch, hub))
app.add_middleware(CountRequests, watch=watch)


# Static assets (on Cloudflare the asset CDN serves them and this folder isn't bundled)
if (HERE / "static").is_dir():
    app.mount("/static", FreshFiles(directory=HERE / "static"), name="static")