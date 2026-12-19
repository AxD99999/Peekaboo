"""Check for a newer peekaboo and install it, only when the person clicks.

Nothing here runs by itself: the tray's "Check for updates…" item calls ``check``, asks the
person, and only then calls ``download`` and ``launch_installer``.

Where updates come from: the latest published GitHub release of ``UPDATE_REPO``, read
without any sign-in (peekaboo carries no GitHub token). Each release holds two files that
GitHub Actions attaches: ``peekaboo-setup.exe`` and ``peekaboo-setup.exe.sha256``. The
installer is only run if its SHA-256 matches. All downloads are https, and redirects may
only go to GitHub's own hosts.

While the repository is private, GitHub answers "not found" to anyone who isn't signed in,
so the check says it couldn't reach the update page and nothing else happens.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__
from . import settings as st

UPDATE_REPO = "AxD99999/Peekaboo"
INSTALLER_NAME = "peekaboo-setup.exe"
CHECKSUM_NAME = "peekaboo-setup.exe.sha256"
ALLOWED_HOSTS = {
    "api.github.com",
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
}
TIMEOUT_SECONDS = 20
MAX_INFO_BYTES = 1024 * 1024
MAX_CHECKSUM_BYTES = 4096
MAX_INSTALLER_BYTES = 300 * 1024 * 1024
USER_AGENT = f"peekaboo-updater/{__version__}"

_VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_SHA256 = re.compile(r"\b([0-9a-fA-F]{64})\b")


class UpdateError(Exception):
    """Something went wrong. ``str(error)`` is a plain message for the person."""


@dataclass(frozen=True)
class Update:
    version: str
    installer_url: str
    checksum_url: str
    size: int


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = _VERSION.match((text or "").strip())
    return tuple(int(part) for part in match.groups()) if match else None  # type: ignore[return-value]


def is_newer(latest: str, current: str = __version__) -> bool:
    new, old = parse_version(latest), parse_version(current)
    return new is not None and old is not None and new > old


def _allowed(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.hostname in ALLOWED_HOSTS
        and parts.port is None
        and not parts.username
        and not parts.password
    )


class _GitHubOnlyRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _allowed(newurl):
            raise UpdateError("The download tried to go somewhere other than GitHub, so peekaboo stopped.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_GitHubOnlyRedirects())


def _open(url: str, accept: str):
    if not _allowed(url):
        raise UpdateError("The update address isn't on GitHub, so peekaboo stopped.")
    request = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": USER_AGENT})
    return _opener.open(request, timeout=TIMEOUT_SECONDS)


def _read_small(url: str, accept: str, limit: int) -> bytes:
    with _open(url, accept) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise UpdateError("The update information was bigger than expected, so peekaboo stopped.")
    return data


def check(repo: str = UPDATE_REPO, current: str = __version__) -> Update | None:
    """The newer release, or None if this is the newest. Raises UpdateError."""
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    try:
        data = json.loads(_read_small(url, "application/vnd.github+json", MAX_INFO_BYTES))
    except UpdateError:
        raise
    except urllib.error.HTTPError as exc:
        st.log(f"update check: HTTP {exc.code}")
        if exc.code == 404:
            raise UpdateError(
                "Couldn't reach peekaboo's update page. There may be no release yet, or "
                "the page isn't public."
            ) from exc
        raise UpdateError("GitHub didn't answer the update check. Try again later.") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        st.log(f"update check failed: {exc!r}")
        raise UpdateError("Couldn't check for updates. Is the internet connected?") from exc

    tag = str(data.get("tag_name") or "") if isinstance(data, dict) else ""
    if parse_version(tag) is None:
        st.log(f"update check: release tag {tag!r} isn't a version")
        raise UpdateError("The latest release has no version number peekaboo understands.")
    if not is_newer(tag, current):
        return None

    assets = {
        str(a.get("name")): a for a in data.get("assets") or [] if isinstance(a, dict)
    }
    installer, checksum = assets.get(INSTALLER_NAME), assets.get(CHECKSUM_NAME)
    if not installer or not checksum:
        raise UpdateError(
            f"peekaboo {tag.lstrip('v')} is out, but its installer or checksum file is missing."
        )
    installer_url = str(installer.get("browser_download_url") or "")
    checksum_url = str(checksum.get("browser_download_url") or "")
    if not _allowed(installer_url) or not _allowed(checksum_url):
        raise UpdateError("The update's download address isn't on GitHub, so peekaboo stopped.")
    try:
        size = int(installer.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return Update(tag.lstrip("v"), installer_url, checksum_url, size)


def expected_sha256(text: str) -> str:
    """The SHA-256 from a ``.sha256`` file ("<hash>" or "<hash>  peekaboo-setup.exe")."""
    match = _SHA256.search(text or "")
    if not match:
        raise UpdateError("The update's checksum file is unreadable, so peekaboo stopped.")
    return match.group(1).lower()


def updates_dir() -> Path:
    path = st.data_dir() / "updates"
    path.mkdir(parents=True, exist_ok=True)
    return path


def download(update: Update, dest_dir: Path | None = None) -> Path:
    """Download the installer and check its SHA-256. Returns its path. Raises UpdateError."""
    dest_dir = dest_dir or updates_dir()
    target = dest_dir / f"peekaboo-setup-{update.version}.exe"
    partial = target.with_suffix(".part")
    try:
        want = expected_sha256(
            _read_small(update.checksum_url, "application/octet-stream", MAX_CHECKSUM_BYTES)
            .decode("ascii", "replace")
        )
        digest = hashlib.sha256()
        total = 0
        with _open(update.installer_url, "application/octet-stream") as response, \
                partial.open("wb") as fh:
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_INSTALLER_BYTES:
                    raise UpdateError("The installer was far bigger than expected, so peekaboo stopped.")
                digest.update(chunk)
                fh.write(chunk)
    except UpdateError:
        partial.unlink(missing_ok=True)
        raise
    except (urllib.error.URLError, OSError) as exc:
        partial.unlink(missing_ok=True)
        st.log(f"update download failed: {exc!r}")
        raise UpdateError("The download didn't finish. Try again later.") from exc

    if digest.hexdigest() != want:
        partial.unlink(missing_ok=True)
        st.log(f"update checksum mismatch: got {digest.hexdigest()}, wanted {want}")
        raise UpdateError("The downloaded installer didn't match its checksum, so peekaboo deleted it.")
    os.replace(partial, target)
    st.log(f"update {update.version} downloaded and checked ({total} bytes)")
    return target


def installer_command(path: Path) -> list[str]:
    """Run the installer with a progress window only; /STARTAFTER=1 starts peekaboo again."""
    return [str(path), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/STARTAFTER=1"]


def launch_installer(path: Path) -> None:
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    subprocess.Popen(installer_command(path), close_fds=True, creationflags=flags)
    st.log(f"update installer started: {path.name}")


def remove_old_downloads(keep: Path | None = None) -> None:
    """Delete installers left over from earlier updates."""
    try:
        for old in updates_dir().glob("peekaboo-setup-*"):
            if keep is None or old != keep:
                old.unlink(missing_ok=True)
    except OSError as exc:
        st.log(f"couldn't tidy old updates: {exc!r}")
