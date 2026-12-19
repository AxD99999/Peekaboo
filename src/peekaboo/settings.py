"""Settings and small shared state files.

Everything lives in one folder (``%LOCALAPPDATA%\\peekaboo`` on Windows):

- ``settings.json``: pause switch, shortcut, hidden apps, image limits. Written by the tray app.
- ``heartbeat.json``: the tray app refreshes this every few seconds so the screenshot
  tool knows the tray app (and so the pause switch) is running.
- ``last_capture.json``: the screenshot tool writes this each time Claude looks, so the
  tray icon can blink.
- ``peekaboo.log``: a short log for troubleshooting.

Set the ``PEEKABOO_HOME`` environment variable to use another folder (used by tests).
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_HOTKEY = "Ctrl+Alt+P"

DEFAULTS: dict[str, Any] = {
    "paused": False,
    "hotkey": DEFAULT_HOTKEY,
    "hidden_apps": [],
    # Claude scales big images down to about this size anyway, so sending more is wasted.
    "max_image_side": 1568,
    # Total size budget for all pictures in one answer (before base64 encoding).
    "max_total_kb": 700,
    "welcomed": False,
    # Remote access (Claude in the cloud, through a Tailscale Funnel address).
    # Off on a fresh install. The tray remembers the choice across restarts.
    "remote_enabled": False,
    # Port of the local web server (only reachable from this PC; the tunnel forwards to it).
    "remote_port": 8765,
    # Public https address, if the person typed one. Empty means "ask Tailscale".
    "remote_public_url": "",
    # Remote looks only work if the PC was used (keyboard or mouse) this recently.
    "remote_idle_minutes": 10,
    # At most this many remote looks a minute.
    "remote_max_looks_per_minute": 10,
    # Show a Windows notification on each remote look. On by default; the tray menu's
    # "Notify me when Claude looks" turns it off. Looks are logged either way.
    "remote_notify_looks": True,
}

HEARTBEAT_INTERVAL_SECONDS = 5
HEARTBEAT_STALE_SECONDS = 20
LOG_MAX_BYTES = 256 * 1024


def data_dir() -> Path:
    env = os.environ.get("PEEKABOO_HOME")
    if env:
        path = Path(env)
    elif sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = Path(base) / "peekaboo"
    else:
        path = Path.home() / ".peekaboo"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return default


def write_json_atomic(path: Path, data: Any) -> None:
    """Write JSON so a reader never sees a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    for _ in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            # On Windows the other process may have the file open for a moment.
            time.sleep(0.05)
    os.replace(tmp, path)


def _clean(data: Any) -> dict[str, Any]:
    merged = dict(DEFAULTS)
    if isinstance(data, dict):
        for key in DEFAULTS:
            if key in data:
                merged[key] = data[key]
    merged["paused"] = bool(merged["paused"])
    merged["welcomed"] = bool(merged["welcomed"])
    merged["remote_enabled"] = bool(merged["remote_enabled"])
    merged["remote_notify_looks"] = bool(merged["remote_notify_looks"])
    url = merged["remote_public_url"]
    merged["remote_public_url"] = url.strip().rstrip("/") if isinstance(url, str) else ""
    if not isinstance(merged["hotkey"], str) or not merged["hotkey"].strip():
        merged["hotkey"] = DEFAULT_HOTKEY
    apps = merged["hidden_apps"] if isinstance(merged["hidden_apps"], list) else []
    seen: list[str] = []
    for app in apps:
        if isinstance(app, str) and app.strip():
            name = app.strip().lower()
            if name not in seen:
                seen.append(name)
    merged["hidden_apps"] = seen
    for key, low, high in (
        ("max_image_side", 400, 8000),
        ("max_total_kb", 100, 5000),
        ("remote_port", 1024, 65535),
        ("remote_idle_minutes", 1, 1440),
        ("remote_max_looks_per_minute", 1, 60),
    ):
        try:
            merged[key] = max(low, min(high, int(merged[key])))
        except (TypeError, ValueError):
            merged[key] = DEFAULTS[key]
    return merged


def load_settings() -> dict[str, Any]:
    return _clean(_read_json(data_dir() / "settings.json", {}))


def save_settings(settings: dict[str, Any]) -> None:
    write_json_atomic(data_dir() / "settings.json", _clean(settings))


def write_heartbeat() -> None:
    write_json_atomic(data_dir() / "heartbeat.json", {"time": time.time(), "pid": os.getpid()})


def clear_heartbeat() -> None:
    try:
        (data_dir() / "heartbeat.json").unlink()
    except OSError:
        pass


def tray_is_running(now: float | None = None) -> bool:
    beat = _read_json(data_dir() / "heartbeat.json", None)
    if not isinstance(beat, dict):
        return False
    try:
        age = (now if now is not None else time.time()) - float(beat.get("time", 0))
    except (TypeError, ValueError):
        return False
    return -HEARTBEAT_STALE_SECONDS < age < HEARTBEAT_STALE_SECONDS


def record_capture() -> None:
    try:
        write_json_atomic(data_dir() / "last_capture.json", {"time": time.time()})
    except OSError:
        pass


def last_capture_time() -> float:
    data = _read_json(data_dir() / "last_capture.json", {})
    try:
        return float(data.get("time", 0)) if isinstance(data, dict) else 0.0
    except (TypeError, ValueError):
        return 0.0


def log(message: str) -> None:
    """Append one line to peekaboo.log. Never raises."""
    try:
        path = data_dir() / "peekaboo.log"
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            path.replace(path.with_suffix(".old.log"))
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp} [{os.getpid()}] {message}\n")
    except OSError:
        pass
