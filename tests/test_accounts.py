"""Doctor accounts (19 Dec 2026): one sign-in per account, passwords, who may open what, the doctors' folders, and the
one-time move of participants from before accounts. Temporary database and folders only, never data/."""
import re

import pytest

import accounts
import storage
from conftest import PASSWORD, doctor_sign_in
from relay.sample_trial import make_csv
from test_relay import SHARED_TOKEN, SimHeadset, client, headset, pair, participant, wait_until  # noqa: F401

PDF = b"%PDF-1.4\n% made up\n" + b"x" * 300


def login(c, username="doctor1", password=PASSWORD, **extra):
    return c.post("/api/login", json={"username": username, "password": password, **extra})


def token_of(c, username="doctor1", **extra):
    """Sign in on "another computer": returns that browser's cookie and leaves this one signed out."""
    c.cookies.clear()
    if username != "admin":
        accounts.create_user(username, PASSWORD)
    reply = login(c, username, "admin" if username == "admin" else PASSWORD, **extra)
    assert reply.status_code == 200, reply.text
    token = c.cookies.get("session") or c.cookies["admin_session"]         # the admin's own cookie (21 Dec 2026)
    c.cookies.clear()
    return token


def use(c, token):
    """This browser holds only `token`, in both cookies, so any page's request carries it."""
    c.cookies.clear()
    c.cookies.set("session", token)
    c.cookies.set("admin_session", token)


def audit():
    with storage.get_connection() as conn:
        return [r["details"] for r in conn.execute("SELECT details FROM audit ORDER BY id").fetchall()]


# ---------------------------------------------------------------- one sign-in per account
def test_second_computer_is_asked_and_then_replaces_the_first(client):
    first = token_of(client)
    reply = login(client)                                                  # another computer, no cookie
    assert reply.status_code == 409 and reply.json()["openElsewhere"] is True and "set-cookie" not in reply.headers
    use(client, first)
    assert client.get("/api/me").status_code == 200                        # asking alone changes nothing

    second = token_of(client, takeover=True)
    use(client, first)
    gone = client.get("/api/headsets")
    assert gone.status_code == 401 and "another computer" in gone.json()["detail"]
    use(client, second)
    assert client.get("/api/headsets").status_code == 200
    with storage.get_connection() as conn:
        rows = conn.execute("SELECT * FROM signins").fetchall()
    assert len(rows) == 1 and second not in str(dict(rows[0]))             # one row, and only the hash
    assert "Signed in, and signed out another computer" in audit()


def test_a_wrong_password_never_says_the_account_is_open(client):
    token_of(client)
    assert login(client, password="not the password").status_code == 401
    assert login(client, username="nobody-here").json() == login(client, password="wrong again!!").json()


def test_same_browser_and_a_silent_computer_are_not_asked(client):
    first = token_of(client)
    use(client, first)
    assert login(client).status_code == 200                                # the same browser signs in again
    client.cookies.clear()
    accounts._seen.clear()
    with storage.get_connection() as conn:
        conn.execute("UPDATE signins SET last_seen = last_seen - ?", (accounts.QUIET_S + 5,))
        conn.commit()
    assert login(client).status_code == 200                                # closed laptop: no question


def test_sign_out_and_expiry_end_the_sign_in(client):
    token = token_of(client)
    use(client, token)
    assert client.post("/api/logout").status_code == 200
    use(client, token)
    assert client.get("/api/me").status_code == 401
    token = token_of(client)
    with storage.get_connection() as conn:
        conn.execute("UPDATE signins SET expires = 1")
        conn.commit()
    use(client, token)
    assert client.get("/api/me").status_code == 401


def test_five_wrong_passwords_block_this_account_for_a_while(client, monkeypatch):
    accounts.create_user("doctor1", PASSWORD)
    for _ in range(5):
        assert login(client, password="wrong").status_code == 401
    assert login(client).status_code == 429                                # even the right one
    assert any("5 wrong passwords for doctor1" in d for d in audit())
    accounts.create_user("doctor2", PASSWORD)
    assert login(client, "doctor2").status_code == 200                     # others are not blocked
    now = accounts.time.time()
    monkeypatch.setattr(accounts.time, "time", lambda: now + accounts.WRONG_WINDOW_S + 1)
    client.cookies.clear()
    assert login(client).status_code == 200


def test_cookie_is_safe(client):
    accounts.create_user("doctor1", PASSWORD)
    cookie = login(client).headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "secure" not in cookie       # http on the laptop
    client.base_url = "https://testserver"
    assert "secure" in login(client, takeover=True).headers["set-cookie"].lower()


# ---------------------------------------------------------------- passwords
def test_the_doctor_must_choose_their_own_password_first(client):
    accounts.create_user("doctor1", PASSWORD, must_change=True)
    assert login(client).json()["mustChange"] is True
    assert client.get("/api/participants").status_code == 403
    change = lambda **b: client.post("/api/me/password", json=b).json()
    assert "wrong" in change(current="nope", new="another-made-up-1")["error"]
    assert "12" in change(current=PASSWORD, new="short")["error"]
    assert "72" in change(current=PASSWORD, new="é" * 40)["error"]         # 80 bytes
    assert "differs" in change(current=PASSWORD, new=PASSWORD)["error"]
    assert change(current=PASSWORD, new="another-made-up-1") == {"ok": True}
    assert client.get("/api/participants").status_code == 200
    client.cookies.clear()
    assert login(client).status_code == 401 and login(client, password="another-made-up-1", takeover=True).status_code == 200
    assert login(client, password="x" * 100).status_code == 401            # longer than bcrypt reads: no error 500


def test_a_disabled_account_is_out_at_once(client):
    token = token_of(client)
    with storage.get_connection() as conn:
        conn.execute("UPDATE users SET active = 0")
        conn.commit()
    use(client, token)
    assert client.get("/api/me").status_code == 401
    assert login(client).status_code == 403 and login(client, password="wrong").status_code == 401


# ---------------------------------------------------------------- who may open what: every route of the server
OPEN = {("POST", "/api/login"), ("POST", "/api/logout"), ("GET", "/api/me"), ("POST", "/api/me/password"),     # say themselves what is wrong
        ("GET", "/api/health"), ("GET", "/api/device/ping"),
        ("POST", "/api/tests/{test_id}/trials/{n}")}   # the headset, by token
SHARED = {("GET", "/api/headsets"), ("POST", "/api/pair"), ("PATCH", "/api/headsets/{device_id}"), ("DELETE", "/api/headsets/{device_id}")}


def api_routes(c):
    def walk(routes):
        for r in routes:
            if getattr(r, "methods", None):
                yield from ((m, r.path) for m in r.methods if m != "HEAD" and r.path.startswith("/api/"))
            elif getattr(r, "routes", None):
                yield from walk(r.routes)
    found = {(m.upper(), path) for path, ops in c.app.openapi()["paths"].items() for m in ops if path.startswith("/api/")}
    found |= set(walk(c.app.routes))
    assert len(found) > 30, found
    return sorted(found)


def call(c, method, path, pid, test_id):
    url = path.replace("{pid}", pid).replace("{test_id}", test_id).replace("{n}", "1").replace("{name}", "a.pdf") \
        .replace("{device_id}", "quest-x").replace("{username}", "doctor3")
    assert "{" not in url, url
    body = {"headset": "quest-x", "eye": "left", "trials": [1], "mode": "reopen", "reason": "x", "command": "test.pause", "name": "n", "code": "1"}
    return c.request(method, url, json=body if method in ("POST", "PUT", "PATCH") else None)


def test_every_route_checks_who_is_asking(client):
    doctor_sign_in(client)
    pid = participant(client)
    storage.start_test("mine-1", pid, "Quest", "dev-1", "left")
    owner = client.cookies["session"]
    other, admin = token_of(client, "doctor2"), token_of(client, "admin")
    for method, path in api_routes(client):
        if (method, path) in OPEN:
            continue
        client.cookies.clear()
        assert call(client, method, path, pid, "mine-1").status_code == 401, (method, path)
        use(client, other)                                                 # another doctor
        status = call(client, method, path, pid, "mine-1").status_code
        if path.startswith("/api/admin/"):
            assert status == 403, (method, path)
        elif "{pid}" in path or "{test_id}" in path:
            assert status == 404, (method, path, status)
        use(client, admin)
        status = call(client, method, path, pid, "mine-1").status_code
        if not path.startswith("/api/admin/") and (method, path) not in SHARED:
            assert status == 403, (method, path, status)
    use(client, owner)
    assert client.get(f"/api/participants/{pid}").status_code == 200


def test_each_doctor_sees_only_their_own(client):
    doctor_sign_in(client)
    pid = participant(client)
    storage.start_test("mine-1", pid, "Quest", "dev-1", "left")
    auth = {"Authorization": f"Bearer {SHARED_TOKEN}"}
    assert client.post("/api/tests/mine-1/trials/1", content=make_csv(rows=20).encode(), headers=auth).status_code == 200
    one = client.get("/api/participants").json()
    assert pid in [p["id"] for p in one["participants"]] and one["tests_today"] == 1
    assert len(client.get("/api/trials/recent").json()["trials"]) == 1
    use(client, token_of(client, "doctor2"))
    two = client.get("/api/participants").json()
    assert two["participants"] == [] and two["tests_today"] == 0
    assert client.get("/api/trials/recent").json()["trials"] == []
    assert participant(client) == f"P{int(pid[1:]) + 1:03d}"               # one series for everyone


# ---------------------------------------------------------------- headsets are shared, sessions are not
def test_another_doctors_session_is_hidden_and_goes_on_through_a_takeover(client):
    doctor_sign_in(client)
    pid = participant(client)
    with SimHeadset(client, trial_seconds=0.3, upload=False) as sim:
        pair(client, sim)
        test_id = client.post(f"/api/participants/{pid}/start", json={"headset": sim.device_id, "eye": "left"}).json()["testId"]
        doctor1 = client.cookies["session"]

        use(client, token_of(client, "doctor2"))
        theirs = participant(client)
        raw = client.get("/api/headsets").text
        assert pid not in raw and test_id not in raw
        h = headset(client, sim.device_id)
        assert (h["status"], h["results"], h["plan"], h["allowed"]) == ("inUse", [], [], [])
        for reply in (client.post(f"/api/headsets/{sim.device_id}/command", json={"command": "test.cancel"}),
                      client.post(f"/api/participants/{theirs}/start", json={"headset": sim.device_id, "eye": "left"}),
                      client.delete(f"/api/headsets/{sim.device_id}")):
            assert reply.json()["error"] and pid not in reply.text, reply.text
        assert len(client.get("/api/headsets").json()["headsets"]) == 1

        use(client, token_of(client, "admin"))                             # the admin: whose, the ID and how far
        h = headset(client, sim.device_id)
        assert (h["doctor"], h["participant"], h["total"], h["testId"], h["results"]) == ("doctor1", pid, 12, None, [])
        assert "session open" in client.delete(f"/api/headsets/{sim.device_id}").json()["error"]

        new = token_of(client, takeover=True)                              # doctor1 on another computer, mid-test
        use(client, doctor1)
        assert client.get("/api/headsets").status_code == 401
        use(client, new)
        h = headset(client, sim.device_id)
        assert h["testId"] == test_id and h["status"] == "running"
        assert "error" not in client.post(f"/api/headsets/{sim.device_id}/command", json={"command": "test.pause"}).json()
        log = client.get(f"/api/tests/{test_id}/session").json()["log"]
        assert any(e["event"] == "paused" and e["by"] == "doctor1" for e in log)


# ---------------------------------------------------------------- IDs and folders
def test_ids_are_never_used_twice(client):
    doctor_sign_in(client)
    first = participant(client)
    with storage.get_connection() as conn:
        conn.execute("DELETE FROM participants WHERE id = ?", (first,))
        conn.commit()
    assert participant(client) != first
    (storage.DATA_DIR / "reports" / "P050").mkdir(parents=True)            # a leftover folder counts on a first start
    with storage.get_connection() as conn:
        conn.execute("DELETE FROM counters")
        conn.commit()
    storage.init_db()
    assert participant(client) == "P051"


def test_two_doctors_adding_at_once_get_different_ids(client, monkeypatch):
    doctor_sign_in(client)
    taken, real = participant(client), storage.next_id
    answers = iter([taken])                                                # the number read just before the other one saved
    monkeypatch.setattr(storage, "next_id", lambda: next(answers, None) or real())
    assert participant(client) not in (taken, None)


def test_recordings_and_reports_go_to_the_doctors_folder(client):
    use(client, token_of(client, "doctor2"))
    pid = participant(client)
    storage.start_test(f"{pid}-20261219-101500-abcd", pid, "Quest", "dev-1", "left")
    auth = {"Authorization": f"Bearer {SHARED_TOKEN}"}
    assert client.post(f"/api/tests/{pid}-20261219-101500-abcd/trials/1", content=make_csv(rows=20).encode(), headers=auth).status_code == 200
    assert client.put(f"/api/participants/{pid}/reports/a.pdf", content=PDF).status_code == 200
    files = {f.relative_to(storage.DATA_DIR).as_posix() for f in (storage.DATA_DIR / "doctors").rglob("*") if f.is_file()}
    home = f"doctors/doctor2/{pid}"
    assert f"{home}/2026-12-19_10-15-00/left_t1.csv" in files and f"{home}/reports/a.pdf" in files
    assert not any("Test" in f or "Person" in f for f in files)            # never the name


def test_a_path_outside_the_doctors_folder_is_not_served(client):
    doctor_sign_in(client)
    pid = participant(client)
    storage.start_test("mine-1", pid, "Quest", "dev-1", "left")
    auth = {"Authorization": f"Bearer {SHARED_TOKEN}"}
    client.post("/api/tests/mine-1/trials/1", content=make_csv(rows=20).encode(), headers=auth)
    assert client.get("/api/tests/mine-1/trials/1/file").status_code == 200
    for bad in ("../secret.csv", "doctors/doctor2/P009/x.csv", f"doctors/doctor1/{pid}/../../doctor2/x.csv"):
        target = storage.DATA_DIR / bad
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("private")
        with storage.get_connection() as conn:
            conn.execute("UPDATE trials SET path = ?", (bad,))
            conn.commit()
        assert client.get("/api/tests/mine-1/trials/1/file").status_code == 404, bad


@pytest.mark.parametrize("name", ["admin/../x", "..", "Doctor1", "a b", "", "ab", "-abc", "x" * 31])
def test_usernames_that_cannot_be_folders(name):
    with pytest.raises(ValueError):
        storage.doctor_folder(name)


# ---------------------------------------------------------------- participants from before accounts
def old_server(root):
    """A data folder as the version of 18 Dec 2026 left it."""
    with storage.get_connection() as conn:
        for ddl in ("CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL)",
                    "CREATE TABLE logins (token_hash TEXT PRIMARY KEY, username TEXT NOT NULL, expires REAL NOT NULL)",
                    "CREATE TABLE participants (id TEXT PRIMARY KEY, name TEXT NOT NULL, gender TEXT NOT NULL, age INTEGER NOT NULL, va_right TEXT,"
                    " va_left TEXT, remarks TEXT, created_at TEXT NOT NULL, updated_at TEXT)"):
            conn.execute(ddl)
        for name in ("admin", "andrew"):
            conn.execute("INSERT INTO users (username, password_hash) VALUES (?, ?)", (name, accounts.hash_password("admin")))
        conn.execute("INSERT INTO participants VALUES ('P002', 'Old Person', 'Other', 40, '', '', '', '2026-12-01T10:00:00', '')")
        conn.commit()
    files = {"uploads/P002_Old-Person/2026-12-02_10-00-00/left_t01.csv": b"t_ms,trial\n1,1\n",
             "uploads/P002_Old-Person/2026-12-02_10-00-00/session.json": b"{}",
             "uploads/P002_Old-Person/2026-12-02_10-00-00/.testid": b"P002-20261202-100000-aaaa\n",
             "uploads/test01-lefteye-1/t01_a1.csv": b"step 1", "reports/P002/old.pdf": PDF, "reports/P008/gone.pdf": PDF}
    for name, data in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    return files


def test_old_participants_go_to_doctor1_with_their_files(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path)
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "vfc.db")
    monkeypatch.delenv("VFC_OLD_DATA_DOCTOR", raising=False)
    old_server(tmp_path)
    accounts.prepare()                                                     # first start of the new version
    from relay import uploads
    uploads.ensure_tables()
    storage.start_test("P002-20261202-100000-aaaa", "P002", "Quest", "dev-1", "left")
    with storage.get_connection() as conn:
        conn.execute("INSERT INTO trials (test_id, trial, attempt, path, samples, valid_percent, bytes, received_at) VALUES (?, 1, 1, ?, 1, 99, 1, ?)",
                     ("P002-20261202-100000-aaaa", "uploads/P002_Old-Person/2026-12-02_10-00-00/left_t01.csv", "2026-12-02T10:01:00"))
        conn.commit()
    assert storage.doctors_by_participant() == {"P002": ""}                # nobody's until doctor1 exists
    assert (accounts.get_user("admin")["role"], accounts.get_user("andrew")["role"]) == ("admin", "doctor")
    assert (tmp_path / "uploads/P002_Old-Person/2026-12-02_10-00-00/left_t01.csv").is_file()

    accounts.create_user("doctor2", PASSWORD)
    assert storage.participants_of("doctor2") == []
    accounts.create_user("doctor1", PASSWORD)
    new = "doctors/doctor1/P002/2026-12-02_10-00-00"
    for _ in range(2):                                                     # a later start changes nothing more
        assert [p["id"] for p in storage.participants_of("doctor1")] == ["P002"]
        assert (tmp_path / new / "left_t01.csv").read_bytes() == b"t_ms,trial\n1,1\n"
        assert (tmp_path / new / ".testid").is_file() and (tmp_path / "doctors/doctor1/P002/reports/old.pdf").read_bytes() == PDF
        assert not (tmp_path / "uploads/P002_Old-Person").exists() and not (tmp_path / "reports/P002").exists()
        assert (tmp_path / "uploads/test01-lefteye-1/t01_a1.csv").is_file() and (tmp_path / "reports/P008/gone.pdf").is_file()
        with storage.get_connection() as conn:
            assert conn.execute("SELECT path FROM trials").fetchone()[0] == f"{new}/left_t01.csv"
        assert uploads.folder_of("P002-20261202-100000-aaaa") == tmp_path / new
        accounts.prepare()
    assert storage.next_id() == "P009"                                     # P008's leftover folder still counts


def test_an_upload_before_the_doctor_exists_is_found_later(client):
    """doctor1 isn't there yet, but the headset still sends a recording of an old participant."""
    storage.start_test("P001-20261219-090000-abcd", "P001", "Quest", "dev-1", "left")
    auth = {"Authorization": f"Bearer {SHARED_TOKEN}"}
    assert client.post("/api/tests/P001-20261219-090000-abcd/trials/1", content=make_csv(rows=20).encode(), headers=auth).status_code == 200
    assert (storage.DATA_DIR / "uploads/P001-20261219-090000-abcd/t01_a1.csv").is_file()
    doctor_sign_in(client)
    assert client.get("/api/tests/P001-20261219-090000-abcd/trials/1/file").status_code == 200
    assert (storage.DATA_DIR / "doctors/doctor1/P001/2026-12-19_09-00-00/t01_a1.csv").is_file()
    assert not (storage.DATA_DIR / "uploads/P001-20261219-090000-abcd").exists()


def test_a_wrong_old_data_doctor_is_said_at_the_start(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path)
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "vfc.db")
    monkeypatch.setenv("VFC_OLD_DATA_DOCTOR", "Ayush")
    with pytest.raises(SystemExit, match="Ayush"):
        accounts.prepare()


def test_an_interrupted_move_is_finished_at_the_next_start(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path)
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "vfc.db")
    old_server(tmp_path)
    moves, real = [], storage.datafiles.move

    def stops(old, new):
        if len(moves) == 2:
            raise OSError("power cut")
        moves.append(new)
        real(old, new)
    accounts.prepare()
    monkeypatch.setattr(storage.datafiles, "move", stops)
    assert accounts.create_user("doctor1", PASSWORD)                       # said in the output, but the account is made
    assert len(moves) == 2
    monkeypatch.setattr(storage.datafiles, "move", real)
    accounts.prepare()
    home = tmp_path / "doctors/doctor1/P002"
    assert len([f for f in home.rglob("*") if f.is_file()]) == 4 and not (tmp_path / "uploads/P002_Old-Person").exists()


def test_a_doctor_cannot_become_the_configured_admin(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path)
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "vfc.db")
    storage.init_db()
    accounts.create_user("doctor1", PASSWORD)
    storage.create({"name": "A B", "gender": "Other", "age": 30}, "doctor1")
    monkeypatch.setenv("VFC_ADMIN_USERNAME", "doctor1")
    monkeypatch.setenv("VFC_ADMIN_PASSWORD", "whatever-12345")
    with pytest.raises(SystemExit, match=re.escape("doctor1")):
        accounts.apply_credentials()


def test_an_earlier_admin_does_not_stay_open(client, monkeypatch):
    assert login(client, "admin", "admin").status_code == 200              # the laptop's first admin/admin
    monkeypatch.setenv("VFC_ADMIN_USERNAME", "boss")
    monkeypatch.setenv("VFC_ADMIN_PASSWORD", "boss-made-up-1")
    accounts.prepare()
    assert client.get("/api/me").status_code == 401
    assert login(client, "admin", "admin").status_code == 403
    assert login(client, "boss", "boss-made-up-1").json()["role"] == "admin"
