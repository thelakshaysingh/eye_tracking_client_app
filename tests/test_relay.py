"""Step 2 tests: pairing, the headset socket, commands, starting a test and per-headset uploads.

A simulated headset (simulator/headset.py, the same one `python -m simulator` runs) talks to the app over a
real WebSocket from a background thread. Temporary database and folders only, never data/.
Run:  python3 -m pytest tests -q
"""
import asyncio
import importlib
import json
import math
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from conftest import doctor_sign_in  # noqa: E402
from relay.sample_trial import make_csv  # noqa: E402
from simulator.headset import FakeHeadset  # noqa: E402

SHARED_TOKEN = "shared-test-token"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    import storage
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path)
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "vfc.db")
    monkeypatch.setenv("VFC_UPLOAD_TOKEN", SHARED_TOKEN)
    app_module = importlib.reload(sys.modules["app"]) if "app" in sys.modules else importlib.import_module("app")
    app_module.hub.settings.reply_timeout_s = 2
    app_module.hub.settings.ready_timeout_s = 3
    with TestClient(app_module.app) as c:
        c.hub = app_module.hub
        yield c


def sign_in(c):
    doctor_sign_in(c)


def wait_until(check, timeout=5.0, what="condition"):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


class SimHeadset:
    """FakeHeadset on its own thread and event loop, connected through the TestClient."""

    def __init__(self, client, device_id="quest-test-0001", token=None, trial_seconds=0.02, upload=True):
        self.client, self.device_id, self.token = client, device_id, token
        self.trial_seconds, self.do_upload = trial_seconds, upload
        self.code = None
        self.received = []
        self.uploads = []
        self.ws = None
        self.loop = None
        self.headset = None
        self._stopping = False
        self.thread = threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True)

    def __enter__(self):
        self.thread.start()
        wait_until(lambda: self.headset is not None, what="simulator start")
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        # The reader thread is blocked in receive_text(), and the TestClient never wakes it once the app has
        # returned, so closing from this thread would leave it stuck and hang the client's shutdown. Instead,
        # send a message of unknown type: the server answers with an error, the reader wakes, sees _stopping
        # and leaves its `with websocket_connect` block, which closes the socket from its own thread.
        self._stopping = True
        if self.ws is not None:
            try:
                self.ws.send_text(json.dumps({"v": 1, "type": "sim.stop", "id": "sim-stop", "sessionId": None,
                                              "ts": int(time.time() * 1000), "payload": {}}))
            except Exception:
                pass
        self.thread.join(timeout=5)
        assert not self.thread.is_alive(), "simulated headset thread did not stop"

    def call(self, coro_fn):
        """Run one of the headset's coroutines (e.g. open_cancel) on its own loop."""
        asyncio.run_coroutine_threadsafe(coro_fn(), self.loop).result(timeout=5)

    async def _send(self, type_, payload):
        from relay import protocol as p
        self.ws.send_text(p.encode(p.make(type_, payload)))

    async def _upload(self, test_id, trial, attempt, covered, rows):
        body = make_csv(rows=rows, trial=trial, eye_occluded=covered).encode()
        res = await asyncio.to_thread(self.client.post, f"/api/tests/{test_id}/trials/{trial}?attempt={attempt}",
                                      content=body, headers={"Authorization": f"Bearer {self.token}"})
        self.uploads.append((res.status_code, test_id, trial))
        return res.json().get("uploadId") if res.status_code == 200 else None

    async def _main(self):
        self.loop = asyncio.get_running_loop()
        with self.client.websocket_connect(f"/ws?role=device&deviceId={self.device_id}") as ws:
            self.ws = ws
            self.headset = FakeHeadset(self._send, trial_seconds=self.trial_seconds, loading_seconds=0.05,
                                       battery=0.8, log=lambda _: None, upload=self._upload if self.do_upload else None)
            hello = {"deviceId": self.device_id, "appVersion": "test", "model": "Quest Pro", "battery": 0.8, "appMode": "quest"}
            if self.token:
                hello["deviceToken"] = self.token
            await self._send("device.hello", hello)
            await self.headset.send_state()
            while True:
                try:
                    msg = json.loads(await asyncio.to_thread(ws.receive_text))
                except Exception:
                    return
                if self._stopping:
                    return
                self.received.append(msg)
                type_, payload = msg["type"], msg.get("payload", {})
                if type_ == "pair.code":
                    self.code = payload["code"]
                elif type_ == "session.paired":
                    if payload.get("deviceToken"):
                        self.token = payload["deviceToken"]
                    await self.headset.send_state()
                elif type_ == "device.unpaired":
                    self.token = None
                elif type_ != "error":
                    await self.headset.handle(msg)


def pair(c, sim, name="Clinic Quest"):
    code = wait_until(lambda: sim.code, what="pair code")
    data = c.post("/api/pair", json={"code": f"{code[:3]} {code[3:]}", "name": name}).json()
    assert data.get("paired") == sim.device_id, data
    wait_until(lambda: sim.token, what="device token")
    return data


def headset(c, device_id):
    return next(h for h in c.get("/api/headsets").json()["headsets"] if h["id"] == device_id)


def participant(c):
    return c.post("/api/participants", json={"name": "Test Person", "gender": "Other", "age": 30}).json()["participant"]["id"]


# ---------------------------------------------------------------- pairing
def test_website_routes_need_sign_in(client):
    assert client.get("/api/headsets").status_code == 401
    assert client.post("/api/pair", json={"code": "123456"}).status_code == 401
    assert client.post("/api/headsets/x/command", json={"command": "test.pause"}).status_code == 401
    assert client.post("/api/participants/P001/start", json={"headset": "x", "eye": "left"}).status_code == 401


def test_no_fake_headsets_any_more(client):
    sign_in(client)
    assert client.get("/api/headsets").json()["headsets"] == []


def test_pairing_with_a_code_then_reconnecting_with_the_token(client):
    sign_in(client)
    with SimHeadset(client) as sim:
        assert client.post("/api/pair", json={"code": "000000"}).json()["error"]   # wrong code
        pair(client, sim)
        h = wait_until(lambda: (x := headset(client, sim.device_id)) and x["online"] and x, what="online")
        assert (h["name"], h["status"], h["battery"]) == ("Clinic Quest", "login", 0.8)
        assert h["allowed"] == ["patient.assign"]
        token = sim.token
    wait_until(lambda: not headset(client, "quest-test-0001")["online"], what="offline")

    with SimHeadset(client, token=token) as sim:                       # reconnect: no new code, no new token
        wait_until(lambda: headset(client, sim.device_id)["online"], what="reconnect")
        paired = [m for m in sim.received if m["type"] == "session.paired"]
        assert paired and "deviceToken" not in paired[0]["payload"]
        assert not any(m["type"] == "pair.code" for m in sim.received)


def test_a_wrong_token_gets_a_new_code(client):
    sign_in(client)
    with SimHeadset(client, token="not-a-real-token") as sim:
        wait_until(lambda: sim.code, what="pair code")
        assert any(m["type"] == "error" and m["payload"]["code"] == "not_paired" for m in sim.received)


def test_unpair_tells_the_headset_and_gives_a_new_code(client):
    sign_in(client)
    with SimHeadset(client) as sim:
        pair(client, sim)
        first_code = sim.code
        assert client.delete(f"/api/headsets/{sim.device_id}").json()["headsets"] == []
        wait_until(lambda: sim.token is None, what="unpaired")
        wait_until(lambda: sim.code != first_code, what="new code")


def test_rename(client):
    sign_in(client)
    with SimHeadset(client) as sim:
        pair(client, sim)
        assert client.patch(f"/api/headsets/{sim.device_id}", json={"name": "Room 2"}).status_code == 200
        assert headset(client, sim.device_id)["name"] == "Room 2"


# ---------------------------------------------------------------- running a test
def test_full_left_eye_test_with_uploads(client):
    sign_in(client)
    pid = participant(client)
    with SimHeadset(client) as sim:
        pair(client, sim)
        data = client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "left"}).json()
        assert "error" not in data, data
        test_id = data["testId"]
        assert test_id.startswith(pid + "-")
        assigned = [m["payload"] for m in sim.received if m["type"] == "patient.assign"]
        assert assigned == [{"username": pid}]                 # the headset gets the ID, never the name

        wait_until(lambda: headset(client, sim.device_id)["status"] == "review", what="main run done")
        h = headset(client, sim.device_id)
        assert (h["participant"], h["eye"], h["total"], h["results"]) == (pid, "left", 12, ["ok"] * 12)
        assert [i["trajectoryId"] for i in h["plan"]][:7] == [*(f"meta_smooth_{n}" for n in range(1, 7)), "meta_saccadic_1"]
        assert h["allowed"] == ["test.retake", "session.end"]

        tests = client.get(f"/api/participants/{pid}").json()["tests"]
        assert (tests[0]["test_id"], tests[0]["outcome"], tests[0]["results"]) == (test_id, "completed", " ".join(["ok"] * 12))
        assert tests[0]["device_id"] == sim.device_id

        wait_until(lambda: len(sim.uploads) == 12, what="12 uploads")
        assert all(status == 200 for status, _, _ in sim.uploads)
        trials = client.get(f"/api/tests/{test_id}/trials").json()["trials"]
        assert [t["trial"] for t in trials] == list(range(1, 13))
        assert {t["device_id"] for t in trials} == {sim.device_id}
        assert {t["eye_occluded"] for t in trials} == {"right"}

        # Folder convention: data/doctors/<username>/<ID>/<YYYY-MM-DD_HH-MM-SS>/<eye tested>_t<NN>.csv (test 1-12)
        import storage
        d, t = test_id.split("-")[1:3]
        session = f"{d[:4]}-{d[4:6]}-{d[6:]}_{t[:2]}-{t[2:4]}-{t[4:]}"
        with storage.get_connection() as conn:
            paths = [r[0] for r in conn.execute("SELECT path FROM trials WHERE test_id = ? ORDER BY trial", (test_id,))]
        assert paths == [f"doctors/doctor1/{pid}/{session}/left_{k}_{n}.csv" for k in ("sm", "sa") for n in range(1, 7)], paths[:2]
        with storage.get_connection() as conn:
            kinds = [r[0] for r in conn.execute("SELECT kind FROM trials WHERE test_id = ? ORDER BY trial", (test_id,))]
        assert kinds == ["smooth"] * 6 + ["saccadic"] * 6
        assert (storage.DATA_DIR / "doctors" / "doctor1" / pid / session / ".testid").read_text().strip() == test_id
        assert all((storage.DATA_DIR / p).is_file() for p in paths)
        assert client.get(f"/api/tests/{test_id}/trials/1/file").content.startswith(b"t_ms,trial")

        assert "error" not in client.post(f"/api/headsets/{sim.device_id}/command", json={"command": "session.end"}).json()
        wait_until(lambda: headset(client, sim.device_id)["status"] == "login", what="back at login")


def test_pause_skip_resume_and_cancel_by_the_researcher(client):
    sign_in(client)
    pid = participant(client)
    with SimHeadset(client, trial_seconds=0.4, upload=False) as sim:
        pair(client, sim)
        test_id = client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "both"}).json()["testId"]
        assert headset(client, sim.device_id)["total"] == 24
        cmd = lambda name: client.post(f"/api/headsets/{sim.device_id}/command", json={"command": name}).json()

        assert "error" not in cmd("test.pause")
        h = wait_until(lambda: (x := headset(client, sim.device_id))["status"] == "paused" and x, what="paused")
        assert h["pauseReason"] == "doctor"
        assert "error" not in cmd("test.skipTrial")
        wait_until(lambda: "skipped" in headset(client, sim.device_id)["results"], what="skip recorded")
        assert "error" not in cmd("test.resume")
        wait_until(lambda: headset(client, sim.device_id)["status"] == "running", what="running")

        assert "error" not in cmd("test.cancel")
        wait_until(lambda: headset(client, sim.device_id)["status"] == "login", what="back at login")
        test = next(t for t in client.get(f"/api/participants/{pid}").json()["tests"] if t["test_id"] == test_id)
        assert test["outcome"] == "cancelled" and "skipped" in test["results"].split()


def test_cancel_by_the_participant_is_saved(client):
    sign_in(client)
    pid = participant(client)
    with SimHeadset(client, trial_seconds=0.4, upload=False) as sim:
        pair(client, sim)
        test_id = client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "right"}).json()["testId"]
        sim.call(sim.headset.open_cancel)
        wait_until(lambda: headset(client, sim.device_id)["status"] == "confirmingCancel", what="confirming")
        sim.call(sim.headset.confirm_cancel)
        wait_until(lambda: headset(client, sim.device_id)["status"] == "login", what="login")
        test = next(t for t in client.get(f"/api/participants/{pid}").json()["tests"] if t["test_id"] == test_id)
        assert test["outcome"] == "cancelled"


def test_commands_the_headset_cannot_do_now_are_refused(client):
    sign_in(client)
    with SimHeadset(client) as sim:
        pair(client, sim)
        wait_until(lambda: headset(client, sim.device_id)["online"], what="online")
        assert "can't do that now" in client.post(f"/api/headsets/{sim.device_id}/command", json={"command": "test.pause"}).json()["error"]
        assert client.post(f"/api/headsets/{sim.device_id}/command", json={"command": "patient.assign"}).status_code == 400


def test_a_headset_without_the_test_runner_reports_not_supported(client):
    sign_in(client)
    pid = participant(client)
    with SimHeadset(client) as sim:
        sim.headset.milestone1 = True
        pair(client, sim)
        data = client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "left"}).json()
        assert "test runner" in data["error"]
        # the participant was assigned, the test row was never created
        assert client.get(f"/api/participants/{pid}").json()["tests"] == []


def test_starting_on_an_offline_or_busy_headset(client):
    sign_in(client)
    pid, other = participant(client), participant(client)
    with SimHeadset(client, trial_seconds=0.5, upload=False) as sim:
        pair(client, sim)
        token = sim.token
        assert "error" not in client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "left"}).json()
        assert "busy" in client.post(f"/api/participants/{other}/start", json={"headset": sim.device_id, "eye": "left"}).json()["error"]
    wait_until(lambda: not headset(client, "quest-test-0001")["online"], what="offline")
    assert "off or asleep" in client.post(f"/api/participants/{other}/start", json={"headset": "quest-test-0001", "eye": "left"}).json()["error"]
    assert token


# ---------------------------------------------------------------- uploads with a device token
def test_device_token_uploads_only_to_its_own_tests(client):
    sign_in(client)
    pid = participant(client)
    with SimHeadset(client, upload=False, trial_seconds=0.3) as sim:
        pair(client, sim)
        test_id = client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "left"}).json()["testId"]
        auth = {"Authorization": f"Bearer {sim.token}"}
        csv = make_csv(rows=20).encode()
        assert client.post(f"/api/tests/{test_id}/trials/1", content=csv, headers=auth).status_code == 200
        assert client.post("/api/tests/someone-elses-test/trials/1", content=csv, headers=auth).status_code == 404
        # the shared step-1 token still works for any test ID (current APK)
        shared = {"Authorization": f"Bearer {SHARED_TOKEN}"}
        assert client.post("/api/tests/test01-lefteye-x/trials/1", content=csv, headers=shared).status_code == 200
        assert client.post(f"/api/tests/{test_id}/trials/1", content=csv, headers={"Authorization": "Bearer nope"}).status_code == 401
        row = next(t for t in client.get(f"/api/tests/{test_id}/trials").json()["trials"])
        assert row["device_id"] == sim.device_id


# ---------------------------------------------------------------- 12 tests per eye, review and repeats (2 Dec 2026)
def test_plan_is_12_tests_per_eye_smooth_then_saccadic():
    from relay import protocol as p
    both = p.plan_for("both")
    assert [i["trial"] for i in both] == list(range(1, 25))
    assert [i["eye"] for i in both] == ["left"] * 12 + ["right"] * 12
    assert [i["test"] for i in both] == list(range(1, 13)) * 2
    assert [i["kind"] for i in both[:12]] == ["smooth"] * 6 + ["saccadic"] * 6
    assert both[14] == {"trial": 15, "eye": "right", "test": 3, "kind": "smooth", "trajectoryId": "meta_smooth_3"}
    assert both[18]["trajectoryId"] == "meta_saccadic_1"
    assert p.plan_for("right")[0]["eye"] == "right" and p.trials_for("left") == 12


def test_skipped_and_chosen_tests_are_repeated_in_the_same_session(client):
    import storage
    sign_in(client)
    pid = participant(client)
    with SimHeadset(client, trial_seconds=0.15) as sim:
        pair(client, sim)
        test_id = client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "left"}).json()["testId"]
        cmd = lambda name, **extra: client.post(f"/api/headsets/{sim.device_id}/command", json={"command": name, **extra}).json()
        assert "can't do that now" in cmd("test.retake", trials=[1])["error"]        # not in review yet

        assert "error" not in cmd("test.pause")
        wait_until(lambda: headset(client, sim.device_id)["status"] == "paused", what="paused")
        assert "error" not in cmd("test.skipTrial")                                  # test 1 skipped
        assert "error" not in cmd("test.resume")
        wait_until(lambda: headset(client, sim.device_id)["status"] == "review", timeout=10, what="review")
        h = headset(client, sim.device_id)
        assert h["results"] == ["skipped"] + ["ok"] * 11
        test = next(t for t in client.get(f"/api/participants/{pid}").json()["tests"] if t["test_id"] == test_id)
        assert test["outcome"] == "completed"

        assert "Choose tests" in cmd("test.retake", trials=[13])["error"]           # not in this plan
        assert "Choose tests" in cmd("test.retake", trials=[])["error"]
        assert "error" not in cmd("test.retake", trials=[1, 5, 1])
        wait_until(lambda: (x := headset(client, sim.device_id))["status"] == "review" and x["attempts"].get("5") == ["ok", "ok"],
                   timeout=10, what="repeats done")
        h = headset(client, sim.device_id)
        assert h["results"] == ["ok"] * 12 and h["attempts"]["1"] == ["skipped", "ok"]

        wait_until(lambda: len(sim.uploads) == 13, what="13 uploads")
        record = wait_until(lambda: (r := client.get(f"/api/tests/{test_id}/session").json()) and
                            all(t["final"] and t["final"]["file"] for t in r["tests"]) and r, what="session record")
        t1, t5 = record["tests"][0], record["tests"][4]
        assert [a["outcome"] for a in t1["attempts"]] == ["skipped", "ok"]
        assert {k: t1["final"][k] for k in ("attempt", "outcome", "file", "segment")} == \
            {"attempt": 2, "outcome": "ok", "file": "left_sm_1.csv", "segment": 1}
        assert t5["final"]["file"] == "left_sm_5.csv" and t5["attempts"][0]["file"] is None and t5["attempts"][0]["replaced"]
        assert [a["phase"] for a in t5["attempts"]] == ["main", "retake"]
        folder = storage.DATA_DIR / "doctors" / "doctor1" / pid
        manifest = json.loads(next(folder.glob("*/session.json")).read_text())
        assert manifest["testId"] == test_id and manifest["tests"][0]["final"]["attempt"] == 2

        test = next(t for t in client.get(f"/api/participants/{pid}").json()["tests"] if t["test_id"] == test_id)
        assert (test["outcome"], test["results"]) == ("completed", " ".join(["ok"] * 12))
        assert "error" not in cmd("session.end")
        wait_until(lambda: headset(client, sim.device_id)["status"] == "login", what="login")
        test = next(t for t in client.get(f"/api/participants/{pid}").json()["tests"] if t["test_id"] == test_id)
        assert test["outcome"] == "completed"


def test_cancel_during_repeats_goes_back_to_review(client):
    sign_in(client)
    pid = participant(client)
    with SimHeadset(client, trial_seconds=0.02, upload=False) as sim:
        pair(client, sim)
        test_id = client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "right"}).json()["testId"]
        wait_until(lambda: headset(client, sim.device_id)["status"] == "review", timeout=10, what="review")
        sim.headset.trial_seconds = 2
        cmd = lambda name, **extra: client.post(f"/api/headsets/{sim.device_id}/command", json={"command": name, **extra}).json()
        assert "error" not in cmd("test.retake", trials=[7, 8])
        h = wait_until(lambda: (x := headset(client, sim.device_id))["status"] == "running" and x, what="repeating")
        assert (h["phase"], h["trial"], h["attempt"]) == ("retake", 7, 2)
        assert "error" not in cmd("test.cancel")
        wait_until(lambda: headset(client, sim.device_id)["status"] == "review", what="back in review")
        test = next(t for t in client.get(f"/api/participants/{pid}").json()["tests"] if t["test_id"] == test_id)
        assert test["outcome"] == "completed" and test["results"] == " ".join(["ok"] * 12)


def test_both_eyes_rest_between_eyes_and_right_eye_file_names(client):
    import storage
    sign_in(client)
    pid = participant(client)
    with SimHeadset(client, trial_seconds=0.02) as sim:
        pair(client, sim)
        test_id = client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "both"}).json()["testId"]
        h = wait_until(lambda: (x := headset(client, sim.device_id))["status"] == "paused" and x, timeout=10, what="rest")
        assert (h["pauseReason"], h["trial"]) == ("rest", 13)
        assert "error" not in client.post(f"/api/headsets/{sim.device_id}/command", json={"command": "test.resume"}).json()
        wait_until(lambda: headset(client, sim.device_id)["status"] == "review", timeout=10, what="review")
        wait_until(lambda: len(sim.uploads) == 24, what="24 uploads")
        with storage.get_connection() as conn:
            rows = {r[0]: r[1] for r in conn.execute("SELECT trial, path FROM trials WHERE test_id = ?", (test_id,))}
        assert rows[15].endswith("/right_sm_3.csv") and rows[12].endswith("/left_sa_6.csv")
        assert {r["eye_occluded"] for r in client.get(f"/api/tests/{test_id}/trials").json()["trials"] if r["trial"] > 12} == {"left"}


def test_trial_set_route_gives_the_plan(client):
    sign_in(client)
    data = client.get("/api/trial-sets/current?eye=both").json()
    assert data["id"] == "vfc12-v1" and len(data["plan"]) == 24


def test_headset_name_is_the_model_or_the_typed_name_and_reaches_the_headset(client):
    sign_in(client)
    with SimHeadset(client) as sim:
        code = wait_until(lambda: sim.code, what="pair code")
        data = client.post("/api/pair", json={"code": code}).json()          # no name typed: the model
        assert next(x for x in data["headsets"] if x["id"] == sim.device_id)["name"] == "Quest Pro"
        info = wait_until(lambda: [m for m in sim.received if m["type"] == "device.info"], what="device.info")
        assert info[-1]["payload"] == {"name": "Quest Pro"}
        assert client.patch(f"/api/headsets/{sim.device_id}", json={"name": "Room 2 Quest"}).status_code == 200
        wait_until(lambda: sim.received[-1]["type"] == "device.info" and sim.received[-1]["payload"]["name"] == "Room 2 Quest",
                   what="rename sent to the headset")
    with SimHeadset(client, token=sim.token) as again:                          # reconnect: told its name again
        wait_until(lambda: any(m["type"] == "device.info" and m["payload"]["name"] == "Room 2 Quest" for m in again.received),
                   what="name on reconnect")


def test_file_labels_and_old_trajectory_names(client):
    """18 Dec 2026: left_sm_1..6 / left_sa_1..6, and plans saved with the old fove_ names read as meta_."""
    import storage
    from relay import protocol as p
    both = p.plan_for("both")
    assert [p.file_label(i) for i in both] == [f"{e}_{k}_{n}" for e in ("left", "right") for k in ("sm", "sa") for n in range(1, 7)]
    sign_in(client)
    pid = participant(client)
    old = [{**i, "trajectoryId": i["trajectoryId"].replace("meta_", "fove_")} for i in p.plan_for("left")]
    storage.start_test("old-plan", pid, "Quest", "dev-1", "left", "vfc12-v1", old)
    assert storage.plan_of("old-plan") == p.plan_for("left")


def test_gaze_trace_for_the_graphs(client):
    """GET .../trace: the tested eye's gaze in cm on the ball's plane, by time along the path; lost gaze is null."""
    import storage
    from relay.uploads import gaze_trace
    text = make_csv(rows=70, trial=1, bad_fraction=0.2).encode()
    auth = {"Authorization": f"Bearer {SHARED_TOKEN}"}
    doctor_sign_in(client)
    storage.start_test("trace-1", participant(client), "Quest", "dev-1", "left")
    client.cookies.clear()
    assert client.post("/api/tests/trace-1/trials/1", content=text, headers=auth).status_code == 200
    assert client.get("/api/tests/trace-1/trials/1/trace").status_code == 401
    sign_in(client)
    trace = client.get("/api/tests/trace-1/trials/1/trace").json()
    assert trace["eye"] == "left" and trace["t"] == [round((k * 70 // 60) / 70, 3) for k in range(70)] and None in trace["x"]
    ball = [35 * math.sin((k * 70 // 60) / 70 * math.pi) for k in range(70)]
    assert all(abs(g - b) < 2 for g, b in zip(trace["x"], ball) if g is not None)
    assert client.get("/api/tests/trace-1/trials/2/trace").status_code == 404
    assert gaze_trace(make_csv(rows=5, extras=False).encode(), "left") is None


def test_trace_times_fit_any_recording_rate_and_path_length():
    """27 Dec 2026: 60 or 70 rows a second, and paths of 1400 or (later) 1200 rows, all run from 0 to 20 s."""
    import csv
    import io
    from relay.uploads import gaze_trace
    for hz, rows in ((60, 1200), (70, 1400), (30, 600)):
        t = gaze_trace(make_csv(rows=rows, hz=hz).encode(), "left")["t"]
        assert len(t) == rows and t[0] == 0 and 19.9 < t[-1] < 20
    table = list(csv.DictReader(io.StringIO(make_csv(rows=1200, hz=60))))
    for k, row in enumerate(table):
        row["sample"] = str(k)                       # a path of 1200 rows, played at 60 a second
    out = io.StringIO()
    writer = csv.DictWriter(out, table[0].keys())
    writer.writeheader()
    writer.writerows(table)
    t = gaze_trace(out.getvalue().encode(), "left")["t"]
    assert t[600] == 10 and 19.9 < t[-1] < 20


def test_a_short_recording_depends_on_its_rate():
    from relay.uploads import is_short, read_csv
    for hz, full in ((60, 1200), (70, 1400), (72, 1439), (30, 600)):
        assert read_csv(make_csv(rows=full, hz=hz).encode(), 1)[3] == hz
        assert not is_short(full, hz) and is_short(full - 10, hz)
    assert not is_short(1400, None) and is_short(1200, None)          # saved before the rate was


def test_the_website_has_every_trajectory_of_the_plan():
    from relay import protocol as p
    folder = Path(__file__).resolve().parent.parent / "static" / "trajectories"
    for item in p.plan_for("left"):
        lines = (folder / f"{item['trajectoryId']}.csv").read_text().split()
        assert lines[0] == "sample,x,y,z" and len(lines) in (1401, 1201)      # 20 s at 70 or 60 rows a second
