"""Small helpers around the Tailscale command-line tool, for remote access.

peekaboo's remote web server listens only on 127.0.0.1. Tailscale Funnel gives it a public
``https://<pc>.<tailnet>.ts.net`` address. These functions find ``tailscale.exe``, read the
address, and turn Funnel on and off for our port. None of them ever raises: when something
goes wrong they return ``None`` or ``(False, message)``.

Commands used (see https://tailscale.com/docs/reference/tailscale-cli/funnel):

    tailscale status --json                 our machine's name (Self.DNSName)
    tailscale funnel status --json          the current Serve/Funnel setup
    tailscale funnel --bg <port>            public https://<name>/ -> http://127.0.0.1:<port>
    tailscale funnel --https=443 off        removes only the https:443 "/" mapping again
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

TIMEOUT = 10.0
FUNNEL_PORT = 443
NOT_INSTALLED = "Tailscale isn't installed. See the remote setup guide."

# Printed by the CLI when Funnel (or HTTPS) still has to be allowed for the tailnet.
_APPROVAL_URL = re.compile(r"https://login\.tailscale\.com/[^\s\"'<>]+")
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


def find_tailscale() -> str | None:
    """Path to tailscale(.exe), or None if it isn't installed."""
    found = shutil.which("tailscale")
    if found:
        return found
    if sys.platform != "win32":
        return None
    candidates = []
    for var, default in (("ProgramFiles", r"C:\Program Files"),
                         ("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                         ("ProgramW6432", r"C:\Program Files")):
        base = os.environ.get(var) or default
        candidates.append(Path(base) / "Tailscale" / "tailscale.exe")
    for path in candidates:
        try:
            if path.is_file():
                return str(path)
        except OSError:
            continue
    return None


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _run(args: list[str], timeout: float = TIMEOUT) -> tuple[int | None, str]:
    """Run tailscale with ``args``. Returns (exit code or None, stdout + stderr).

    Exit code None means it couldn't run or didn't finish in time; the text then holds
    whatever it printed before that (for example an approval link it is waiting on).
    """
    exe = find_tailscale()
    if not exe:
        return None, ""
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        # The tray app has no console; don't flash one for each call.
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        done = subprocess.run(
            [exe, *args],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            **kwargs,
        )
    except subprocess.TimeoutExpired as exc:
        return None, _text(exc.stdout) + _text(exc.stderr)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return None, str(exc)
    return done.returncode, _text(done.stdout) + _text(done.stderr)


def _run_json(args: list[str]) -> Any:
    code, out = _run(args)
    if code != 0:
        return None
    try:
        return json.loads(out) if out.strip() else {}
    except ValueError:
        # Some versions print a warning line before the JSON.
        start = out.find("{")
        if start < 0:
            return None
        try:
            return json.loads(out[start:])
        except ValueError:
            return None


def dns_name() -> str | None:
    """This PC's Tailscale name, like ``pc.tail1234.ts.net``, or None."""
    status = _run_json(["status", "--json"])
    if not isinstance(status, dict):
        return None
    me = status.get("Self")
    if not isinstance(me, dict):
        return None
    name = me.get("DNSName")
    if not isinstance(name, str):
        return None
    name = name.strip().rstrip(".")
    return name or None


def funnel_url() -> str | None:
    """``https://`` + dns_name(), or None."""
    name = dns_name()
    return f"https://{name}" if name else None


def _proxies_to(target: Any, port: int) -> bool:
    if not isinstance(target, str) or not target:
        return False
    if "://" not in target:
        target = "http://" + target
    try:
        parts = urlsplit(target)
        return parts.scheme in ("http", "https") and parts.hostname in _LOCAL_HOSTS \
            and parts.port == port
    except ValueError:
        return False


def _our_mapping(config: dict, port: int) -> tuple[bool, bool]:
    """(any 443 "/" handler proxying to our port, and is Funnel allowed for that host:443)."""
    web = config.get("Web")
    allow = config.get("AllowFunnel")
    proxied = funneled = False
    if not isinstance(web, dict):
        return False, False
    for host_port, server in web.items():
        if not isinstance(host_port, str) or not host_port.endswith(f":{FUNNEL_PORT}"):
            continue
        handlers = server.get("Handlers") if isinstance(server, dict) else None
        root = handlers.get("/") if isinstance(handlers, dict) else None
        if isinstance(root, dict) and _proxies_to(root.get("Proxy"), port):
            proxied = True
            if isinstance(allow, dict) and allow.get(host_port) is True:
                funneled = True
    return proxied, funneled


def funnel_active(port: int) -> bool | None:
    """True if Funnel is on for https:443 and sends "/" to 127.0.0.1:<port>.

    None means we can't tell (Tailscale missing, not running, or odd output).
    """
    config = _run_json(["funnel", "status", "--json"])
    if not isinstance(config, dict):
        return None
    _, funneled = _our_mapping(config, port)
    if funneled:
        return True
    # Funnel sessions started in the foreground are kept under "Foreground".
    fg = config.get("Foreground")
    if isinstance(fg, dict):
        for session in fg.values():
            if isinstance(session, dict) and _our_mapping(session, port)[1]:
                return True
    return False


def _approval_message(output: str) -> str | None:
    match = _APPROVAL_URL.search(output)
    if not match:
        return None
    return (
        "Tailscale needs you to allow Funnel (public access) once. Open this link, "
        f"sign in and approve it: {match.group(0)} . Then turn remote access off and on "
        "again in the peekaboo menu."
    )


def _last_line(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def start_funnel(port: int) -> tuple[bool, str]:
    """Turn Funnel on for our port. Returns (worked, message for the person)."""
    if not find_tailscale():
        return False, NOT_INSTALLED
    code, out = _run(["funnel", "--bg", str(int(port))])
    approval = _approval_message(out)
    if approval:
        return False, approval
    if code == 0:
        url = funnel_url()
        where = f" at {url}" if url else ""
        return True, f"Tailscale Funnel is on{where}."
    detail = _last_line(out)
    if code is None and not detail:
        detail = "Tailscale didn't answer in time"
    hint = ""
    low = out.lower()
    if "logged out" in low or "not running" in low or "needslogin" in low:
        hint = " Open Tailscale and sign in first."
    return False, (f"Couldn't turn on Tailscale Funnel: {detail.rstrip('.')}.{hint} "
                   "See the remote setup guide.")


def stop_funnel(port: int) -> tuple[bool, str]:
    """Turn off only our https:443 mapping. Returns (worked, message)."""
    if not find_tailscale():
        return False, NOT_INSTALLED
    config = _run_json(["funnel", "status", "--json"])
    if isinstance(config, dict):
        proxied, _ = _our_mapping(config, port)
        if not proxied:
            # Nothing of ours is there; leave anything else on port 443 alone.
            return True, "Tailscale Funnel was already off for peekaboo."
    code, out = _run(["funnel", f"--https={FUNNEL_PORT}", "off"])
    if code == 0:
        return True, "Tailscale Funnel is off."
    detail = _last_line(out) or "Tailscale didn't answer in time"
    return False, f"Couldn't turn off Tailscale Funnel: {detail.rstrip('.')}."
