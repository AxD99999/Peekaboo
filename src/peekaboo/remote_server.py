"""The web server for remote access (Claude in the cloud), run inside the tray app.

It listens on 127.0.0.1 only; Tailscale Funnel forwards the public https address to it.
It serves:

- ``/mcp``: the MCP endpoint (Streamable HTTP, stateless, plain JSON answers) with one
  tool, ``look_at_screen``, the same as the local plug-in. Needs a sign-in token.
- the OAuth sign-in (``/.well-known/...``, ``/register``, ``/authorize``, ``/pair``,
  ``/token``, ``/revoke``) from ``remote_auth``.
"""

from __future__ import annotations

import logging
import socket
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import anyio
import uvicorn
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.fastmcp import Context, FastMCP, Image
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import mcp_server, remote_guard
from . import settings as st
from .remote_auth import METADATA_PATH, AskAllow, PeekabooAuth, TokenIPGuard, metadata_route

DEFAULT_PORT = 8765
START_TIMEOUT_SECONDS = 5.0
STOP_TIMEOUT_SECONDS = 5.0

REMOTE_TOOL_DESCRIPTION = (
    mcp_server.TOOL_DESCRIPTION
    + "\n\nThis is a remote connection: a look also needs the user's PC to be unlocked and "
    "used in the last few minutes; otherwise the tool says why it couldn't look."
)


class _ToPeekabooLog(logging.Handler):
    """Sends uvicorn's warnings and errors to peekaboo.log (the tray has no console)."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            st.log(f"remote server: {record.getMessage()}")
        except Exception:
            pass


_log_handler_added = False


def _route_uvicorn_logs() -> None:
    global _log_handler_added
    if _log_handler_added:
        return
    _log_handler_added = True
    handler = _ToPeekabooLog(level=logging.WARNING)
    logger = logging.getLogger("uvicorn.error")
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    # Never log requests (the query strings of the sign-in carry codes).
    logging.getLogger("uvicorn.access").disabled = True


def _clean_public_url(url: str | None) -> str:
    """"https://host[:port]" or "" (anything else is ignored, with a log line)."""
    text = (url or "").strip().rstrip("/")
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        parts = None
    if (
        parts is None
        or parts.scheme != "https"
        or not parts.hostname
        or parts.query
        or parts.fragment
        or parts.username
        or parts.password
        or parts.path not in ("", "/")
    ):
        st.log("remote: ignoring the public address (it must look like https://name.example)")
        return ""
    return f"https://{parts.netloc}"


class RemoteServer:
    """peekaboo's remote MCP server. ``start()`` serves on 127.0.0.1:port in a thread."""

    def __init__(
        self,
        ask_allow: AskAllow,
        on_remote_look: Callable[[int], None] | None = None,
        port: int | None = None,
        public_url: str | None = None,
        auth_store: Path | None = None,
    ) -> None:
        self.port = int(port) if port else DEFAULT_PORT
        self.local_url = f"http://127.0.0.1:{self.port}"
        self.public_url = _clean_public_url(public_url)
        self.connector_url = self.public_url + "/mcp" if self.public_url else ""
        self.issuer_url = self.public_url or self.local_url
        self.on_remote_look = on_remote_look
        self.auth = PeekabooAuth(ask_allow, store_path=auth_store, resource_url=self.issuer_url + "/mcp")
        self.app: Starlette = self._build_app()
        self._app_used = False
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._socket: socket.socket | None = None
        self._lock = threading.Lock()

    # --- public ---------------------------------------------------------------------

    @property
    def running(self) -> bool:
        thread = self._thread
        server = self._server
        return bool(thread and thread.is_alive() and server and server.started and not server.should_exit)

    def new_pairing_code(self) -> str:
        return self.auth.pairing.new_code()

    def disconnect_all(self) -> int:
        return self.auth.disconnect_all()

    def connected_clients(self) -> list[str]:
        return self.auth.connected_clients()

    def start(self) -> None:
        """Start serving on 127.0.0.1:port in a background thread (returns once it's up).

        Raises RuntimeError with a message for the person if it can't start.
        """
        with self._lock:
            if self.running:
                return
            self._stop_locked()
            if self._app_used:
                # The MCP session manager runs only once per app, so build a fresh one.
                self.app = self._build_app()
            self._app_used = True
            sock = _bind(self.port)
            _route_uvicorn_logs()
            config = uvicorn.Config(
                self.app,
                host="127.0.0.1",
                port=self.port,
                loop="asyncio",
                http="h11",
                ws="none",
                lifespan="on",
                log_level="warning",
                log_config=None,
                access_log=False,
                proxy_headers=False,
                server_header=False,
                date_header=False,
            )
            server = uvicorn.Server(config)
            thread = threading.Thread(
                target=self._serve, args=(server, sock), name="peekaboo-remote-server", daemon=True
            )
            self._server, self._thread, self._socket = server, thread, sock
            thread.start()
            deadline = time.monotonic() + START_TIMEOUT_SECONDS
            while time.monotonic() < deadline:
                if server.started:
                    st.log(f"remote server started on {self.local_url}")
                    return
                if not thread.is_alive():
                    break
                time.sleep(0.02)
            self._stop_locked()
            raise RuntimeError(
                f"peekaboo's remote server couldn't start on port {self.port}. "
                "See peekaboo.log for details."
            )

    def stop(self) -> None:
        with self._lock:
            was_running = self._thread is not None
            self._stop_locked()
        if was_running:
            st.log("remote server stopped")

    # --- internals ------------------------------------------------------------------

    def _serve(self, server: uvicorn.Server, sock: socket.socket) -> None:
        try:
            server.run(sockets=[sock])
        except BaseException as exc:  # SystemExit on startup failure too
            st.log(f"remote server stopped with an error: {exc!r}")

    def _stop_locked(self) -> None:
        server, thread, sock = self._server, self._thread, self._socket
        self._server = self._thread = self._socket = None
        if server is not None:
            server.should_exit = True
        if thread is not None and thread.is_alive():
            thread.join(STOP_TIMEOUT_SECONDS)
            if thread.is_alive() and server is not None:
                server.force_exit = True
                thread.join(STOP_TIMEOUT_SECONDS)
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _build_app(self) -> Starlette:
        hosts = ["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*", "[::1]:*"]
        origins = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*", "https://claude.ai"]
        if self.public_url:
            netloc = urlsplit(self.public_url).netloc
            hosts += [netloc, f"{netloc}:*"]
            origins.append(self.public_url)
        auth = AuthSettings(
            issuer_url=self.issuer_url,
            resource_server_url=self.issuer_url + "/mcp",
            client_registration_options=ClientRegistrationOptions(enabled=True),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=None,
            validate_token_resource=True,
        )
        server = FastMCP(
            "peekaboo",
            instructions=mcp_server.SERVER_INSTRUCTIONS,
            auth_server_provider=self.auth.provider,
            auth=auth,
            host="127.0.0.1",
            port=self.port,
            stateless_http=True,
            json_response=True,
            log_level="WARNING",
            transport_security=TransportSecuritySettings(
                enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins
            ),
        )
        server.tool(
            name="look_at_screen",
            title="Look at screen",
            description=REMOTE_TOOL_DESCRIPTION,
            annotations=ToolAnnotations(
                title="Look at screen",
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=False,
                openWorldHint=False,
            ),
        )(self._make_tool())
        app = server.streamable_http_app()
        routes = app.router.routes
        for index, route in enumerate(routes):
            if isinstance(route, Route) and route.path == METADATA_PATH:
                routes[index] = metadata_route(self.issuer_url)
        routes.extend(self.auth.routes())
        app.add_middleware(TokenIPGuard)
        # Added last, so it runs first: every path (sign-in pages, /token, metadata, /mcp)
        # only answers our own host names, so DNS rebinding can't reach any of them.
        allowed = {"127.0.0.1", "localhost", "::1"}
        if self.public_url:
            allowed.add((urlsplit(self.public_url).hostname or "").lower())
        app.add_middleware(HostGuard, allowed_hosts=frozenset(allowed))
        # Outermost: read each request body in full before answering, so a quick refusal
        # (401, 400) never closes the socket with unread data, which Windows turns into a
        # connection reset instead of delivering the answer.
        app.add_middleware(BodyBuffer)
        return app

    def _make_tool(self) -> Callable[..., Any]:
        async def look_at_screen(
            ctx: Context,
            monitor: Annotated[
                int,
                Field(
                    description="0 (the default) for every monitor. 1, 2, ... for just that "
                    "monitor, for example to look again at one screen.",
                    ge=0,
                    le=16,
                ),
            ] = 0,
        ) -> Any:
            request = _http_request(ctx)
            headers = getattr(request, "headers", None) or {}
            ip = remote_guard.client_ip_from_headers(headers)
            client = self.auth.client_name(_client_id(request))
            return await anyio.to_thread.run_sync(self._look, monitor, ip, client)

        return look_at_screen

    def _look(self, monitor: int, ip: str | None, client: str) -> Any:
        refusal = remote_guard.check_remote_look(ip)
        if refusal:
            return refusal
        result = mcp_server.build_response(monitor, record=False)
        if isinstance(result, list):
            count = sum(1 for part in result if isinstance(part, Image))
            try:
                remote_guard.record_remote_look(count, client)
            except Exception as exc:
                st.log(f"remote: could not record the look: {exc!r}")
            if self.on_remote_look is not None:
                try:
                    self.on_remote_look(count)
                except Exception as exc:
                    st.log(f"remote: look hook failed: {exc!r}")
        return result


class BodyBuffer:
    """ASGI middleware: read the whole request body first (at most MAX_BODY bytes)."""

    MAX_BODY = 1024 * 1024

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break  # client went away; let the app see that
            body = message.get("body", b"")
            size += len(body)
            if size > self.MAX_BODY:
                response = PlainTextResponse("Request too large", status_code=413)
                await response(scope, receive, send)
                return
            chunks.append(body)
            if not message.get("more_body", False):
                break
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": b"".join(chunks), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


class HostGuard:
    """ASGI middleware: refuse any request whose Host header isn't one of ours (any port).

    Like starlette's TrustedHostMiddleware, but it also understands "[::1]:8765".
    """

    def __init__(self, app: ASGIApp, allowed_hosts: frozenset[str]) -> None:
        self.app = app
        self.allowed_hosts = allowed_hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            host = _host_name(Headers(scope=scope).get("host", ""))
            if host is None or host not in self.allowed_hosts:
                st.log("remote: request refused (unknown Host header)")
                response = PlainTextResponse("Invalid host header", status_code=400)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _host_name(value: str) -> str | None:
    """The lower-case host name of a Host header ("name", "name:port", "[v6]:port"), else None."""
    text = value.strip().lower()
    if not text:
        return None
    if text.startswith("["):
        end = text.find("]")
        if end == -1:
            return None
        host, rest = text[1:end], text[end + 1 :]
    elif text.count(":") <= 1:
        host, _, port = text.partition(":")
        rest = ":" + port if port else ""
    else:
        return None  # an IPv6 address must be in brackets
    if rest and not (rest.startswith(":") and rest[1:].isdigit()):
        return None
    return host.rstrip(".") or None


def _http_request(ctx: Context) -> Any:
    try:
        return ctx.request_context.request
    except (AttributeError, LookupError, ValueError):
        return None


def _client_id(request: Any) -> str | None:
    try:
        user = request.scope.get("user")
        return user.access_token.client_id
    except AttributeError:
        return None


def _bind(port: int) -> socket.socket:
    """Listen on 127.0.0.1:port, refusing a port another program already uses."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # type: ignore[attr-defined]
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        sock.listen(64)
        sock.setblocking(False)
    except OSError as exc:
        sock.close()
        st.log(f"remote server: port {port} unavailable: {exc}")
        raise RuntimeError(
            f"peekaboo's remote server couldn't start: port {port} on this PC is already in use "
            "by another program. Pick another port in peekaboo's settings, or close that program."
        ) from exc
    return sock
