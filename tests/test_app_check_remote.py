import pytest

pytest.importorskip("peekaboo.remote_server")

from peekaboo.app import main  # noqa: E402


def test_check_remote(tmp_path):
    out = tmp_path / "check.txt"
    code = main(["--check-remote", str(out)])
    text = out.read_text(encoding="utf-8")
    assert code == 0, text
    assert text.splitlines()[0] == "ok", text


def test_check_remote_needs_a_file():
    assert main(["--check-remote"]) == 2
