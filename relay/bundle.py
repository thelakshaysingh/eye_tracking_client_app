"""One session as a ZIP: GET /api/tests/{testId}/download (19 Dec 2026).

    doctor1_P003_2026-12-19_10-15-00.zip
      recordings/        every uploaded CSV, named as on the server: the newest attempt of each test, and the earlier
                         ones in recordings/replaced/attempt_<N>/
      session.json       the full record, made fresh now
      tests.csv          one row per attempt
      log.csv            the session's log, for Excel
      follow-ups/<date>/ the same four for every linked follow-up session
      reports/           the participant's reports
      NOT-INCLUDED.txt   only when something is missing or too large

The participant's name is never put in, but a report may carry it. Files are read one at a time, because on Cloudflare
everything has to fit in 128 MB of memory.
"""
from __future__ import annotations

import csv
import io
import json
import os
import zipfile
from contextlib import closing

import datafiles
import storage

from . import uploads
from .protocol import file_label

TEST_COLUMNS = ["test", "eye", "kind", "number", "trajectory", "attempt", "outcome", "counts", "file", "rows",
                "valid_percent", "recorded_on", "sitting"]


def reports_limit() -> int:
    return int(os.environ.get("VFC_ZIP_REPORTS_MB") or 60) * 1024 * 1024


def excel_safe(value):
    """Text starting with = + - @ would run as a formula when the CSV is opened in Excel."""
    return f"'{value}" if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def table(columns: list[str], rows: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(columns)
    for row in rows:
        writer.writerow([excel_safe("" if row.get(c) is None else row[c]) for c in columns])
    return "\ufeff" + out.getvalue()              # the mark that makes Excel read it as UTF-8


def trial_rows(test_id: str) -> list[dict]:
    with closing(storage.get_connection()) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM trials WHERE test_id = ? ORDER BY trial, attempt", (test_id,)).fetchall()]


def record_of(test_id: str, trials: list[dict]) -> dict:
    """session.json; for sessions from before 2 Dec 2026, which have no plan, what is known about them."""
    record = uploads.session_record(test_id)
    if record:
        return record
    info = storage.test_info(test_id)
    return {"testId": test_id, "participant": info["participant_id"], "eye": info["eye"], "started": info["started_at"],
            "ended": info["ended_at"], "outcome": info["outcome"], "note": "From before 2 Dec 2026: no plan was stored",
            "files": [{"trial": t["trial"], "attempt": t["attempt"], "file": uploads.name_in_session(t["path"]), "samples": t["samples"],
                       "validPercent": t["valid_percent"]} for t in trials],
            "log": storage.events_of(test_id)}


def tests_table(record: dict, trials: list[dict]) -> str:
    rows = []
    for t in record.get("tests", []):
        base = {"test": file_label(t), "eye": t["eye"], "kind": t["kind"], "number": t["test"], "trajectory": t.get("trajectoryId")}
        for a in t["attempts"]:
            rows.append({**base, "attempt": a["attempt"], "outcome": a["outcome"], "file": a["file"], "rows": a["samples"],
                         "counts": "yes" if t["final"] and t["final"]["attempt"] == a["attempt"] else "no",
                         "valid_percent": a["validPercent"], "recorded_on": a["recordedOn"], "sitting": a["segment"]})
        if not t["attempts"]:
            rows.append({**base, "outcome": "recorded in a follow-up" if t["state"] == "followUp" else "not run"})
    if "tests" not in record:
        rows = [{"test": t["trial"], "eye": {"right": "left", "left": "right"}.get(t["eye_occluded"], "both"), "attempt": t["attempt"],
                 "outcome": "ok", "file": uploads.name_in_session(t["path"]), "rows": t["samples"], "valid_percent": t["valid_percent"],
                 "recorded_on": t["received_at"][:10]} for t in trials]
    return table(TEST_COLUMNS, rows)


def log_table(log: list[dict]) -> str:
    known = ("at", "segment", "event", "by")
    say = lambda v: json.dumps(v) if isinstance(v, (dict, list)) else str(v)
    return table(["time", "sitting", "event", "by", "details"],
                 [{"time": e["at"].replace("T", " "), "sitting": e.get("segment"), "event": e["event"], "by": e.get("by"),
                   "details": "; ".join(f"{k}: {say(v)}" for k, v in e.items() if k not in known)} for e in log])


def stamp(test_id: str) -> str:
    """2026-12-19_10-15-00, as in the session's folder name."""
    return uploads.session_stamp(test_id) or uploads.safe_folder_name(test_id)


def build(test_id: str, doctor: str) -> tuple[str, bytes]:
    """(file name, ZIP) of one session. The caller has checked that it is this doctor's."""
    home, pid = storage.doctor_folder(doctor), storage.test_info(test_id)["participant_id"]
    left_out, buffer = [], io.BytesIO()

    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        def add_session(tid: str, prefix: str) -> None:
            trials = trial_rows(tid)
            record = record_of(tid, trials)
            for t in trials:
                path = storage.DATA_DIR / t["path"]
                name = f"{prefix}recordings/{uploads.name_in_session(t['path'])}"
                if path.is_file() and storage.inside(path, home):
                    z.writestr(name, datafiles.read_bytes(path))
                else:
                    left_out.append(f"{name}: the file is not on the server")
            z.writestr(f"{prefix}session.json", json.dumps(record, indent=1, ensure_ascii=False) + "\n")
            z.writestr(f"{prefix}tests.csv", tests_table(record, trials))
            z.writestr(f"{prefix}log.csv", log_table(record["log"]))

        add_session(test_id, "")
        used = set()
        for child in storage.linked_sessions(test_id):     # follow-ups of follow-ups too
            folder = stamp(child)
            if folder in used:                             # two in the same second: add the testId's own code
                folder += "_" + child.rsplit("-", 1)[-1]
            used.add(folder)
            add_session(child, f"follow-ups/{folder}/")

        room = reports_limit()
        for report in storage.reports_of(pid):
            if report["bytes"] > room:
                left_out.append(f"reports/{report['name']}: too large for this ZIP. Open it from the participant's profile")
                continue
            room -= report["bytes"]
            path = storage.report_path(pid, report["name"])
            if path is None:
                left_out.append(f"reports/{report['name']}: its file name can't be read")
                continue
            z.writestr(f"reports/{report['name']}", datafiles.read_bytes(path), zipfile.ZIP_STORED)      # already compressed
        if left_out:
            z.writestr("NOT-INCLUDED.txt", "\n".join(left_out) + "\n")
    return f"{doctor}_{pid}_{stamp(test_id)}.zip", buffer.getvalue()
