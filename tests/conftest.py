import pytest

import storage


@pytest.fixture(autouse=True)
def no_real_credentials(monkeypatch, tmp_path):
    """Tests sign in as admin/admin: never read the real credentials.json."""
    monkeypatch.setattr(storage, "CREDENTIALS_FILE", tmp_path / "no-credentials.json")


@pytest.fixture(autouse=True)
def empty_postgres():
    """With DATABASE_URL set (a throwaway test database only), every test starts from empty tables, as with SQLite."""
    import db
    if db.using_postgres():
        with db.PgConnection() as conn:
            conn.execute("DROP SCHEMA public CASCADE")
            conn.execute("CREATE SCHEMA public")
    yield
