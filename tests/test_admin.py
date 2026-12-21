"""The admin console's routes (admin.py): managing doctors, and never a participant's name in an answer."""
import accounts
import storage
from conftest import PASSWORD, doctor_sign_in
from test_accounts import audit, login, token_of, use
from test_relay import SimHeadset, client, headset, pair, participant, wait_until  # noqa: F401


def admin_in(c):
    use(c, token_of(c, "admin", takeover=True))


def add(c, **body):
    return c.post("/api/admin/doctors", json={"name": "Dr Made Up", "username": "doctor1", "password": PASSWORD, **body}).json()


def test_creating_a_doctor(client):
    admin_in(client)
    for bad, field in (({"name": " "}, "name"), ({"username": "Doctor1"}, "username"), ({"username": "../x"}, "username"),
                       ({"username": "admin"}, "username"), ({"password": "short"}, "password"), ({"password": "x" * 73}, "password")):
        reply = add(client, **bad)
        assert reply["error"] and reply["field"] == field, (bad, reply)
    assert add(client) == {"username": "doctor1"}
    assert "taken" in add(client)["error"]
    d = client.get("/api/admin/doctors").json()["doctors"][0]
    assert (d["username"], d["name"], d["mustChange"], d["signedIn"], d["lastActive"]) == ("doctor1", "Dr Made Up", False, False, None)
    assert d["participants"] == 1                                          # the sample participant from before accounts
    raw = client.get("/api/admin/doctors").text + client.get("/api/admin/doctors/doctor1").text + client.get("/api/admin/log").text
    assert PASSWORD not in raw and "password_hash" not in raw and "$2" not in raw
    client.cookies.clear()
    assert login(client).json()["mustChange"] is False                     # never asked to choose their own (21 Dec 2026)


def test_password_sign_out_and_disable(client):
    doctor = token_of(client)
    admin_in(client)
    post = lambda what, **b: client.post(f"/api/admin/doctors/doctor1/{what}", json=b).json()
    assert post("password", password="short")["error"]
    assert post("password", password="new-made-up-pass", mustChange=False) == {"ok": True}
    admin = client.cookies["session"]
    use(client, doctor)
    assert client.get("/api/me").status_code == 401                        # signed out by the new password
    client.cookies.clear()
    assert login(client).status_code == 401
    assert login(client, password="new-made-up-pass").json()["mustChange"] is False
    doctor = client.cookies["session"]
    use(client, admin)
    assert post("signout") == {"ok": True}
    use(client, doctor)
    assert client.get("/api/me").status_code == 401
    use(client, admin)
    assert post("active", active=False) == {"ok": True}
    client.cookies.clear()
    assert login(client, password="new-made-up-pass").status_code == 403
    use(client, admin)
    assert post("active", active=True) == {"ok": True}
    assert client.patch("/api/admin/doctors/doctor1", json={"name": "Dr New"}).json() == {"ok": True}
    assert client.post("/api/admin/doctors/admin/active", json={"active": False}).status_code == 404     # not a doctor
    client.cookies.clear()
    assert login(client, password="new-made-up-pass").json()["name"] == "Dr New"
    assert {"Set a new password for doctor1", "Signed out doctor1", "Disabled doctor1", "Enabled doctor1"} <= set(audit())


def test_overview_open_session_and_no_names(client):
    doctor_sign_in(client)
    pid = client.post("/api/participants", json={"name": "Zebedee Quillfeather", "gender": "Other", "age": 30,
                                                 "remarks": "secret remark"}).json()["participant"]["id"]
    with SimHeadset(client, trial_seconds=0.4, upload=False) as sim:
        pair(client, sim)
        test_id = client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "both"}).json()["testId"]
        doctor = client.cookies["session"]
        admin_in(client)
        o = client.get("/api/admin/overview").json()
        assert [(s["doctor"], s["participant"], s["total"]) for s in o["open"]] == [("doctor1", pid, 24)] and o["open"][0]["since"]
        assert (o["signedIn"], o["active"], o["thisWeek"], o["headsetsOnline"]) == (1, 1, 1, 1)
        one = client.get("/api/admin/doctors/doctor1").json()
        assert next(p for p in one["participants"] if p["id"] == pid)["sessions"] == 1 and one["doctor"]["weeks"][-1] == 1
        everything = "".join(client.get(p).text for p in ("/api/admin/overview", "/api/admin/doctors", "/api/admin/doctors/doctor1",
                                                          "/api/admin/log", "/api/headsets"))
        assert "Zebedee" not in everything and "Quillfeather" not in everything and "secret remark" not in everything

        assert "session open" in client.post("/api/admin/doctors/doctor1/active", json={"active": False}).json()["error"]
        assert client.post(f"/api/admin/headsets/{sim.device_id}/end").json() == {"ok": True}
        wait_until(lambda: headset(client, sim.device_id)["status"] == "login", what="back at login")
        assert "No session" in client.post(f"/api/admin/headsets/{sim.device_id}/end").json()["error"]
        use(client, doctor)
        rec = client.get(f"/api/tests/{test_id}/session").json()
        assert rec["outcome"] == "cancelled" and any(e["event"] == "ended by the admin" and e["by"] == "admin" for e in rec["log"])


def test_the_admin_can_end_a_session_in_review_or_on_a_lost_headset(client):
    doctor_sign_in(client)
    pid = participant(client)
    with SimHeadset(client, upload=False) as sim:
        pair(client, sim)
        done = client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "left"}).json()["testId"]
        wait_until(lambda: headset(client, sim.device_id)["status"] == "review", timeout=10, what="review")
        admin_in(client)
        assert client.post(f"/api/admin/headsets/{sim.device_id}/end").json() == {"ok": True}
        assert storage.test_info(done)["outcome"] == "completed"           # the finished main run stays finished
        wait_until(lambda: headset(client, sim.device_id)["status"] == "login", what="login")
        sim.headset.trial_seconds = 2
        doctor_sign_in(client)
        lost = client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "left"}).json()["testId"]
        token = sim.token
    admin_in(client)
    wait_until(lambda: not headset(client, "quest-test-0001")["online"], what="offline")
    assert client.post("/api/admin/headsets/quest-test-0001/end").json() == {"ok": True}
    assert storage.test_info(lost)["outcome"] == "cancelled" and storage.open_segment_of(lost) is None
    assert client.get("/api/admin/overview").json()["open"] == [] and token


def test_attention_and_the_log(client):
    admin_in(client)
    o = client.get("/api/admin/overview").json()
    assert o["attention"][0]["kind"] == "oldData" and "doctor1" in o["attention"][0]["text"]
    add(client)
    add(client, username="doctor2", name="Dr Two")
    admin = client.cookies["session"]
    client.cookies.clear()
    for _ in range(5):
        login(client, password="wrong")
    for _ in range(5):
        login(client, username="typed-my-password-here", password="x")
    use(client, admin)
    texts = [a["text"] for a in client.get("/api/admin/overview").json()["attention"]]
    assert any("never signed in" in t for t in texts) and any("5 wrong passwords for doctor1" in t for t in texts)
    raw = client.get("/api/admin/log").text
    assert "typed-my-password-here" not in raw and "unknown username" in raw
    log = client.get("/api/admin/log?kind=Account").json()
    assert {r["kind"] for r in log["log"]} == {"Account"} and not log["more"]
    newest = log["log"][0]["id"]
    assert all(r["id"] < newest for r in client.get(f"/api/admin/log?before={newest}").json()["log"])


def test_the_page_is_served_without_data(client):
    page = client.get("/admin")
    assert page.status_code == 200 and "admin.js" in page.text
    assert client.get("/static/admin/admin.js").status_code == 200


def test_the_admin_and_a_doctor_side_by_side_in_one_browser(client):
    """21 Dec 2026: the admin's sign-in has its own cookie, so the console and a doctor's tab don't replace each other."""
    doctor_sign_in(client)
    assert login(client, "admin", "admin", takeover=True).status_code == 200
    assert client.cookies.get("session") and client.cookies.get("admin_session")
    assert client.get("/api/me").json()["role"] == "doctor"                                         # the doctor's tab
    assert client.get("/api/me", headers={"X-VFC-Console": "admin"}).json()["role"] == "admin"      # the console
    assert client.get("/api/admin/overview").status_code == 200
    assert client.get("/api/participants").status_code == 200
    client.post("/api/logout", headers={"X-VFC-Console": "admin"})                                  # the console signs out
    assert client.get("/api/me").json()["role"] == "doctor"
    assert client.get("/api/admin/overview").status_code == 401


def test_old_requests_to_choose_a_password_are_dropped(client):
    accounts.create_user("doctor9", PASSWORD, must_change=True)
    accounts.prepare()
    assert login(client, "doctor9").json()["mustChange"] is False
