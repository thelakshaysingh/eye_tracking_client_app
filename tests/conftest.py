import pytest

import accounts
import storage

DOCTOR, PASSWORD = "doctor1", "made-up-pass-1"


def doctor_sign_in(c, username=DOCTOR):
    """Sign in as a doctor, created on first use (what the admin console does)."""
    accounts.create_user(username, PASSWORD, name=f"Dr {username}")          # False when it is already there
    reply = c.post("/api/login", json={"username": username, "password": PASSWORD, "takeover": True})
    assert reply.status_code == 200, reply.text


@pytest.fixture(autouse=True)
def no_real_credentials(monkeypatch, tmp_path):
    """The admin in the tests is admin/admin: never read the real credentials.json."""
    accounts._seen.clear()
    accounts._wrong.clear()
    monkeypatch.setattr(accounts, "CREDENTIALS_FILE", tmp_path / "no-credentials.json")


@pytest.fixture(autouse=True)
def empty_postgres():
    """With DATABASE_URL set (a throwaway test database only), every test starts from empty tables, as with SQLite."""
    import db
    if db.using_postgres():
        with db.PgConnection() as conn:
            conn.execute("DROP SCHEMA public CASCADE")
            conn.execute("CREATE SCHEMA public")
    yield
