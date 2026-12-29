"""The `monitor` command (29 Dec 2026): what /api/monitor says and to whom, and the screens tools/monitor.py draws from it."""
import importlib
import io
import json

import pytest
from fastapi.testclient import TestClient

import storage
from conftest import doctor_sign_in
from relay import watch as watching
from relay.sample_trial import make_csv
from test_relay import SHARED_TOKEN, SimHeadset, client, headset, pair, participant, wait_until  # noqa: F401


@pytest.fixture()
def ask(client, monkeypatch):
    """Asks /api/monitor the way the command on the VM does: from the same machine."""
    monkeypatch.setenv("VFC_MONITOR", "1")
    monkeypatch.setattr(watching, "SLOW_PARTS_S", 0)
    local = TestClient(client.app, client=("127.0.0.1", 50000))            # not entered: `client` already started the app
    return lambda **headers: local.get("/api/monitor", headers=headers)


def test_only_a_program_on_the_same_machine_gets_an_answer(client, ask, monkeypatch):
    assert ask().status_code == 200
    unknown = client.get("/api/nothing-here")
    for reply in (client.get("/api/monitor"), ask(**{"X-Forwarded-For": "127.0.0.1"}), ask(**{"CF-Connecting-IP": "127.0.0.1"})):
        assert (reply.status_code, reply.json()) == (404, unknown.json())
    monkeypatch.delenv("VFC_MONITOR")
    assert ask().status_code == 404


def test_requests_are_listed_with_who_and_from_where_but_no_private_words(client, ask):
    client.get("/api/headsets")
    assert client.post("/api/login", json={"username": "secret-typed-here", "password": "x"}).status_code == 401
    assert client.post("/api/login", json={"username": "secret-typed-here", "password": "x"}).status_code == 401
    doctor_sign_in(client)
    pid = participant(client)
    client.get(f"/api/participants/{pid}/reports/Test%20Person.pdf")
    client.get("/%1b%5b2Jbad?password=hidden")
    client.get("/api/health", headers={"User-Agent": "vfc-monitor"})
    d = ask().json()
    got = [(r["status"], r["who"], r["address"], f"{r['method']} {r['path']}") for r in d["requests"]]
    assert got == [(404, None, "testclient", "GET /?[2Jbad"), (404, "doctor1", "testclient", f"GET /api/participants/{pid}/reports/…"),
                   (200, "doctor1", "testclient", "POST /api/participants"), (200, "doctor1", "testclient", "POST /api/login"),
                   (401, None, "testclient", "POST /api/login"), (401, None, "testclient", "POST /api/login"), (401, None, "testclient", "GET /api/headsets")]
    assert d["traffic"]["lastMinute"] == 7 and sum(d["traffic"]["minutes"]) == 7 and d["traffic"]["failed"] == 5
    assert [(n["text"], n["times"]) for n in d["log"] if n["event"] == "wrong password"] == [("from testclient", 2)]
    raw = json.dumps(d)
    assert not any(word in raw for word in ("Test Person", "secret-typed-here", "hidden", "\\u001b"))


def test_an_error_in_the_server_is_counted(client, ask):
    @client.app.get("/api/breaks")
    def breaks():
        raise RuntimeError("made up")
    quiet = TestClient(client.app, raise_server_exceptions=False)
    client.app.router.routes.insert(0, client.app.router.routes.pop())      # before the static files
    assert quiet.get("/api/breaks").status_code == 500
    d = ask().json()
    assert d["errors"] == 1 and d["requests"][0]["status"] == 500


def test_two_sessions_at_once_and_their_recordings(client, ask):
    doctor_sign_in(client)
    first, second = participant(client), participant(client)
    with SimHeadset(client, "quest-test-0001", trial_seconds=30) as one, SimHeadset(client, "quest-test-0002", trial_seconds=30) as two:
        pair(client, one, "Room 1")
        pair(client, two, "Room 2")
        assert [h["name"] for h in ask().json()["headsets"]] == ["Room 1", "Room 2"] and ask().json()["sessions"] == []
        tests = [client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "both"}).json()["testId"]
                 for pid, sim in ((first, one), (second, two))]
        wait_until(lambda: headset(client, two.device_id)["status"] == "running", what="second test running")
        assert client.post(f"/api/headsets/{two.device_id}/command", json={"command": "test.pause"}).status_code == 200
        wait_until(lambda: headset(client, two.device_id)["status"] == "paused", what="pause")
        lost = client.post(f"/api/tests/{tests[0]}/trials/1", content=make_csv(rows=1200, bad_fraction=0.5).encode(),
                           headers={"Authorization": f"Bearer {one.token}"})
        assert lost.status_code == 200
        d = ask().json()
        a, b = d["sessions"]
        assert (a["name"], a["id"], a["doctor"], a["status"], a["trial"], a["total"], a["poor"]) == ("Room 1", first, "doctor1", "running", 1, 24, [1])
        assert 0 <= a["seconds"] < 30 and len(a["plan"]) == 24
        assert (b["name"], b["id"], b["status"], b["pauseReason"], b["seconds"]) == ("Room 2", second, "paused", "doctor", None)
        r = d["recordings"][0]
        assert (r["id"], r["test"], r["rows"], r["short"]) == (first, "left_sm_1", 1200, False)
        assert r["modelEmpty"] == round(1200 * (100 - r["valid"]) / 100)
        upload = next(x for x in d["requests"] if "/trials/" in x["path"])
        assert upload["who"] == "Room 1" and tests[0] not in upload["path"]
        said = [line["event"] for line in d["log"]]
        assert said.count("session started") == 2 and "file received" in said and "headset paired" in said and "Started a" not in json.dumps(d["log"])
        assert "Test Person" not in json.dumps(d)
        draw_all(d)
    wait_until(lambda: "headset disconnected" in [line["event"] for line in ask().json()["log"]], what="disconnect line")


# ---------------------------------------------------------------- the screens
def draw(d, width=126, height=34, page="main", extra=None, **view):
    pytest.importorskip("rich")
    from rich.console import Console
    monitor = importlib.import_module("tools.monitor")
    out = io.StringIO()
    console = Console(file=out, width=width, height=height, force_terminal=False, legacy_windows=False)
    console.print(monitor.screen(d, {"site_name": "example.org", "site": None, "services": {}, "error": None, "stale": None, **(extra or {})},
                                 {"page": page, "scroll": 0, "errors": False, "frozen": False, **view}, width, height), height=height)
    text = out.getvalue()
    assert max(map(len, text.splitlines())) <= width
    return text


def draw_all(d):
    text = draw(d)
    for words in ("2 sessions open: do not update", "Live sessions (2)", "RECORDING", "PAUSED", "paused by the doctor", "Test 1 of 24", "Left eye, smooth 1", "left_sm_1", "Room 2"):
        assert words in text, (words, text)
    assert "POST /api/tests/P" in draw(d, page="requests") and "session started" in draw(d, page="log")
    many = {**d, "sessions": d["sessions"] * 4}
    assert "Live sessions (8)" in draw(many)
    for width, height in ((60, 20), (80, 24), (40, 12), (200, 60)):
        for page in ("main", "requests", "log"):
            draw(d, width, height, page)
            draw(many, width, height, page)


def test_the_screen_with_nobody_there_and_without_a_server(client, ask):
    text = draw(ask().json(), extra={"site": {"ok": True, "ms": 40, "days": 61, "history": [40, 42]}, "services": {"vfc": "active", "caddy": "failed"}})
    for words in ("safe to update", "Nobody is being tested", "No recordings yet", "61 days left", "caddy failed"):
        assert words in text, (words, text)
    text = draw(None, extra={"error": "No answer on port 3000", "services": {"vfc": "failed"}})
    assert "The server is not answering" in text and "No answer on port 3000" in text and "journalctl" in text


MACHINE = {"cpu": [.1, .2] * 75, "load": .12, "memory": [.5] * 150, "memoryFree": 450e6, "swap": .1, "swapFree": 9e8, "network": (1200, 3400), "up": 90000, "restart": False}


def test_health_says_what_is_wrong_and_keeps_the_important_rows(client, ask):
    d = ask().json()
    d["disk"] = {"used": 30, "free": 70, "total": 100}
    fine = {"site": {"ok": True, "ms": 40, "days": 61, "history": [40, 42]}, "services": {"vfc": "active"}, "machine": MACHINE}
    text = draw(d, extra=fine)
    for words in ("● All good", "CPU", "load 0.12", "Memory", "50%", "Swap", "Disk", "30%", "Network", "1 KB/s", "on for 1 d 1 h", "Recordings"):
        assert words in text, (words, text)
    assert "CPU, last 5 minutes" in draw(d, 160, 50, extra=fine)
    text = draw(d, extra={**fine, "machine": {**MACHINE, "memory": [.97], "restart": True}, "services": {"vfc": "active", "caddy": "failed"}})
    assert "● caddy failed, memory is nearly full, Ubuntu wants" in text
    low = draw(d, 60, 24, extra=fine)
    assert "All good" in low and "Memory" in low and "Swap" not in low


def test_the_machine_is_read_on_linux_only(monkeypatch):
    pytest.importorskip("rich")
    monitor = importlib.import_module("tools.monitor")
    said = {"/proc/stat": "cpu 100 0 100 800 0 0 0 0 0 0", "/proc/meminfo": "MemTotal: 1000 kB\nMemAvailable: 400 kB\nSwapTotal: 1000 kB\nSwapFree: 900 kB",
            "/proc/net/dev": "a\nb\n lo: 9 0 0 0 0 0 0 0 9 0\n eth0: 1000 0 0 0 0 0 0 0 500 0", "/proc/loadavg": "0.25 0 0 1/1 1", "/proc/uptime": "100.0 1"}
    monkeypatch.setattr(monitor, "lines_of", lambda path: said[path].splitlines())
    reader = monitor.Reader(3000, None, "127.0.0.1")
    reader.read_machine()
    assert "cpu" not in reader.machine and round(reader.machine["memory"][-1], 3) == .6 and round(reader.machine["swap"], 3) == .1
    said["/proc/stat"] = "cpu 150 0 100 850 0 0 0 0 0 0"
    said["/proc/net/dev"] = said["/proc/net/dev"].replace("1000", "3000")
    reader.read_machine()
    assert reader.machine["cpu"] == [.5] and reader.machine["network"][0] > 0 and reader.machine["network"][1] == 0
    def missing(path):
        raise FileNotFoundError(path)
    monkeypatch.setattr(monitor, "lines_of", missing)
    reader.read_machine()
    assert reader.machine == {}


def test_keys():
    pytest.importorskip("rich")
    monitor = importlib.import_module("tools.monitor")
    view = {"page": "main", "scroll": 0, "errors": False, "frozen": False}
    assert monitor.keys_in("r\x1b[B\x1b[Be") == ["r", "\x1b[B", "\x1b[B", "e"]
    assert all(monitor.press(k, view) for k in monitor.keys_in("r\x1b[B\x1b[Bp"))
    assert view == {"page": "requests", "scroll": 2, "errors": False, "frozen": True}
    assert monitor.press("e", view) and view["errors"] and monitor.press("q", view) and view["page"] == "main"
    assert monitor.press("q", view) is False
