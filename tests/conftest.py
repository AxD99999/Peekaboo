import pytest


@pytest.fixture(autouse=True)
def peekaboo_home(tmp_path, monkeypatch):
    home = tmp_path / "peekaboo-home"
    monkeypatch.setenv("PEEKABOO_HOME", str(home))
    return home
