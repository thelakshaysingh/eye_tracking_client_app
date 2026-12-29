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


def console_test(client, test_id="P001-20261219-100000-abcd"):
    doctor_sign_in(client)
    storage.start_test(test_id, "P001", "Quest", "dev-1", "left", plan=[
        {"trial": 1, "eye": "left", "test": 1, "kind": "smooth", "trajectoryId": "meta_smooth_1"}])
    return test_id, client.tmp / "doctors/doctor1/P001/2026-12-19_10-00-00"


def test_a_repeat_overwrites_the_earlier_recording(client):
    test_id, folder = console_test(client)
    sent = {n: make_csv(rows=20 + n, trial=1) for n in (1, 2, 3, 4)}
    for n in (1, 2, 4, 3):                                                  # attempt 3 arrives late: not kept, but the headset is told ok
        assert post(client, sent[n], test_id, attempt=n).json()["samples"] == 20 + n
    assert post(client, sent[4], test_id, attempt=4).status_code == 200     # sent again
    assert [f.name for f in folder.rglob("*.csv")] == ["left_sm_1.csv"] and (folder / "left_sm_1.csv").read_text() == sent[4]
    assert [(r["attempt"], r["samples"]) for r in rows(client)] == [(4, 24)]
    assert client.get(f"/api/tests/{test_id}/trials/1/file?attempt=4").text == sent[4]
    assert client.get(f"/api/tests/{test_id}/trials/1/file?attempt=1").status_code == 404
    log = [(e["event"], e["attempt"], e.get("replacedAttempt") or e.get("newerAttempt"), e["samples"])
           for e in client.get(f"/api/tests/{test_id}/session").json()["log"] if e["event"].startswith("file ")]
    assert log == [("file received", 1, None, 21), ("file received", 2, 1, 22), ("file received", 4, 2, 24),
                   ("file not kept", 3, 4, 23), ("file received", 4, None, 24)]


def test_a_bad_repeat_leaves_the_earlier_recording(client):
    test_id, folder = console_test(client)
    good = make_csv(rows=20, trial=1)
    assert post(client, good, test_id).status_code == 200
    assert post(client, "not,a,recording\n1,2,3\n", test_id, attempt=2).status_code == 400
    assert (folder / "left_sm_1.csv").read_text() == good and [r["attempt"] for r in rows(client)] == [1]


def model_rows(client):
    """The model's file for console_test(): [[x, y], ...] as text."""
    text = (client.tmp / "model_input/doctor1/P001/2026-12-19_10-00-00/left_sm_1.csv").read_text().splitlines()
    assert text[0] == "x,y"
    return [line.split(",") for line in text[1:]]


def edit(text, row, **values):
    """A recording with some values of one row (0 = the first) changed."""
    lines = [line.split(",") for line in text.splitlines()]
    for name, value in values.items():
        lines[row + 1][lines[0].index(name)] = value
    return "\n".join(",".join(line) for line in lines) + "\n"


def test_the_model_gets_the_gaze_of_the_tested_eye_on_the_screen(client):
    test_id, folder = console_test(client)
    sent = edit(make_csv(rows=1200, bad_fraction=0.0), 500, gaze_dir_head_l_x="0.01892", gaze_dir_head_l_y="-0.031716",
                gaze_dir_head_l_z="0.999318", gaze_dir_head_r_x="0.5")
    assert post(client, sent, test_id).status_code == 200
    made = model_rows(client)
    assert len(made) == 1200 and all(len(r) == 2 and all(r) for r in made)
    assert made[500] == ["2.2719", "-3.8085"]                               # 120 * x / z, 120 * y / z, of the left eye
    assert (folder / "left_sm_1.csv").read_text() == sent                   # the recording itself is untouched


def test_lost_gaze_and_missing_rows_keep_their_place_in_the_model_file(client):
    test_id, _ = console_test(client)
    lines = edit(edit(make_csv(rows=100, bad_fraction=0.0), 10, conf_l="0"), 60, gaze_dir_head_l_x="0", gaze_dir_head_l_y="0.1",
                 gaze_dir_head_l_z="1").splitlines()
    del lines[31:41]                                                        # rows 30-39 were never recorded
    assert post(client, "\n".join(lines) + "\n", test_id).json()["samples"] == 90
    made = model_rows(client)
    assert len(made) == 100 and made[60] == ["0.0000", "12.0000"]
    assert [k for k, r in enumerate(made) if r == ["", ""]] == [10, *range(30, 40)]


def test_a_repeat_replaces_the_model_file_and_a_failure_never_costs_the_recording(client):
    test_id, folder = console_test(client)
    for n, count in ((1, 30), (2, 40)):
        assert post(client, make_csv(rows=count), test_id, attempt=n).status_code == 200
        assert len(model_rows(client)) == count
    no_head_columns = make_csv(rows=50, extras=False)
    assert post(client, no_head_columns, test_id, attempt=3).status_code == 200
    assert (folder / "left_sm_1.csv").read_text() == no_head_columns
    assert not list((client.tmp / "model_input").rglob("*.*"))              # not the file of attempt 2


def test_recordings_without_a_participant_get_no_model_file(client):
    assert post(client, make_csv(rows=20)).status_code == 200
    assert not (client.tmp / "model_input").exists()


def old_names(client, test_id, folder, names):
    """Recordings as the server saved them before: {attempt: file name}."""
    for n, name in names.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(make_csv(rows=20 + n, trial=1))
        with closing(storage.get_connection()) as conn:
            conn.execute("INSERT INTO trials (test_id, trial, attempt, eye_occluded, samples, valid_percent, bytes, path, received_at)"
                         " VALUES (?, 1, ?, 'right', ?, 90, 1, ?, '2026-12-19T10:00:00')",
                         (test_id, n, 20 + n, path.relative_to(client.tmp).as_posix()))
            conn.commit()
    (folder / ".testid").write_text(test_id + "\n")


def test_a_repeat_clears_files_with_the_old_names(client):
    test_id, folder = console_test(client)
    old_names(client, test_id, folder, {1: "replaced/attempt_1/left_sm_1.csv", 2: "left_sm_1_a2.csv", 3: "left_sm_1.csv"})
    assert post(client, make_csv(rows=50, trial=1), test_id, attempt=4).status_code == 200
    assert sorted(f.name for f in folder.rglob("*")) == [".testid", "left_sm_1.csv", "session.json"]
    assert [(r["attempt"], r["samples"]) for r in rows(client)] == [(4, 50)]


def test_the_clean_up_tool_shows_first_and_then_keeps_the_newest(client, capsys):
    from tools import discard_old_attempts as tool
    test_id, folder = console_test(client)
    old_names(client, test_id, folder, {1: "left_sm_1.csv", 2: "left_sm_1_a2.csv"})
    newest = (folder / "left_sm_1_a2.csv").read_text()
    storage.close_segment(test_id, 1, "ended")
    before = sorted(f.name for f in folder.iterdir())
    tool.main(apply=False)
    assert "1 file(s) to delete, 1 to rename" in capsys.readouterr().out and sorted(f.name for f in folder.iterdir()) == before
    tool.main(apply=True)
    assert [f.name for f in folder.glob("*.csv")] == ["left_sm_1.csv"] and (folder / "left_sm_1.csv").read_text() == newest
    assert client.get(f"/api/tests/{test_id}/trials/1/file?attempt=2").text == newest and len(rows(client)) == 1
    tool.main(apply=True)
    assert "0 file(s) deleted, 0 renamed" in capsys.readouterr().out
