"""Participant reports: upload (PUT, body = file), view (GET), delete. Temporary folders only, never data/."""
import importlib
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

PDF = b"%PDF-1.4\n% made-up test report\n"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    import storage
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path)
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "vfc.db")
    monkeypatch.setattr(storage, "REPORTS", tmp_path / "reports")
    monkeypatch.setenv("VFC_UPLOAD_TOKEN", "test-token")
    app_module = importlib.reload(sys.modules["app"]) if "app" in sys.modules else importlib.import_module("app")
    with TestClient(app_module.app) as c:
        yield c


def new_participant(c):
    assert c.post("/api/login", json={"username": "admin", "password": "admin"}).status_code == 200
    return c.post("/api/participants", json={"name": "Report Person", "gender": "Other", "age": 40}).json()["participant"]["id"]


def test_reports_need_sign_in(client):
    assert client.put("/api/participants/P001/reports/a.pdf", content=PDF).status_code == 401
    assert client.get("/api/participants/P001/reports/a.pdf").status_code == 401
    assert client.delete("/api/participants/P001/reports/a.pdf").status_code == 401


def test_upload_view_delete(client):
    pid = new_participant(client)
    data = client.put(f"/api/participants/{pid}/reports/scan.pdf", content=PDF).json()
    assert data["error"] is None and [r["name"] for r in data["reports"]] == ["scan.pdf"]
    again = client.put(f"/api/participants/{pid}/reports/scan.pdf", content=PDF).json()      # never overwrites
    assert [r["name"] for r in again["reports"]] == ["scan.pdf", "scan (2).pdf"]
    got = client.get(f"/api/participants/{pid}/reports/scan.pdf")
    assert got.status_code == 200 and got.content == PDF
    left = client.delete(f"/api/participants/{pid}/reports/scan.pdf").json()["reports"]
    assert [r["name"] for r in left] == ["scan (2).pdf"]
    assert client.get(f"/api/participants/{pid}/reports/scan.pdf").status_code == 404
    assert client.get(f"/api/participants/{pid}/profile").status_code in (404, 405)   # sanity: no catch-all
    assert [r["name"] for r in client.get(f"/api/participants/{pid}").json()["reports"]] == ["scan (2).pdf"]


def test_bad_files_are_refused(client):
    pid = new_participant(client)
    assert client.put(f"/api/participants/{pid}/reports/notes.exe", content=b"x").json()["error"]
    assert client.put(f"/api/participants/{pid}/reports/empty.pdf", content=b"").json()["error"]
    assert client.put("/api/participants/P999999/reports/a.pdf", content=PDF).status_code == 404


def test_names_cannot_leave_the_participant_folder(client, tmp_path):
    pid = new_participant(client)
    client.put(f"/api/participants/{pid}/reports/..%2F..%2Fescape.pdf", content=PDF)
    assert not (tmp_path / "escape.pdf").exists()
    assert all("/" not in r["name"] for r in client.get(f"/api/participants/{pid}").json()["reports"])
