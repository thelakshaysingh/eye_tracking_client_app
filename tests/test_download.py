"""Downloading a whole session as a ZIP (relay/bundle.py)."""
import csv
import io
import json
import zipfile

import storage
from conftest import doctor_sign_in
from relay import bundle, uploads
from relay.sample_trial import make_csv
from test_accounts import PDF, audit, token_of, use
from test_relay import SHARED_TOKEN, SimHeadset, client, headset, pair, participant, wait_until  # noqa: F401

AUTH = {"Authorization": f"Bearer {SHARED_TOKEN}"}


def get_zip(c, test_id):
    reply = c.get(f"/api/tests/{test_id}/download")
    assert reply.status_code == 200 and reply.headers["content-type"] == "application/zip", reply.text
    z = zipfile.ZipFile(io.BytesIO(reply.content))
    assert z.testzip() is None
    return reply.headers["content-disposition"], {n: z.read(n) for n in z.namelist()}


def rows(data):
    return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))


def test_everything_about_a_session_with_repeats_and_a_follow_up(client):
    doctor_sign_in(client)
    pid = client.post("/api/participants", json={"name": "Zebedee Quillfeather", "gender": "Other", "age": 30}).json()["participant"]["id"]
    client.put(f"/api/participants/{pid}/reports/scan.pdf", content=PDF)
    with SimHeadset(client, trial_seconds=0.15) as sim:
        pair(client, sim)
        cmd = lambda name, **x: client.post(f"/api/headsets/{sim.device_id}/command", json={"command": name, **x}).json()
        test_id = client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "left"}).json()["testId"]
        assert client.get(f"/api/tests/{test_id}/download").status_code == 409       # still open
        assert "error" not in cmd("test.skipTrial")                        # test 1 stays skipped
        wait_until(lambda: headset(client, sim.device_id)["status"] == "review", timeout=15, what="review")
        assert "error" not in cmd("test.retake", trials=[5])
        wait_until(lambda: headset(client, sim.device_id)["attempts"].get("5") == ["ok", "ok"] and headset(client, sim.device_id)["status"] == "review", what="repeat")
        wait_until(lambda: len(sim.uploads) == 12, what="uploads")
        assert "error" not in cmd("session.end")
        wait_until(lambda: headset(client, sim.device_id)["status"] == "login", what="login")
        child = client.post(f"/api/tests/{test_id}/fill", json={"headset": sim.device_id, "trials": [1], "mode": "followup", "reason": "=tired"}).json()["testId"]
        wait_until(lambda: headset(client, sim.device_id)["status"] == "review", timeout=10, what="follow-up review")
        wait_until(lambda: len(sim.uploads) == 13, what="follow-up upload")
        assert "follow-up" in client.get(f"/api/tests/{test_id}/download").json()["detail"]      # its follow-up is open
        assert "error" not in cmd("session.end")
        wait_until(lambda: headset(client, sim.device_id)["status"] == "login", what="login")
        wait_until(lambda: storage.open_segment_of(child) is None, what="closed")
    storage.start_test("grandchild-1", pid, "Quest", "dev-1", "left", follows=child)
    storage.close_segment("grandchild-1", 1, "ended")

    header, files = get_zip(client, test_id)
    d, t = test_id.split("-")[1:3]
    assert f'filename="doctor1_{pid}_{d[:4]}-{d[4:6]}-{d[6:]}_{t[:2]}-{t[2:4]}-{t[4:]}.zip"' in header
    recordings = {n for n in files if n.startswith("recordings/")}
    assert len(recordings) == 12 and "recordings/left_sm_5.csv" in recordings and "recordings/replaced/attempt_1/left_sm_5.csv" in recordings and "recordings/left_sm_1.csv" not in recordings
    with storage.get_connection() as conn:
        for r in conn.execute("SELECT path FROM trials WHERE test_id = ?", (test_id,)).fetchall():
            assert files[f"recordings/{uploads.name_in_session(r['path'])}"] == (storage.DATA_DIR / r["path"]).read_bytes()
    assert json.loads(files["session.json"])["testId"] == test_id
    table = rows(files["tests.csv"])
    assert len(table) == 13 and [(r["attempt"], r["counts"]) for r in table if r["test"] == "left_sm_5"] == [("1", "no"), ("2", "yes")]
    log = rows(files["log.csv"])
    assert log[0]["event"] == "session started" and log[0]["by"] == "doctor1" and any(r["event"] == "chosen tests repeated" for r in log)
    follow = [n for n in files if n.startswith("follow-ups/")]
    assert any(n.endswith("/recordings/left_sm_1.csv") for n in follow) and any(n.endswith("/session.json") for n in follow)
    assert "follow-ups/grandchild-1/session.json" in files                 # the follow-up of the follow-up
    assert files["reports/scan.pdf"] == PDF and "NOT-INCLUDED.txt" not in files
    assert not any(b"Zebedee" in data or b"Quillfeather" in data for data in files.values())
    assert any(f"Downloaded the session of {pid}" in d for d in audit())

    use(client, token_of(client, "doctor2"))
    assert client.get(f"/api/tests/{test_id}/download").status_code == 404


def test_old_session_missing_file_and_large_reports(client, monkeypatch):
    doctor_sign_in(client)
    pid = participant(client)
    storage.start_test("old-style", pid, "Quest", "dev-1", "left")         # no plan, as before 2 Dec 2026
    for n in (1, 2):
        assert client.post(f"/api/tests/old-style/trials/{n}", content=make_csv(rows=20, trial=n).encode(), headers=AUTH).status_code == 200
    with storage.get_connection() as conn:
        path = conn.execute("SELECT path FROM trials WHERE trial = 2").fetchone()[0]
    (storage.DATA_DIR / path).unlink()
    client.put(f"/api/participants/{pid}/reports/a.pdf", content=PDF)
    client.put(f"/api/participants/{pid}/reports/b.pdf", content=PDF)
    monkeypatch.setattr(bundle, "reports_limit", lambda: len(PDF) + 10)
    storage.finish_test("old-style", "completed", "ok ok")
    storage.close_segment("old-style", 1, "ended")
    _, files = get_zip(client, "old-style")
    assert sum(n.startswith("recordings/") for n in files) == 1 and len(rows(files["tests.csv"])) == 2
    assert sum(n.startswith("reports/") for n in files) == 1
    note = files["NOT-INCLUDED.txt"].decode()
    assert "not on the server" in note and "too large" in note


def test_cells_cannot_run_as_formulas():
    assert bundle.table(["a"], [{"a": "=1+1"}, {"a": "@x"}, {"a": -3}]).splitlines()[1:] == ["'=1+1", "'@x", "-3"]
