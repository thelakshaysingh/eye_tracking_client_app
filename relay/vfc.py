"""The visual field chart (VFC) of a session: Show VFC on the session page (27 Dec 2026).

    GET  /api/tests/{testId}/vfc     each eye's chart, or why there is none yet      (signed in)
    POST /api/tests/{testId}/vfc     generate what is missing; {"again": true} also redoes failed and outdated charts

Each eye stands alone: it can be generated once all of its tests (12) are recorded in this session, whatever the other
eye has. Charts are kept in the `vfc` table, one row per session and eye, with the attempts they were made from, so a
repeat makes that eye's chart "outdated". Generating runs in the background, one session at a time; what is running or
failed is only in memory, so after a restart Show VFC simply generates again.

THE MODEL IS NOT CONNECTED YET: predict() returns sample values and MODEL is "sample". To connect it, change those two
(and set SAMPLE_SECONDS aside). Charts saved as "sample" are then ignored and generated again.
"""
from __future__ import annotations

import json
import threading
import time
from contextlib import closing

from fastapi import APIRouter, HTTPException, Request

import accounts
import storage

from . import protocol as p
from . import uploads

MODEL = "sample"          # the real model's name and version, once it is connected
SAMPLE_SECONDS = 3.0      # the sample has nothing to compute: this only lets the "please wait" step be seen

# A chart is 76 numbers in dB, row by row from the top, as the doctor sees it (30-2 layout).
ROWS = (4, 6, 8, 10, 10, 10, 10, 8, 6, 4)
POINTS = sum(ROWS)
_LEFT = [28, 31, 30, 30,  32, 31, 32, 31, 30, 30,  31, 32, 32, 33, 32, 31, 30, 32,
         32, 31, 30, 33, 34, 33, 32, 30, 30, 21,  31, 34, -2, 32, 35, 34, 33, 32, 31, 31,
         32, 33, 28, 31, 34, 34, 33, 32, 31, 30,  32, 30, 32, 31, 33, 32, 30, 31, 30, 26,
         32, 31, 32, 32, 31, 30, 30, 30,  31, 30, 28, 28, 27, 30,  22, 19, 28, 30]
_RIGHT = [13, 17, 23, 15,  15, 19, 21, 24, 24, 18,  21, 20, 22, 23, 24, 25, 25, 23,
          19, 12, 23, 23, 24, 24, 24, 24, 24, 21,  9, 24, 23, 23, 24, 24, 25, -2, 25, 27,
          22, 23, 23, 26, 24, 24, 25, 14, 24, 26,  14, 23, 24, 26, 25, 24, 23, 24, 26, 25,
          19, 24, 24, 23, 22, 22, 26, 25,  20, 25, 23, 19, 20, 26,  10, 17, 21, 22]
SAMPLE = {"left": _LEFT, "right": _RIGHT}


def predict(eye: str, recordings: list[dict]) -> list[float]:
    """One eye's chart. `recordings`: its 12 tests in order, each {label, trajectoryId, path of the CSV}. Read the files
    with datafiles.read_bytes(path). Returns POINTS numbers in dB; raise an exception if it can't be done."""
    time.sleep(SAMPLE_SECONDS)
    return SAMPLE[eye]


# ---------------- what each eye has ----------------
_lock = threading.Lock()                      # guards the two below
_running: set[tuple[str, str]] = set()        # (testId, eye) waiting or being generated now
_failed: dict[tuple[str, str], str] = {}      # (testId, eye) -> the attempts it failed on
_one_at_a_time = threading.Lock()             # the VM has 1 GB of memory: never two predictions at once


def ensure_table() -> None:
    with closing(storage.get_connection()) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS vfc (
                test_id TEXT NOT NULL,
                eye TEXT NOT NULL,
                model TEXT NOT NULL,
                made_from TEXT NOT NULL,
                chart TEXT NOT NULL,
                made_at TEXT NOT NULL,
                PRIMARY KEY (test_id, eye)
            )
        """)
        conn.commit()


def eyes_of(test_id: str, home) -> list[dict] | None:
    """Per eye of the session: {eye, of, recorded, missing: [labels], madeFrom, recordings}. None: no session record.
    `home`: the doctor's folder; a recording outside it is not read."""
    info, plan = storage.test_info(test_id), storage.plan_of(test_id)
    if not info or not plan:
        return None
    with closing(storage.get_connection()) as conn:
        paths = {(r["trial"], r["attempt"]): r["path"] for r in conn.execute(
            "SELECT trial, attempt, path FROM trials WHERE test_id = ?", (test_id,)).fetchall()}
    tests = uploads.tests_with_attempts(test_id, plan)
    trial_set = info.get("trial_set") if info.get("trial_set") in p.TRIAL_SETS else None
    eyes = []
    for eye in ("left", "right"):
        mine = {t["test"]: t for t in tests if t["eye"] == eye}
        if not mine:
            continue
        missing, recordings, made_from = [], [], []
        # every test of the set, not only this session's plan: a follow-up of 3 tests is not a complete eye
        for item in p.plan_for(eye, trial_set):
            final = (mine.get(item["test"]) or {}).get("final")
            path = paths.get((mine[item["test"]]["trial"], final["attempt"])) if final and final["outcome"] == "ok" else None
            if path is None or not storage.inside(storage.DATA_DIR / path, home):
                missing.append(p.file_label(item))
                continue
            recordings.append({"label": p.file_label(item), "trajectoryId": item["trajectoryId"], "path": storage.DATA_DIR / path})
            made_from.append([item["test"], final["attempt"]])
        eyes.append({"eye": eye, "of": len(missing) + len(recordings), "recorded": len(recordings), "missing": missing,
                     "madeFrom": json.dumps(made_from), "recordings": recordings})
    return eyes


def saved(test_id: str) -> dict[str, dict]:
    with closing(storage.get_connection()) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM vfc WHERE test_id = ?", (test_id,)).fetchall()]
    return {r["eye"]: r for r in rows if r["model"] != "sample" or MODEL == "sample"}


def states(test_id: str, eyes: list[dict]) -> list[tuple[dict, str, dict | None]]:
    """[(eye, its state, its saved chart)]. What is running is read before the charts, so one that finishes in between
    shows as generating once more, never as missing."""
    with _lock:
        running, failed = set(_running), dict(_failed)
    charts = saved(test_id)
    return [(e, state_of(e, (test_id, e["eye"]) in running, failed.get((test_id, e["eye"])), charts.get(e["eye"])), charts.get(e["eye"]))
            for e in eyes]


def state_of(e: dict, running: bool, failed_on: str | None, chart: dict | None) -> str:
    if running:
        return "generating"
    if e["missing"]:
        return "missing"
    if failed_on == e["madeFrom"]:
        return "failed"
    if chart is None:
        return "none"
    return "ready" if chart["made_from"] == e["madeFrom"] else "outdated"


def answer(test_id: str, eyes: list[dict]) -> dict:
    """What the website gets. A chart is sent only when it can be shown: ready or outdated."""
    out = []
    for e, state, chart in states(test_id, eyes):
        shown = chart if state in ("ready", "outdated") else None
        out.append({"eye": e["eye"], "state": state, "of": e["of"], "recorded": e["recorded"], "missing": e["missing"],
                    "values": json.loads(shown["chart"]) if shown else None, "madeAt": shown["made_at"] if shown else None,
                    "sample": shown["model"] == "sample" if shown else False})
    return {"testId": test_id, "eyes": out}


# ---------------- generating ----------------
def generate(test_id: str, eyes: list[dict]) -> None:
    """In the background: one eye after the other. An eye that fails doesn't stop the other."""
    for e in eyes:
        key = (test_id, e["eye"])
        try:
            with _one_at_a_time:
                values = [round(float(v), 1) for v in predict(e["eye"], e["recordings"])]
            if len(values) != POINTS:
                raise ValueError(f"the model gave {len(values)} values, not {POINTS}")
            with closing(storage.get_connection()) as conn:
                conn.execute("INSERT OR REPLACE INTO vfc (test_id, eye, model, made_from, chart, made_at) VALUES (?, ?, ?, ?, ?, ?)",
                             (test_id, e["eye"], MODEL, e["madeFrom"], json.dumps(values, allow_nan=False), storage.now()))
                conn.commit()
        except Exception as err:                  # shown as "couldn't be generated", with Try again
            print(f"[vfc] {test_id} {e['eye']}: {err!r}", flush=True)
            with _lock:
                _failed[key] = e["madeFrom"]
        finally:
            with _lock:
                _running.discard(key)


def start(test_id: str, eyes: list[dict], again: bool) -> None:
    wanted = ("none", "failed", "outdated") if again else ("none",)
    todo = [e for e, state, _ in states(test_id, eyes) if state in wanted]
    with _lock:
        todo = [e for e in todo if (test_id, e["eye"]) not in _running]       # two clicks at once
        for e in todo:
            _running.add((test_id, e["eye"]))
            _failed.pop((test_id, e["eye"]), None)
    if not todo:
        return
    try:
        threading.Thread(target=generate, args=(test_id, todo), daemon=True, name=f"vfc-{test_id}").start()
    except RuntimeError:                          # Cloudflare can't start threads: do it before answering
        generate(test_id, todo)


def create_router() -> APIRouter:
    ensure_table()
    router = APIRouter()

    def checked(test_id: str, request: Request) -> list[dict]:
        user = accounts.require_doctor(request)
        accounts.own_test(user, test_id)
        eyes = eyes_of(test_id, storage.doctor_folder(user["username"]))
        if eyes is None:
            raise HTTPException(404, "Sessions from before 2 Dec 2026 have no plan, so they have no VFC")
        return eyes

    @router.get("/api/tests/{test_id}/vfc")
    def charts(test_id: str, request: Request):
        return answer(test_id, checked(test_id, request))

    @router.post("/api/tests/{test_id}/vfc")
    def make(test_id: str, request: Request, body: dict | None = None):
        eyes = checked(test_id, request)
        if storage.open_segment_of(test_id):
            raise HTTPException(409, "This session is still open on a headset. Show the VFC after it ends")
        start(test_id, eyes, again=(body or {}).get("again") is True)
        return answer(test_id, eyes)

    return router
