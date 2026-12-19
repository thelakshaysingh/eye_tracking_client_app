"""Tests for the headset upload route. Run from the project folder:   python3 -m pytest tests -q
(needs: pip install pytest httpx). They use a temporary database and folder, never data/.
"""
import gzip
import importlib
from contextlib import closing
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import storage  # noqa: E402
from conftest import doctor_sign_in  # noqa: E402
from relay import uploads  # noqa: E402
from relay.sample_trial import make_csv  # noqa: E402

TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    import storage
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path)
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "vfc.db")
    monkeypatch.setenv("VFC_UPLOAD_TOKEN", TOKEN)
    if "app" in sys.modules:
        app_module = importlib.reload(sys.modules["app"])
    else:
        app_module = importlib.import_module("app")
    c = TestClient(app_module.app)
    c.tmp = tmp_path
    return c


def post(c, csv_text, test_id="test01-lefteye-20261129-120000", trial=1, attempt=1, gz=True, headers=AUTH):
    body = csv_text.encode()
    return c.post(f"/api/tests/{test_id}/trials/{trial}?attempt={attempt}",
                  content=gzip.compress(body) if gz else body, headers=headers)


def rows(c):
    with closing(storage.get_connection()) as db:        # SQLite file or PostgreSQL (DATABASE_URL), as the server
        return [dict(r) for r in db.execute("SELECT * FROM trials")]


def test_health_needs_no_token(client):
    assert client.get("/api/health").json() == {"ok": True}


def test_ping_checks_the_token(client):
    assert client.get("/api/device/ping").status_code == 401
    assert client.get("/api/device/ping", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/api/device/ping", headers=AUTH).json()["ok"] is True


def test_gzip_upload_is_saved_and_counted(client):
    r = post(client, make_csv(rows=1000, bad_fraction=0.0))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body == {"uploadId": "test01-lefteye-20261129-120000-t01-a1", "samples": 1000, "validPercent": 100.0}
    saved = client.tmp / "uploads" / "test01-lefteye-20261129-120000" / "t01_a1.csv"
    assert saved.is_file()
    assert saved.read_text().count("\n") == 1001   # header + 1000 rows
    (row,) = rows(client)
    assert (row["samples"], row["eye_occluded"], row["trial"], row["attempt"]) == (1000, "right", 1, 1)


def test_valid_percent_counts_confident_rows(client):
    r = post(client, make_csv(rows=2000, bad_fraction=0.25, seed=3))
    assert r.status_code == 200
    assert 70 <= r.json()["validPercent"] <= 80


def test_plain_csv_is_accepted_and_stored_as_csv(client):
    r = post(client, make_csv(rows=50), gz=False)
    assert r.status_code == 200
    saved = client.tmp / "uploads" / "test01-lefteye-20261129-120000" / "t01_a1.csv"
    assert saved.read_bytes().startswith(b"t_ms,trial")


def test_the_27_protocol_columns_alone_are_enough(client):
    assert post(client, make_csv(rows=30, extras=False)).status_code == 200


def test_missing_or_wrong_token_is_refused(client):
    assert post(client, make_csv(rows=10), headers={}).status_code == 401
    r = post(client, make_csv(rows=10), headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401 and r.json()["code"] == "unauthorized"
    assert rows(client) == []


def test_bad_header_is_refused(client):
    text = make_csv(rows=10).replace("t_ms,trial", "time,trial", 1)
    r = post(client, text)
    assert r.status_code == 400 and r.json()["code"] == "invalid_message"


def test_wrong_trial_number_is_refused(client):
    r = post(client, make_csv(rows=10, trial=2), trial=1)
    assert r.status_code == 400 and "trial 2" in r.json()["message"]


def test_bad_ids_are_refused(client):
    assert post(client, make_csv(rows=10), test_id="has space").status_code == 400
    assert post(client, make_csv(rows=10), trial=0).status_code == 400
    assert post(client, make_csv(rows=10), trial=100).status_code == 400
    assert post(client, make_csv(rows=10), attempt=0).status_code == 400


def test_broken_data_is_refused(client):
    assert client.post("/api/tests/t1/trials/1", content=b"", headers=AUTH).status_code == 400
    assert client.post("/api/tests/t1/trials/1", content=b"\x1f\x8bnot really gzip", headers=AUTH).status_code == 400
    cut = gzip.compress(make_csv(rows=500).encode())[:-20]
    assert client.post("/api/tests/t1/trials/1", content=cut, headers=AUTH).status_code == 400
    short_row = make_csv(rows=5).rstrip("\n") + "\n1,2,3\n"
    assert post(client, short_row).status_code == 400
    assert post(client, make_csv(rows=5).split("\n")[0] + "\n").status_code == 400   # header only
    assert rows(client) == []


def test_too_large_is_refused(client, monkeypatch):
    monkeypatch.setattr(uploads, "MAX_BODY_BYTES", 1000)
    r = post(client, make_csv(rows=500), gz=False)
    assert r.status_code == 413
    monkeypatch.setattr(uploads, "MAX_BODY_BYTES", 10_000_000)
    monkeypatch.setattr(uploads, "MAX_CSV_BYTES", 1000)
    assert post(client, make_csv(rows=500)).status_code == 413   # small gzip that unpacks to a lot


def test_sending_a_trial_again_replaces_it(client):
    post(client, make_csv(rows=100, bad_fraction=0.0))
    r = post(client, make_csv(rows=300, bad_fraction=0.0))
    assert r.json()["samples"] == 300
    (row,) = rows(client)
    assert row["samples"] == 300
    post(client, make_csv(rows=100), attempt=2)
    assert len(rows(client)) == 2


def test_participant_and_device_headers_are_kept_only_if_well_formed(client):
    post(client, make_csv(rows=10), test_id="a1", headers={**AUTH, "X-Participant": "P001", "X-Device-Id": "quest-abc123"})
    post(client, make_csv(rows=10), test_id="a2", headers={**AUTH, "X-Participant": "bad name!", "X-Device-Id": "x"})
    by_test = {r["test_id"]: r for r in rows(client)}
    assert (by_test["a1"]["participant"], by_test["a1"]["device_id"]) == ("P001", "quest-abc123")
    assert (by_test["a2"]["participant"], by_test["a2"]["device_id"]) == (None, None)


def test_website_routes_need_sign_in(client):
    doctor_sign_in(client)
    storage.start_test("t9", "P001", "Quest", "dev-1", "left")       # the sample participant, given to doctor1
    client.cookies.clear()
    post(client, make_csv(rows=40), test_id="t9")
    assert client.get("/api/tests/t9/trials").status_code == 401
    assert client.get("/api/tests/t9/trials/1/file").status_code == 401
    assert client.get("/api/trials/recent").status_code == 401
    doctor_sign_in(client)
    listed = client.get("/api/tests/t9/trials").json()["trials"]
    assert [(t["trial"], t["samples"]) for t in listed] == [(1, 40)]
    assert client.get("/api/trials/recent").json()["trials"][0]["test_id"] == "t9"
    download = client.get("/api/tests/t9/trials/1/file")
    assert download.status_code == 200
    assert download.content.startswith(b"t_ms,trial")  # stored and served as plain CSV
    assert client.get("/api/tests/t9/trials/2/file").status_code == 404


def test_the_token_is_created_once_and_reused(tmp_path, monkeypatch):
    import storage
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path)
    monkeypatch.delenv("VFC_UPLOAD_TOKEN", raising=False)
    first = uploads.upload_token()
    assert len(first) >= 24
    assert uploads.upload_token() == first
    assert (tmp_path / "upload_token.txt").read_text().strip() == first


def test_a_repeat_keeps_the_file_name_and_the_earlier_recording(client):
    """The newest attempt has the plain name; the earlier ones move to replaced/, each row still at its own recording."""
    doctor_sign_in(client)
    pid, test_id = "P001", "P001-20261219-100000-abcd"
    storage.start_test(test_id, pid, "Quest", "dev-1", "left", plan=[
        {"trial": 1, "eye": "left", "test": 1, "kind": "smooth", "trajectoryId": "meta_smooth_1"}])
    sent = {n: make_csv(rows=20 + n, trial=1) for n in (1, 2, 3, 4)}
    for n in (1, 2, 4, 3):                                                  # attempt 3 arrives late
        assert post(client, sent[n], test_id, attempt=n).status_code == 200
    assert post(client, sent[2], test_id, attempt=2).status_code == 200     # sent again
    folder = client.tmp / "doctors/doctor1/P001/2026-12-19_10-00-00"
    assert (folder / "left_sm_1.csv").read_text() == sent[4]
    assert sorted(f.relative_to(folder).as_posix() for f in folder.rglob("*.csv")) == \
        ["left_sm_1.csv"] + [f"replaced/attempt_{n}/left_sm_1.csv" for n in (1, 2, 3)]
    assert sorted(f.name for f in client.tmp.rglob(".testid")) == [".testid"] and (folder / ".testid").is_file()
    for n, text in sent.items():
        got = client.get(f"/api/tests/{test_id}/trials/1/file?attempt={n}")
        assert got.text == text and 'filename="left_sm_1.csv"' in got.headers["content-disposition"]
    record = client.get(f"/api/tests/{test_id}/session").json()
    assert (record["tests"][0]["final"]["attempt"], record["tests"][0]["final"]["file"]) == (4, "left_sm_1.csv")
    received = [(e["attempt"], e.get("replacedAttempt")) for e in record["log"] if e["event"] == "file received"]
    assert received == [(1, None), (2, 1), (4, 2), (3, None), (2, None)]
