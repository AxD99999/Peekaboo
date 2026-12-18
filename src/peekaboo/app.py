"""Entry point for peekaboo.exe (the tray app).

    peekaboo.exe               start the tray app (normal use)
    peekaboo.exe --register    connect peekaboo to the Claude desktop app and Claude Code
    peekaboo.exe --unregister  disconnect it again (used by the uninstaller)
    peekaboo.exe --check-remote <file>
                               CI only: start the remote web server on a free local port,
                               check its sign-in endpoints answer, write "ok" (or the
                               error) to <file>. The windowed exe has no console.
"""

from __future__ import annotations

import json
import socket
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _http(method: str, url: str, body: bytes | None = None,
          headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers.items()), err.read()


def _check_remote(details: list[str]) -> None:
    """Start a RemoteServer that never allows anything and poke its public endpoints."""
    from .remote_server import RemoteServer

    port = _free_port()
    store = Path(tempfile.mkdtemp(prefix="peekaboo-check-")) / "remote_auth.json"
    server = RemoteServer(ask_allow=lambda name: False, port=port, public_url=None,
                          auth_store=store)
    server.start()
    try:
        base = f"http://127.0.0.1:{port}"
        meta_url = base + "/.well-known/oauth-authorization-server"
        deadline = time.monotonic() + 30
        while True:
            try:
                status, _, raw = _http("GET", meta_url)
                break
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
                if time.monotonic() > deadline:
                    raise RuntimeError(f"server didn't answer on {base} within 30s")
                time.sleep(0.3)
        meta = json.loads(raw) if status == 200 else {}
        if status != 200 or "authorization_endpoint" not in meta:
            raise RuntimeError(f"authorization server metadata: {status} {raw[:300]!r}")
        details.append(f"authorization server metadata: 200, issuer {meta.get('issuer')}")

        for path in ("/.well-known/oauth-protected-resource/mcp",
                     "/.well-known/oauth-protected-resource"):
            status, _, raw = _http("GET", base + path)
            if status == 200:
                details.append(f"protected resource metadata: 200 at {path}")
                break
        else:
            raise RuntimeError(f"no protected resource metadata (last: {status} {raw[:200]!r})")

        init = {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "peekaboo-check", "version": __version__}},
        }
        status, headers, raw = _http(
            "POST", base + "/mcp", json.dumps(init).encode(),
            {"Content-Type": "application/json",
             "Accept": "application/json, text/event-stream"},
        )
        www = {k.lower(): v for k, v in headers.items()}.get("www-authenticate")
        if status != 401 or not www:
            raise RuntimeError(f"/mcp without a token: expected 401 with WWW-Authenticate, "
                               f"got {status} {www!r} {raw[:200]!r}")
        details.append(f"/mcp without a token: 401, WWW-Authenticate: {www}")
    finally:
        server.stop()


def check_remote(output: str) -> int:
    details: list[str] = []
    try:
        _check_remote(details)
        result, code = "ok", 0
    except BaseException:  # noqa: BLE001 - report everything to the file
        result, code = "failed\n" + traceback.format_exc(), 1
    Path(output).write_text("\n".join([result, *details]) + "\n", encoding="utf-8")
    return code


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--version" in args:
        print(__version__)
        return 0
    if "--check-remote" in args:
        i = args.index("--check-remote")
        if i + 1 >= len(args):
            print("usage: peekaboo --check-remote <output-file>", file=sys.stderr)
            return 2
        return check_remote(args[i + 1])
    if "--register" in args:
        from .claude_setup import register

        for note in register():
            print(note)
        return 0
    if "--unregister" in args:
        from .claude_setup import unregister

        for note in unregister():
            print(note)
        return 0
    from .tray import run_tray

    return run_tray()
