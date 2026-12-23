"""May this remote look happen? Checks for screenshots asked for by Claude in the cloud.

Every check reads settings fresh, so a change in the tray menu counts at once. Each
refusal is a short message written for Claude to pass on to the user.

Also keeps ``remote_looks.json``, the list of recent remote looks shown in the tray menu.

About the visitor address: Tailscale Funnel's proxy sets ``X-Forwarded-For`` to the real
visitor address (one value; it replaces whatever the visitor sent) and adds
``Tailscale-Funnel-Request: ?1`` to requests that came in through Funnel. We read the
*last* entry: with Funnel that is the only one, and a proxy that appends instead of
replacing puts the address it saw last, so a visitor can't choose it. A request with no
usable address is refused (everything from Claude's servers comes through Funnel).
"""

from __future__ import annotations

import ipaddress
import threading
import time
from collections.abc import Mapping
from typing import Any

from . import settings as st
from . import winapi

ANTHROPIC_NETWORKS = ["160.79.104.0/21"]
_NETWORKS = [ipaddress.ip_network(n) for n in ANTHROPIC_NETWORKS]

LOOKS_FILE = "remote_looks.json"
LOOKS_KEPT = 50
RATE_WINDOW_SECONDS = 60.0
UNKNOWN_IP_LOG_SECONDS = 60.0

REMOTE_OFF_MESSAGE = (
    "Remote screen sharing is turned off on the user's PC, so no screenshot was taken. "
    "Tell the user they can turn it on from the peekaboo icon by the clock."
)
PAUSED_MESSAGE = (
    "Screen sharing is paused by the user, so no screenshot was taken. Tell the user you "
    "can't see their screen right now. They can turn it back on from the peekaboo icon by "
    "the clock, or with their pause shortcut."
)
NOT_RUNNING_MESSAGE = (
    "peekaboo isn't running properly on the user's PC, so no screenshot was taken. Tell "
    "the user to start peekaboo on their PC (it shows an eye icon by the clock), then ask again."
)
LOCKED_MESSAGE = (
    "The user's PC is locked, so no screenshot was taken. Tell the user remote looks only "
    "work while their PC is unlocked."
)
IDLE_MESSAGE = (
    "Nobody has used the user's PC in the last {minutes}, so no screenshot was taken "
    "(remote looks only work while the user is at their PC). Tell the user you can look "
    "once they're back at their PC."
)
NOT_ANTHROPIC_MESSAGE = "This request didn't come from Claude's servers, so it was refused."
RATE_LIMIT_MESSAGE = "Too many screenshots in the last minute; try again in a minute."

_lock = threading.Lock()
_last_unknown_log = 0.0
# Times of looks that passed check_remote_look but aren't in remote_looks.json yet. Each
# counts toward the rate limit until record_remote_look fills it in, or for 60 s, so two
# looks asked for at the same moment can't both slip under the limit.
_reservations: list[float] = []


# --- visitor address ------------------------------------------------------------------


def _header(headers: Mapping[str, str], name: str) -> str | None:
    """Case-insensitive header lookup that works for dicts and starlette Headers."""
    wanted = name.lower()
    try:
        for key in headers.keys():
            if isinstance(key, str) and key.lower() == wanted:
                value = headers[key]
                return value if isinstance(value, str) else None
    except Exception:
        return None
    return None


def _parse_ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    text = text.strip().strip('"').strip()
    if not text:
        return None
    if text.startswith("["):  # "[2001:db8::1]" or "[2001:db8::1]:443"
        end = text.find("]")
        if end == -1:
            return None
        text = text[1:end]
    elif text.count(":") == 1 and "." in text:  # "1.2.3.4:5678"
        text = text.split(":", 1)[0]
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def client_ip_from_headers(headers: Mapping[str, str]) -> str | None:
    """Last address in X-Forwarded-For (Tailscale Funnel sets it), else None."""
    value = _header(headers, "x-forwarded-for")
    if not value:
        return None
    ip = _parse_ip(value.rsplit(",", 1)[-1])
    return str(ip) if ip is not None else None


def is_funnel_request(headers: Mapping[str, str]) -> bool:
    """True if Tailscale Funnel marked this request as coming from the public internet."""
    return (_header(headers, "tailscale-funnel-request") or "").strip() == "?1"


def ip_allowed(ip: str | None) -> bool:
    """True only if ip is inside ANTHROPIC_NETWORKS. None (address unknown) is refused, logged."""
    global _last_unknown_log
    if ip is None:
        now = time.time()
        with _lock:
            should_log = now - _last_unknown_log >= UNKNOWN_IP_LOG_SECONDS
            if should_log:
                _last_unknown_log = now
        if should_log:
            st.log("remote: client address unknown (no X-Forwarded-For), refusing it")
        return False
    parsed = _parse_ip(ip) if isinstance(ip, str) else None
    if parsed is None:
        return False
    return any(parsed in net for net in _NETWORKS)


# --- the checks -----------------------------------------------------------------------


def _minutes(n: int) -> str:
    return "minute" if n == 1 else f"{n} minutes"


def check_remote_look(client_ip: str | None, now: float | None = None) -> str | None:
    """None if the remote look may happen; otherwise a short message for Claude saying why not."""
    now = time.time() if now is None else now
    settings = st.load_settings()
    if not settings["remote_enabled"]:
        return _refuse("remote access off", REMOTE_OFF_MESSAGE)
    if settings["paused"]:
        return _refuse("paused", PAUSED_MESSAGE)
    if not st.tray_is_running():
        return _refuse("tray app not running", NOT_RUNNING_MESSAGE)
    away_ok = settings["remote_when_away"]
    locked = winapi.is_workstation_locked()
    # Nobody may be there to notice, so while away "can't tell" counts as locked too.
    if locked is True or (away_ok and locked is None):
        return _refuse("PC locked", LOCKED_MESSAGE)
    idle_minutes = int(settings["remote_idle_minutes"])
    idle = winapi.seconds_since_last_input()
    if not away_ok and idle is not None and idle > idle_minutes * 60:
        return _refuse(
            f"PC idle for {int(idle)} s", IDLE_MESSAGE.format(minutes=_minutes(idle_minutes))
        )
    if not ip_allowed(client_ip):
        return _refuse(f"address {client_ip} is not Anthropic's", NOT_ANTHROPIC_MESSAGE)
    limit = int(settings["remote_max_looks_per_minute"])
    with _lock:
        _drop_old_reservations(time.time())
        recent = [t for t in _look_times() if now - RATE_WINDOW_SECONDS < t <= now]
        # A reservation from another thread may be a hair newer than our ``now``: count it.
        reserved = [t for t in _reservations if now - RATE_WINDOW_SECONDS < t]
        allowed = len(recent) + len(reserved) < limit
        if allowed:
            _reservations.append(now)  # claim the slot before letting go of the lock
    if not allowed:
        return _refuse(f"rate limit ({limit} a minute)", RATE_LIMIT_MESSAGE)
    return None


def _drop_old_reservations(now: float) -> None:
    """Forget reservations older than the rate window. Call with _lock held."""
    _reservations[:] = [t for t in _reservations if now - RATE_WINDOW_SECONDS < t]


def _refuse(reason: str, message: str) -> str:
    st.log(f"remote look refused: {reason}")
    return message


# --- the look log ---------------------------------------------------------------------


def _read_looks() -> list[dict[str, Any]]:
    data = st._read_json(st.data_dir() / LOOKS_FILE, [])
    if not isinstance(data, list):
        return []
    looks = []
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            item = dict(item)
            item["time"] = float(item.get("time"))
        except (TypeError, ValueError):
            continue
        looks.append(item)
    return looks


def _look_times() -> list[float]:
    return [look["time"] for look in _read_looks()]


def record_remote_look(monitors: int, client: str = "Claude") -> None:
    """Append {"time", "monitors" (pictures sent), "client"} to remote_looks.json (keep the last 50)."""
    entry = {"time": time.time(), "monitors": int(monitors), "client": str(client)}
    with _lock:
        if _reservations:  # this look's slot is now in the file instead
            _reservations.pop(0)
        looks = _read_looks()
        looks.append(entry)
        try:
            st.write_json_atomic(st.data_dir() / LOOKS_FILE, looks[-LOOKS_KEPT:])
        except OSError as exc:
            st.log(f"could not save remote look: {exc}")
    st.log(f"remote look: {int(monitors)} picture(s)")


def recent_remote_looks(limit: int = 20) -> list[dict[str, Any]]:
    """The most recent remote looks, newest first."""
    with _lock:
        looks = _read_looks()
    # The file is kept oldest first; reverse it, then sort stably by time, so two looks with
    # the same timestamp (Windows' clock can tick coarsely) still come out newest first.
    looks.reverse()
    looks.sort(key=lambda look: look["time"], reverse=True)
    return looks[: max(0, limit)]


def last_remote_look_time() -> float:
    """Time of the most recent remote look, or 0.0 if there was none."""
    with _lock:
        times = _look_times()
    return max(times, default=0.0)
