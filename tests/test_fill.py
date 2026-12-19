"""Filling in a finished session (4 Dec 2026): reopening it (same session, attempts continue) or running a new
follow-up session with only the missing tests, and the log / sittings in session.json.

Uses the simulated headset and fixtures of test_relay.py. Temporary database and folders only, never data/.
Run:  python3 -m pytest tests -q
"""
import json

from relay.protocol import file_label
from relay.sample_trial import make_csv
from test_relay import SimHeadset, client, headset, pair, participant, sign_in, wait_until  # noqa: F401  (client is a fixture)


def cmd(c, sim, name, **extra):
    return c.post(f"/api/headsets/{sim.device_id}/command", json={"command": name, **extra}).json()


def record(c, test_id):
    return c.get(f"/api/tests/{test_id}/session").json()


def left_session_with_skips(c, sim, pid, skip=(1,)):
    """A finished left-eye session in which the given tests were skipped; ended, so the headset is back at login."""
    test_id = c.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "left"}).json()["testId"]
    for n in skip:
        wait_until(lambda: headset(c, sim.device_id)["trial"] == n and headset(c, sim.device_id)["status"] == "running",
                   timeout=10, what=f"test {n} running")
        assert "error" not in cmd(c, sim, "test.skipTrial")
    wait_until(lambda: headset(c, sim.device_id)["status"] == "review", timeout=15, what="review")
    if sim.do_upload:
        wait_until(lambda: len(sim.uploads) >= 12 - len(skip), what="uploads")
    assert "error" not in cmd(c, sim, "session.end")
    wait_until(lambda: headset(c, sim.device_id)["status"] == "login", what="login")
    return test_id


def test_reopen_fills_skipped_tests_in_the_same_session(client):
    import storage
    sign_in(client)
    pid = participant(client)
    with SimHeadset(client, trial_seconds=0.15) as sim:
        pair(client, sim)
        test_id = left_session_with_skips(client, sim, pid, skip=(2, 9))
        before = record(client, test_id)
        assert before["completeness"]["toFill"] == [2, 9] and not before["completeness"]["complete"]
        profile = next(t for t in client.get(f"/api/participants/{pid}").json()["tests"] if t["test_id"] == test_id)
        assert profile["completeness"]["toFill"] == [2, 9] and profile["openOn"] is None

        fill = lambda **body: client.post(f"/api/tests/{test_id}/fill", json={"headset": sim.device_id, **body}).json()
        assert "reason" in fill(trials=[2], mode="reopen")["error"]
        assert "Choose tests" in fill(trials=[13], reason="tired")["error"]
        reply = fill(trials=[9, 2], reason="Participant tired", mode="reopen")
        assert "error" not in reply and reply["testId"] == test_id and reply["segment"] == 2

        again = client.post(f"/api/tests/{test_id}/fill", json={"headset": sim.device_id, "trials": [2], "reason": "x"}).json()
        assert "still open" in again["error"] or "Being filled in" in again["error"]

        wait_until(lambda: (h := headset(client, sim.device_id))["status"] == "review" and h["attempts"].get("9", [])[-1:] == ["ok"],
                   timeout=10, what="fill-in done")
        h = headset(client, sim.device_id)
        assert h["testId"] == test_id and h["results"] == ["ok"] * 12
        wait_until(lambda: len(sim.uploads) == 12, what="12 uploads")
        assert "error" not in cmd(client, sim, "session.end")
        wait_until(lambda: headset(client, sim.device_id)["status"] == "login", what="login")

        rec = wait_until(lambda: (r := record(client, test_id)) and r["segments"][-1]["closedAt"] and r, what="closed")
        assert rec["outcome"] == "completed"                       # the main run's outcome is kept
        assert rec["completeness"]["complete"] and rec["completeness"]["toFill"] == []
        t2 = rec["tests"][1]
        assert [(a["attempt"], a["segment"], a["outcome"]) for a in t2["attempts"]] == [(1, 1, "skipped"), (2, 2, "ok")]
        assert t2["final"]["file"] == "left_sm_2.csv" and t2["final"]["segment"] == 2 and t2["final"]["recordedOn"]
        seg = rec["segments"]
        assert [(s["segment"], s["kind"], s["closedHow"]) for s in seg] == [(1, "main", "ended"), (2, "fill", "ended")]
        assert seg[1]["reason"] == "Participant tired" and seg[1]["openedBy"] == "doctor1" and seg[1]["requested"] == [2, 9]
        events = [e["event"] for e in rec["log"]]
        for wanted in ("session started", "main run completed", "session ended", "reopened to fill in",
                       "file received", "fill-in ended"):
            assert wanted in events, wanted
        assert events.index("reopened to fill in") < events.index("fill-in ended")

        folder = storage.DATA_DIR / "doctors" / "doctor1" / pid
        session_dir = next(folder.iterdir())
        assert (session_dir / "left_sm_2.csv").exists() and (session_dir / "left_sa_3.csv").exists()
        assert not list(session_dir.glob("*_a2.csv"))
        manifest = json.loads((session_dir / "session.json").read_text())
        assert manifest["completeness"]["complete"] and len(manifest["segments"]) == 2 and manifest["log"]


def test_follow_up_session_runs_only_the_missing_tests_and_links_back(client):
    import storage
    sign_in(client)
    pid = participant(client)
    with SimHeadset(client, trial_seconds=0.15) as sim:
        pair(client, sim)
        test_id = client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "left"}).json()["testId"]
        wait_until(lambda: headset(client, sim.device_id)["trial"] == 4, timeout=10, what="test 4")
        assert "error" not in cmd(client, sim, "test.cancel")
        wait_until(lambda: headset(client, sim.device_id)["status"] == "login", what="login")
        before = record(client, test_id)
        assert before["outcome"] == "cancelled" and before["completeness"]["missing"] >= 8

        missing = before["completeness"]["toFill"]
        reply = client.post(f"/api/tests/{test_id}/fill", json={"headset": sim.device_id, "trials": missing,
                                                                "reason": "Ran out of time", "mode": "followup"}).json()
        assert "error" not in reply and reply["follows"] == test_id and reply["testId"] != test_id
        new_id = reply["testId"]
        wait_until(lambda: headset(client, sim.device_id)["status"] == "review", timeout=15, what="follow-up done")
        wait_until(lambda: len([u for u in sim.uploads if u[1] == new_id]) == len(missing), what="follow-up uploads")

        child = record(client, new_id)
        assert child["follows"] == test_id and [t["test"] for t in child["tests"]] == [i for i in range(1, 13) if i in missing]
        assert all(t["final"]["file"] == f"{file_label(t)}.csv" for t in child["tests"])     # original test numbers
        assert child["log"][0]["event"] == "follow-up session started" and child["log"][0]["reason"] == "Ran out of time"

        parent = record(client, test_id)
        assert parent["outcome"] == "cancelled" and parent["completeness"]["complete"]
        assert parent["completeness"]["inFollowUp"] == len(missing)
        assert parent["followUps"][0]["testId"] == new_id
        assert {t["state"] for t in parent["tests"]} == {"recorded", "followUp"}
        assert "follow-up session started" in [e["event"] for e in parent["log"]]

        with storage.get_connection() as conn:
            folders = {r[0].split("/")[3] for r in conn.execute("SELECT path FROM trials")}
        assert len(folders) == 2                                    # the follow-up has its own session folder


def to_fill(c, pid):
    return next(p for p in c.get("/api/participants").json()["participants"] if p["id"] == pid)["to_fill"]


def test_participants_list_counts_the_tests_to_fill(client):
    """to_fill in GET /api/participants agrees with the sessions' completeness, also after a follow-up (19 Dec 2026)."""
    sign_in(client)
    pid = participant(client)
    assert to_fill(client, pid) == 0                                   # no tests yet
    with SimHeadset(client, trial_seconds=0.15) as sim:
        pair(client, sim)
        test_id = left_session_with_skips(client, sim, pid, skip=(2, 9))
        assert to_fill(client, pid) == len(record(client, test_id)["completeness"]["toFill"]) == 2
        reply = client.post(f"/api/tests/{test_id}/fill", json={"headset": sim.device_id, "trials": [9], "reason": "tired",
                                                                 "mode": "followup"}).json()
        assert "error" not in reply
        wait_until(lambda: headset(client, sim.device_id)["status"] == "review", timeout=10, what="follow-up done")
        cmd(client, sim, "session.end")
        wait_until(lambda: headset(client, sim.device_id)["status"] == "login", what="login")
        assert to_fill(client, pid) == len(record(client, test_id)["completeness"]["toFill"]) == 1


def test_old_headset_app_cannot_reopen(client):
    sign_in(client)
    pid = participant(client)
    with SimHeadset(client, trial_seconds=0.15, upload=False) as sim:
        pair(client, sim)
        test_id = left_session_with_skips(client, sim, pid, skip=(3,))
        sim.headset.supports_resume = False
        reply = client.post(f"/api/tests/{test_id}/fill", json={"headset": sim.device_id, "trials": [3], "reason": "x"}).json()
        assert "Update the app" in reply["error"]
        wait_until(lambda: headset(client, sim.device_id)["status"] == "login", what="sent back to login")
        rec = record(client, test_id)
        assert rec["segments"][-1]["closedHow"] == "interrupted" and rec["outcome"] == "completed"
        assert rec["tests"][2]["attempts"][-1]["outcome"] == "skipped"          # nothing was recorded


def test_a_reused_attempt_number_cannot_overwrite_an_earlier_file(client):
    import storage
    sign_in(client)
    pid = participant(client)
    with SimHeadset(client, trial_seconds=0.15) as sim:
        pair(client, sim)
        test_id = left_session_with_skips(client, sim, pid, skip=(5,))
        sim.headset.trial_seconds = 5                               # keep the fill-in busy while we upload
        reply = client.post(f"/api/tests/{test_id}/fill", json={"headset": sim.device_id, "trials": [5], "reason": "x"}).json()
        assert "error" not in reply
        res = client.post(f"/api/tests/{test_id}/trials/1?attempt=1", content=make_csv(rows=10, trial=1).encode(),
                          headers={"Authorization": f"Bearer {sim.token}"})
        assert res.status_code == 409
        assert "error" not in cmd(client, sim, "test.cancel")       # stop the repeat
        wait_until(lambda: headset(client, sim.device_id)["status"] == "review", what="review")

        storage.close_open_segments()                               # what the server does when it restarts
        assert record(client, test_id)["segments"][-1]["closedHow"] == "interrupted"
