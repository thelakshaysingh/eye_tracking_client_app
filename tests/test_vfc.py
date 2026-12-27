"""The visual field chart: which eyes can be generated, saving, repeats, failures (relay/vfc.py)."""
import pytest

import storage
from conftest import doctor_sign_in
from relay import protocol as p
from relay import vfc
from relay.sample_trial import make_csv
from test_relay import SHARED_TOKEN, client, participant, wait_until  # noqa: F401

AUTH = {"Authorization": f"Bearer {SHARED_TOKEN}"}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(vfc, "SAMPLE_SECONDS", 0.05)
    vfc._running.clear()
    vfc._failed.clear()


def session(c, eye="both", trials=None, test_id=None, plan=None):
    """A finished session with these trials recorded (default: all)."""
    doctor_sign_in(c)
    pid = participant(c)
    test_id, plan = test_id or f"{pid}-20261227-101500-abcd", plan or p.plan_for(eye)
    storage.start_test(test_id, pid, "Quest", "dev-1", eye, trial_set=p.TRIAL_SET, plan=plan)
    for item in plan:
        if trials is None or item["trial"] in trials:
            record(c, test_id, item["trial"], item["eye"])
    storage.close_segment(test_id, 1, "ended")
    return test_id


def record(c, test_id, trial, eye, attempt=1):
    storage.record_attempt(test_id, trial, attempt, "ok")
    covered = "right" if eye == "left" else "left"
    reply = c.post(f"/api/tests/{test_id}/trials/{trial}?attempt={attempt}", headers=AUTH,
                   content=make_csv(rows=20, trial=trial, eye_occluded=covered).encode())
    assert reply.status_code == 200, reply.text


def look(c, test_id):
    return {e["eye"]: e for e in c.get(f"/api/tests/{test_id}/vfc").json()["eyes"]}


def make(c, test_id, **body):
    reply = c.post(f"/api/tests/{test_id}/vfc", json=body)
    assert reply.status_code == 200, reply.text
    return {e["eye"]: e["state"] for e in reply.json()["eyes"]}


def done(c, test_id):
    return wait_until(lambda: (e := look(c, test_id)) and all(x["state"] != "generating" for x in e.values()) and e, what="the chart")


def test_the_sample_has_the_shape_of_the_example():
    assert vfc.POINTS == 76 and all(len(v) == 76 for v in vfc.SAMPLE.values())
    row5 = sum(vfc.ROWS[:4])
    assert vfc.SAMPLE["left"][row5 + 2] == -2 and vfc.SAMPLE["right"][row5 + 7] == -2       # the blind spot, mirrored


def test_generated_once_then_shown(client, monkeypatch):
    calls, real = [], vfc.predict
    monkeypatch.setattr(vfc, "predict", lambda eye, recordings: calls.append((eye, [r["label"] for r in recordings], all(r["path"].is_file() for r in recordings))) or real(eye, recordings))
    test_id = session(client)
    assert {e["state"] for e in look(client, test_id).values()} == {"none"} and not calls        # looking doesn't start it
    assert make(client, test_id) == {"left": "generating", "right": "generating"}
    make(client, test_id)                                                                        # a second click
    eyes = done(client, test_id)
    assert [e["state"] for e in eyes.values()] == ["ready", "ready"] and eyes["left"]["values"] == vfc.SAMPLE["left"]
    assert eyes["left"]["sample"] is True
    assert make(client, test_id) == {"left": "ready", "right": "ready"}
    labels = [f"{k}_{n}" for k in ("sm", "sa") for n in range(1, 7)]
    assert calls == [(eye, [f"{eye}_{x}" for x in labels], True) for eye in ("left", "right")]


def test_only_the_complete_eye(client):
    test_id = session(client, trials=set(range(1, 23)))                    # right_sa_5 and right_sa_6 were not recorded
    assert make(client, test_id) == {"left": "generating", "right": "missing"}
    eyes = done(client, test_id)
    assert eyes["left"]["state"] == "ready" and eyes["right"]["values"] is None
    assert eyes["right"]["missing"] == ["right_sa_5", "right_sa_6"] and eyes["right"]["recorded"] == 10
    for trial in (23, 24):
        record(client, test_id, trial, "right")
    assert make(client, test_id) == {"left": "ready", "right": "generating"}     # only the new eye
    assert done(client, test_id)["right"]["state"] == "ready"


def test_single_eye_session_and_a_short_follow_up(client):
    test_id = session(client, eye="right")
    assert list(look(client, test_id)) == ["right"] and make(client, test_id) == {"right": "generating"}
    done(client, test_id)
    short = session(client, eye="left", test_id="short-1", plan=[{**i, "trial": n} for n, i in enumerate(p.plan_for("left")[3:6], 1)])
    assert make(client, short) == {"left": "missing"} and look(client, short)["left"]["recorded"] == 3


def test_a_repeat_makes_only_that_eye_outdated(client):
    test_id = session(client)
    make(client, test_id)
    done(client, test_id)
    record(client, test_id, 3, "left", attempt=2)
    eyes = look(client, test_id)
    assert eyes["left"]["state"] == "outdated" and eyes["left"]["values"] and eyes["right"]["state"] == "ready"
    assert make(client, test_id)["left"] == "outdated"                     # not redone unless asked
    assert make(client, test_id, again=True) == {"left": "generating", "right": "ready"}
    assert done(client, test_id)["left"]["state"] == "ready"


@pytest.mark.parametrize("bad", [lambda *_: 1 / 0, lambda *_: [30] * 54, lambda *_: [float("nan")] * 76])
def test_a_failure_can_be_tried_again(client, monkeypatch, bad):
    real = vfc.predict
    test_id = session(client, eye="left")
    monkeypatch.setattr(vfc, "predict", bad)
    make(client, test_id)
    assert done(client, test_id)["left"]["state"] == "failed"
    assert make(client, test_id) == {"left": "failed"}
    monkeypatch.setattr(vfc, "predict", real)
    assert make(client, test_id, again=True) == {"left": "generating"}
    assert done(client, test_id)["left"]["state"] == "ready"


def test_samples_are_ignored_once_the_model_is_connected(client, monkeypatch):
    test_id = session(client, eye="left")
    make(client, test_id)
    done(client, test_id)
    monkeypatch.setattr(vfc, "MODEL", "vfc-net-1")
    assert look(client, test_id)["left"]["state"] == "none"
    make(client, test_id)
    assert done(client, test_id)["left"]["sample"] is False


def test_not_while_open_and_not_without_a_plan(client):
    doctor_sign_in(client)
    pid = participant(client)
    storage.start_test("open-1", pid, "Quest", "dev-1", "left", trial_set=p.TRIAL_SET, plan=p.plan_for("left"))
    assert client.post("/api/tests/open-1/vfc").status_code == 409
    storage.start_test("old-1", pid, "Quest", "dev-1", "left")
    assert client.get("/api/tests/old-1/vfc").status_code == 404
