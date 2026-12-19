"""The Cloudflare layer (src/cloud_mirror.py), run in plain Python: the Durable Object's SQL storage is played by an
sqlite3 database, and "Cloudflare unloads the object" by a fresh, empty data folder restored from that storage.
Made-up data only; temporary folders only, never data/.
"""
import gzip
import importlib
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy" / "cloudflare" / "src"))      # cloud_mirror, d1_copy
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))                                        # first: the originals, not src/'s generated copies

import datafiles  # noqa: E402
from conftest import doctor_sign_in  # noqa: E402
from cloud_mirror import Mirror  # noqa: E402
from relay.sample_trial import make_csv  # noqa: E402

PDF = b"%PDF-1.4\n% made-up report\n" + b"x" * 5000
TOKEN = "cloud-test-token"


class FakeDoStorage:
    """ctx.storage.sql stand-in: (query, *args) -> list of dict rows, like cloud_mirror.DoSql."""

    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False)   # FastAPI runs plain routes in a thread
        self.db.row_factory = sqlite3.Row

    def __call__(self, query, *args):
        rows = [dict(r) for r in self.db.execute(query, args).fetchall()]
        self.db.commit()
        return rows


@pytest.fixture()
def do_storage(tmp_path):
    return FakeDoStorage(tmp_path / "durable-object.sqlite")


def boot(folder: Path, do_storage, monkeypatch, keep_in_memory=1024):
    """What VfcServer.start() does: restore the folder, register the mirror, import the server on it."""
    import storage
    mirror = Mirror(do_storage, folder, keep_in_memory=keep_in_memory)
    mirror.restore()
    datafiles.use(mirror)
    monkeypatch.setattr(storage, "DATA_DIR", folder)
    monkeypatch.setattr(storage, "DB_PATH", folder / "vfc.db")
    monkeypatch.setenv("VFC_UPLOAD_TOKEN", TOKEN)
    monkeypatch.setenv("VFC_UTC_OFFSET_MIN", "330")
    app_module = importlib.reload(sys.modules["app"]) if "app" in sys.modules else importlib.import_module("app")
    mirror.sync()
    return TestClient(app_module.app, base_url="https://testserver"), mirror


@pytest.fixture(autouse=True)
def forget_mirror():
    yield
    datafiles.use(None)


def test_files_survive_a_restart_and_big_ones_leave_memory(tmp_path, do_storage):
    a = tmp_path / "a"
    (a / "uploads" / "P001_X").mkdir(parents=True)
    (a / "vfc.db").write_bytes(b"db" * 4000)                       # big, but the database always stays in memory
    (a / "uploads" / "P001_X" / "left_t01.csv").write_bytes(b"t_ms\n" + b"1\n" * 3000)
    (a / "uploads" / "P001_X" / "session.json").write_text('{"ok": 1}')
    m = Mirror(do_storage, a, keep_in_memory=1024)
    assert m.sync() == 3
    assert (a / "uploads" / "P001_X" / "left_t01.csv").stat().st_size == 0          # emptied in memory
    assert m.read(a / "uploads" / "P001_X" / "left_t01.csv").startswith(b"t_ms\n1\n")
    assert m.size(a / "uploads" / "P001_X" / "left_t01.csv") == 5 + 6000
    assert m.sync() == 0                                                            # nothing changed

    b = tmp_path / "b"                                                              # Cloudflare unloaded the object
    m2 = Mirror(do_storage, b, keep_in_memory=1024)
    assert m2.restore() == 3
    assert (b / "vfc.db").read_bytes() == b"db" * 4000
    assert (b / "uploads" / "P001_X" / "session.json").read_text() == '{"ok": 1}'
    datafiles.use(m2)
    assert datafiles.read_bytes(b / "uploads" / "P001_X" / "left_t01.csv") == b"t_ms\n" + b"1\n" * 3000
    assert datafiles.size(b / "uploads" / "P001_X" / "left_t01.csv") == 6005

    (b / "uploads" / "P001_X" / "session.json").write_text('{"ok": 2}')            # changed, same size
    (b / "vfc.db").unlink()
    assert m2.sync() == 2
    m3 = Mirror(do_storage, tmp_path / "c")
    m3.restore()
    assert (tmp_path / "c" / "uploads" / "P001_X" / "session.json").read_text() == '{"ok": 2}'
    assert not (tmp_path / "c" / "vfc.db").exists()


def test_old_recordings_move_to_the_doctors_folder_without_losing_bytes(tmp_path, do_storage, monkeypatch):
    """Cloudflare holds big files only in storage: the one-time move to doctor1 must take the stored bytes along."""
    import accounts
    import storage
    a, big = tmp_path / "a", b"t_ms\n" + b"1\n" * 3000
    old = a / "uploads" / "P001_Some-Name" / "2026-12-02_10-00-00"
    (a / "reports" / "P001").mkdir(parents=True)
    old.mkdir(parents=True)
    (old / "left_t01.csv").write_bytes(big)
    (old / "session.json").write_text("{}")
    (a / "reports" / "P001" / "scan.pdf").write_bytes(PDF)
    Mirror(do_storage, a, keep_in_memory=1024).sync()

    _, mirror = boot(tmp_path / "b", do_storage, monkeypatch, keep_in_memory=1024)
    accounts.create_user("doctor1", "made-up-pass-1")
    home = storage.DATA_DIR / "doctors" / "doctor1" / "P001"
    assert datafiles.read_bytes(home / "2026-12-02_10-00-00" / "left_t01.csv") == big
    mirror.sync()
    mirror.sync()
    m = Mirror(do_storage, tmp_path / "c", keep_in_memory=1024)                     # loaded again by Cloudflare
    m.restore()
    home = tmp_path / "c" / "doctors" / "doctor1" / "P001"
    assert m.read(home / "2026-12-02_10-00-00" / "left_t01.csv") == big and m.read(home / "reports" / "scan.pdf") == PDF
    assert not [r for r in do_storage("SELECT path FROM vfc_files") if r["path"].startswith(("uploads/", "reports/"))]


def test_files_bigger_than_one_storage_row(tmp_path, do_storage, monkeypatch):
    import cloud_mirror
    monkeypatch.setattr(cloud_mirror, "CHUNK", 1000)
    a = tmp_path / "a"
    (a / "reports" / "P001").mkdir(parents=True)
    data = bytes(range(256)) * 20                                                    # 5120 bytes -> 6 pieces
    (a / "reports" / "P001" / "scan.pdf").write_bytes(data)
    Mirror(do_storage, a, keep_in_memory=100).sync()
    assert len(do_storage("SELECT part FROM vfc_file_parts")) == 6
    m = Mirror(do_storage, tmp_path / "b", keep_in_memory=100)
    m.restore()
    assert m.read(tmp_path / "b" / "reports" / "P001" / "scan.pdf") == data


def test_the_whole_server_keeps_its_data_when_cloudflare_restarts_it(tmp_path, do_storage, monkeypatch):
    c, mirror = boot(tmp_path / "first", do_storage, monkeypatch)
    import storage
    doctor_sign_in(c)
    cookie = c.cookies.get("session")
    pid = c.post("/api/participants", json={"name": "Cloud Person", "gender": "Other", "age": 41}).json()["participant"]["id"]
    assert c.put(f"/api/participants/{pid}/reports/scan.pdf", content=PDF).json()["error"] is None
    storage.start_test("cloud-t1", pid, "Quest", "dev-1", "left")
    csv_text = make_csv(rows=200)
    r = c.post("/api/tests/cloud-t1/trials/1?attempt=1", content=gzip.compress(csv_text.encode()),
               headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200, r.text
    mirror.sync()                                                                    # what VfcServer.fetch does

    c2, mirror2 = boot(tmp_path / "second", do_storage, monkeypatch)                # a fresh, empty data folder
    c2.cookies.set("session", cookie)                                                # still signed in
    assert c2.get("/api/me").json()["user"] == "doctor1"
    profile = c2.get(f"/api/participants/{pid}").json()
    assert profile["participant"]["name"] == "Cloud Person"
    assert [(x["name"], x["bytes"]) for x in profile["reports"]] == [("scan.pdf", len(PDF))]
    assert c2.get(f"/api/participants/{pid}/reports/scan.pdf").content == PDF
    stub = next((tmp_path / "second" / "doctors").rglob("scan.pdf"))
    assert stub.stat().st_size == 0                                                  # the PDF is not held in memory
    download = c2.get("/api/tests/cloud-t1/trials/1/file")
    assert download.status_code == 200 and download.content == csv_text.encode()
    assert c2.delete(f"/api/participants/{pid}/reports/scan.pdf").json()["reports"] == []
    mirror2.sync()
    assert do_storage("SELECT path FROM vfc_files WHERE path LIKE '%/reports/%'") == []


def test_times_are_lab_time_on_cloudflare(monkeypatch):
    import storage
    from datetime import datetime, timedelta, timezone
    monkeypatch.setenv("VFC_UTC_OFFSET_MIN", "330")
    india = (datetime.now(timezone.utc) + timedelta(minutes=330)).replace(tzinfo=None)
    assert abs((storage.local_now() - india).total_seconds()) < 5
