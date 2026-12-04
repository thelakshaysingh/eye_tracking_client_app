import pytest

import storage


@pytest.fixture(autouse=True)
def no_real_credentials(monkeypatch, tmp_path):
    """Tests sign in as admin/admin: never read the real credentials.json."""
    monkeypatch.setattr(storage, "CREDENTIALS_FILE", tmp_path / "no-credentials.json")
