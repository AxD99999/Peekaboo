"""The updater, tested with a fake internet: no real downloads."""

import hashlib
import io
import json
import urllib.error

import pytest

from peekaboo import updater

INSTALLER = b"MZ fake installer bytes" * 100
GOOD_HASH = hashlib.sha256(INSTALLER).hexdigest()
API = "https://api.github.com/repos/AxD99999/Peekaboo/releases/latest"
EXE_URL = "https://github.com/AxD99999/Peekaboo/releases/download/v0.3.0/peekaboo-setup.exe"
SUM_URL = EXE_URL + ".sha256"


def release(tag="v0.3.0", assets=None):
    if assets is None:
        assets = [
            {"name": "peekaboo-setup.exe", "browser_download_url": EXE_URL, "size": len(INSTALLER)},
            {"name": "peekaboo-setup.exe.sha256", "browser_download_url": SUM_URL, "size": 85},
        ]
    return json.dumps({"tag_name": tag, "assets": assets}).encode()


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


@pytest.fixture
def web(monkeypatch):
    pages = {}
    asked = []

    def fake_open(request, timeout=None):
        url = request.full_url
        asked.append(url)
        page = pages.get(url)
        if isinstance(page, Exception):
            raise page
        if page is None:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return FakeResponse(page)

    monkeypatch.setattr(updater._opener, "open", fake_open)
    return pages, asked


def test_versions():
    assert updater.parse_version("v0.2.1") == (0, 2, 1)
    assert updater.parse_version("0.10.0") == (0, 10, 0)
    assert updater.parse_version("latest") is None
    assert updater.is_newer("v0.10.0", "0.9.9")
    assert not updater.is_newer("v0.2.1", "0.2.1")
    assert not updater.is_newer("v0.2.0", "0.2.1")
    assert not updater.is_newer("nonsense", "0.2.1")


def test_finds_newer_release(web):
    pages, _ = web
    pages[API] = release()
    found = updater.check(current="0.2.1")
    assert found == updater.Update("0.3.0", EXE_URL, SUM_URL, len(INSTALLER))


def test_same_version_is_up_to_date(web):
    pages, _ = web
    pages[API] = release("v0.2.1")
    assert updater.check(current="0.2.1") is None


def test_private_repo_says_it_cant_reach(web):
    with pytest.raises(updater.UpdateError, match="Couldn't reach"):
        updater.check(current="0.2.1")


def test_offline(web):
    pages, _ = web
    pages[API] = urllib.error.URLError("no network")
    with pytest.raises(updater.UpdateError, match="internet"):
        updater.check(current="0.2.1")


def test_missing_checksum_file_is_refused(web):
    pages, _ = web
    pages[API] = release(assets=[{"name": "peekaboo-setup.exe", "browser_download_url": EXE_URL}])
    with pytest.raises(updater.UpdateError, match="missing"):
        updater.check(current="0.2.1")


def test_download_outside_github_is_refused(web):
    pages, _ = web
    pages[API] = release(assets=[
        {"name": "peekaboo-setup.exe", "browser_download_url": "https://evil.example/setup.exe"},
        {"name": "peekaboo-setup.exe.sha256", "browser_download_url": SUM_URL},
    ])
    with pytest.raises(updater.UpdateError, match="isn't on GitHub"):
        updater.check(current="0.2.1")


def test_allowed_addresses():
    assert updater._allowed(EXE_URL)
    assert updater._allowed("https://objects.githubusercontent.com/x")
    assert not updater._allowed("http://github.com/x")
    assert not updater._allowed("https://github.com.evil.example/x")
    assert not updater._allowed("https://user:pw@github.com/x")
    assert not updater._allowed("https://github.com:8443/x")


def test_redirect_away_from_github_is_refused():
    handler = updater._GitHubOnlyRedirects()
    with pytest.raises(updater.UpdateError):
        handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example/x")


def test_download_checks_the_hash(web, tmp_path):
    pages, _ = web
    pages[SUM_URL] = f"{GOOD_HASH}  peekaboo-setup.exe".encode()
    pages[EXE_URL] = INSTALLER
    found = updater.Update("0.3.0", EXE_URL, SUM_URL, len(INSTALLER))
    path = updater.download(found, tmp_path)
    assert path.read_bytes() == INSTALLER
    assert path.name == "peekaboo-setup-0.3.0.exe"


def test_wrong_hash_deletes_the_download(web, tmp_path):
    pages, _ = web
    pages[SUM_URL] = ("0" * 64).encode()
    pages[EXE_URL] = INSTALLER
    found = updater.Update("0.3.0", EXE_URL, SUM_URL, len(INSTALLER))
    dest = tmp_path / "updates"
    dest.mkdir()
    with pytest.raises(updater.UpdateError, match="didn't match"):
        updater.download(found, dest)
    assert list(dest.iterdir()) == []


def test_unreadable_checksum_file(web, tmp_path):
    pages, _ = web
    pages[SUM_URL] = b"not a hash"
    pages[EXE_URL] = INSTALLER
    with pytest.raises(updater.UpdateError, match="unreadable"):
        updater.download(updater.Update("0.3.0", EXE_URL, SUM_URL, 0), tmp_path)


def test_installer_runs_quietly_and_restarts_peekaboo(tmp_path):
    cmd = updater.installer_command(tmp_path / "peekaboo-setup-0.3.0.exe")
    assert cmd[1:] == ["/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/STARTAFTER=1"]
