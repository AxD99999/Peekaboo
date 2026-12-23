"""The sign-in for remote access: a tiny OAuth 2.1 server for exactly one person.

How Claude connects:

1. Claude registers itself, either by Dynamic Client Registration (``POST /register``) or
   with its published identity (a Client ID Metadata Document: the client_id is an https
   address whose JSON we fetch and check).
2. Claude sends the person's browser to ``/authorize``. We send it on to our own ``/pair``
   page, which asks for the 6-digit pairing code shown on the PC by the tray app.
3. With the right code, a window on the PC asks "Allow?". Only after Allow does the
   browser go back to Claude (``https://claude.ai/api/mcp/auth_callback``) with a one-time
   authorization code, which Claude swaps for tokens at ``/token`` (PKCE S256 checked by
   the MCP library).

Access tokens last an hour; refresh tokens change on every use. Every token pair from one
sign-in shares a "family"; if a refresh token that was already swapped is used again (a
sign it was copied), the whole family is signed out. Tokens are stored only as SHA-256
hashes in ``remote_auth.json``. Codes and tokens are never written to the log.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import ipaddress
import json
import secrets
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import anyio
import httpx
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl, ValidationError
from starlette.datastructures import Headers
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from . import remote_guard
from . import settings as st

CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
AskAllow = Callable[[str], bool]  # blocking; shows the Allow window on the PC; True = Allow

STORE_FILE = "remote_auth.json"

PAIRING_CODE_SECONDS = 5 * 60
# Wrong pairing-code tries. Each pending sign-in request gets PAIR_REQUEST_MAX_WRONG tries,
# then it's dead and Claude must start over. Because anyone can start many requests, the
# code itself is also cancelled after PAIRING_MAX_WRONG wrong tries in total, across all
# requests. Trade-off: a stranger can use up those tries and cancel the person's code (they
# then make a new one in the tray), but can never get more than 10 guesses at one code
# (a 1 in 100,000 chance). Raising the totals gives the person more slack and an attacker
# more guesses; 3 per request and 10 per code is plenty for typos.
PAIRING_MAX_WRONG = 10
PAIR_REQUEST_MAX_WRONG = 3
AUTH_CODE_SECONDS = 5 * 60
ACCESS_TOKEN_SECONDS = 60 * 60
REFRESH_TOKEN_SECONDS = 90 * 24 * 60 * 60
PENDING_SECONDS = 10 * 60
MAX_PENDING = 20
MAX_CLIENTS = 20
MAX_NAME_LENGTH = 60
PAIR_BODY_LIMIT = 8 * 1024

# Client ID Metadata Documents are only fetched from these sites (and their subdomains), so
# a stranger can't make this PC fetch arbitrary addresses (for example on the home network).
CIMD_ALLOWED_DOMAINS = ("claude.ai", "claude.com", "anthropic.com")
CIMD_TIMEOUT_SECONDS = 5.0
CIMD_MAX_BYTES = 64 * 1024
CIMD_CACHE_SECONDS = 60 * 60

METADATA_PATH = "/.well-known/oauth-authorization-server"
TOKEN_PATH = "/token"
PAIR_PATH = "/pair"


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _clean_name(name: Any, fallback: str = "Claude") -> str:
    if not isinstance(name, str):
        return fallback
    text = "".join(ch for ch in name if ch.isprintable()).strip()
    text = " ".join(text.split())
    if not text:
        return fallback
    if len(text) > MAX_NAME_LENGTH:
        text = text[: MAX_NAME_LENGTH - 1].rstrip() + "…"
    return text


def _same_url(a: str, b: str) -> bool:
    return a.strip().rstrip("/") == b.strip().rstrip("/")


# --- pairing code -----------------------------------------------------------------------


class PairingCodes:
    """The 6-digit code shown on the PC. One at a time, single use, 5 minutes."""

    def __init__(
        self,
        valid_seconds: float = PAIRING_CODE_SECONDS,
        max_wrong: int = PAIRING_MAX_WRONG,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._valid_seconds = valid_seconds
        self._max_wrong = max_wrong
        self._clock = clock
        self._lock = threading.Lock()
        self._code: str | None = None
        self._expires = 0.0
        self._wrong = 0

    def new_code(self) -> str:
        """A fresh code, valid for 5 minutes; replaces the previous one."""
        code = f"{secrets.randbelow(1_000_000):06d}"
        with self._lock:
            self._code = code
            self._expires = self._clock() + self._valid_seconds
            self._wrong = 0
        st.log("remote: new pairing code made")
        return code

    def _active_locked(self) -> bool:
        if self._code is None:
            return False
        if self._clock() >= self._expires:
            self._code = None
            return False
        return True

    def active(self) -> bool:
        with self._lock:
            return self._active_locked()

    def cancel(self) -> None:
        with self._lock:
            self._code = None

    def check(self, code: str) -> bool:
        """True once for the right code. PAIRING_MAX_WRONG wrong tries cancel the current code."""
        typed = "".join(str(code or "").split())
        with self._lock:
            if not self._active_locked():
                return False
            assert self._code is not None
            if hmac.compare_digest(typed.encode("utf-8"), self._code.encode("utf-8")):
                self._code = None
                return True
            self._wrong += 1
            if self._wrong >= self._max_wrong:
                self._code = None
                st.log("remote: pairing code cancelled after too many wrong tries")
            return False


# --- the auth server --------------------------------------------------------------------


class _Provider:
    """mcp.server.auth.provider.OAuthAuthorizationServerProvider, backed by PeekabooAuth."""

    def __init__(self, auth: PeekabooAuth) -> None:
        self._auth = auth

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return await self._auth._get_client(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        self._auth._register_client(client_info)

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        return self._auth._authorize(client, params)

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        return self._auth._load_authorization_code(client, authorization_code)

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        return self._auth._exchange_authorization_code(client, authorization_code)

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        return self._auth._load_refresh_token(client, refresh_token)

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        return self._auth._exchange_refresh_token(client, refresh_token, scopes)

    async def load_access_token(self, token: str) -> AccessToken | None:
        return self._auth._load_access_token(token)

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        self._auth._revoke_token(token)


class PeekabooAuth:
    """Single-person OAuth server: pairing code on the PC, Allow click on the PC."""

    def __init__(
        self,
        ask_allow: AskAllow,
        store_path: Path | None = None,
        resource_url: str | None = None,
    ) -> None:
        self.ask_allow = ask_allow
        self.store_path = Path(store_path) if store_path else st.data_dir() / STORE_FILE
        # The MCP address tokens are for (RFC 8707 "resource"); stamped on every token.
        self.resource_url = resource_url.rstrip("/") if resource_url else None
        self.pairing = PairingCodes()
        self.provider = _Provider(self)
        # Tests swap in an httpx.MockTransport here.
        self.cimd_transport: httpx.AsyncBaseTransport | None = None
        self._lock = threading.RLock()
        self._clients: dict[str, OAuthClientInformationFull] = {}
        self._access: dict[str, dict[str, Any]] = {}  # sha256(token) -> record
        self._refresh: dict[str, dict[str, Any]] = {}  # sha256(token) -> record
        # sha256(swapped-out refresh token) -> {"family", "client_id", "expires_at"}, kept for
        # the token's original lifetime so a second use can be spotted.
        self._rotated: dict[str, dict[str, Any]] = {}
        self._codes: dict[str, AuthorizationCode] = {}  # sha256(code) -> code (memory only)
        self._pending: dict[str, dict[str, Any]] = {}  # request id -> pending sign-in
        self._cimd_cache: dict[str, tuple[float, OAuthClientInformationFull]] = {}
        self._load()

    # --- public ---------------------------------------------------------------------

    def routes(self) -> list[Route]:
        """The /pair page (GET shows the form, POST checks the code and asks on the PC)."""
        return [Route(PAIR_PATH, endpoint=self._pair, methods=["GET", "POST"])]

    def disconnect_all(self) -> int:
        """Drop every access and refresh token. Returns how many clients were connected."""
        with self._lock:
            count = len(self._connected_client_ids())
            self._access.clear()
            self._refresh.clear()
            self._rotated.clear()
            self._codes.clear()
            self._pending.clear()
            self._save()
        self.pairing.cancel()
        st.log(f"remote: disconnected all sessions ({count} client(s))")
        return count

    def connected_clients(self) -> list[str]:
        """Names of clients that hold a live refresh token (one entry per client)."""
        with self._lock:
            self._purge()
            names: dict[str, str] = {}
            for record in self._refresh.values():
                names.setdefault(record["client_id"], record.get("client_name") or "Claude")
            return list(names.values())

    def client_name(self, client_id: str | None) -> str:
        """Display name for a client id ("Claude" if unknown)."""
        if not client_id:
            return "Claude"
        with self._lock:
            client = self._clients.get(client_id)
            if client is None:
                cached = self._cimd_cache.get(client_id)
                client = cached[1] if cached else None
            if client is not None:
                return _clean_name(client.client_name)
            for record in self._refresh.values():
                if record["client_id"] == client_id:
                    return record.get("client_name") or "Claude"
        return "Claude"

    # --- storage --------------------------------------------------------------------

    def _load(self) -> None:
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError, OSError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        for client_id, raw in (data.get("clients") or {}).items():
            try:
                self._clients[client_id] = OAuthClientInformationFull.model_validate(raw)
            except (ValidationError, TypeError):
                continue
        for key, target in (
            ("access_tokens", self._access),
            ("refresh_tokens", self._refresh),
            ("rotated_refresh_tokens", self._rotated),
        ):
            raw_tokens = data.get(key) or {}
            if not isinstance(raw_tokens, dict):
                continue
            for digest, record in raw_tokens.items():
                if isinstance(record, dict) and isinstance(record.get("client_id"), str):
                    target[digest] = record
        # Tokens saved before families existed: one family per refresh token.
        for digest, record in self._refresh.items():
            if not isinstance(record.get("family"), str):
                record["family"] = "old-" + digest[:16]
        for record in self._access.values():
            if not isinstance(record.get("family"), str):
                linked = self._refresh.get(record.get("refresh") or "")
                record["family"] = linked["family"] if linked else "old-" + secrets.token_hex(8)
        self._purge()

    def _save(self) -> None:
        """Write the store. Call with the lock held."""
        self._purge()
        data = {
            "clients": {cid: c.model_dump(mode="json", exclude_none=True) for cid, c in self._clients.items()},
            "access_tokens": self._access,
            "refresh_tokens": self._refresh,
            "rotated_refresh_tokens": self._rotated,
        }
        try:
            st.write_json_atomic(self.store_path, data)
        except OSError as exc:
            st.log(f"remote: could not save sign-in data: {exc}")

    def _purge(self) -> None:
        now = time.time()
        for table in (self._access, self._refresh, self._rotated):
            for digest in [d for d, r in table.items() if _expired(r, now)]:
                del table[digest]
        for digest in [d for d, c in self._codes.items() if c.expires_at < now]:
            del self._codes[digest]
        for rid in [r for r, p in self._pending.items() if p["created"] + PENDING_SECONDS < now]:
            del self._pending[rid]

    def _connected_client_ids(self) -> set[str]:
        self._purge()
        return {r["client_id"] for r in self._refresh.values()}

    # --- clients --------------------------------------------------------------------

    async def _get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self._lock:
            client = self._clients.get(client_id)
        if client is not None:
            return client
        if client_id.startswith("https://"):
            return await self._cimd_client(client_id)
        return None

    def _register_client(self, info: OAuthClientInformationFull) -> None:
        uris = [str(u) for u in (info.redirect_uris or [])]
        if not uris or any(u != CLAUDE_CALLBACK for u in uris):
            st.log("remote: client registration refused (redirect address isn't Claude's)")
            raise RegistrationError(
                "invalid_redirect_uri", f"Only {CLAUDE_CALLBACK} is accepted as redirect_uri."
            )
        if info.token_endpoint_auth_method not in (None, "none", "client_secret_post", "client_secret_basic"):
            raise RegistrationError(
                "invalid_client_metadata", "token_endpoint_auth_method is not supported."
            )
        if not info.client_id:
            raise RegistrationError("invalid_client_metadata", "missing client_id")
        info = info.model_copy(update={"client_name": _clean_name(info.client_name)})
        with self._lock:
            self._clients[info.client_id] = info
            self._trim_clients()
            kept = info.client_id in self._clients
            self._save()
        if not kept:
            st.log("remote: client registration refused (too many sign-ins in progress)")
            raise RegistrationError(
                "invalid_client_metadata", "Too many sign-ins in progress; try again in a few minutes."
            )
        st.log(f"remote: client registered ({info.client_name})")

    def _trim_clients(self) -> None:
        """Keep at most MAX_CLIENTS registered clients that hold no tokens. Call with the lock held.

        The oldest token-less ones go first. Never drops a client that holds tokens, or one
        that is mid sign-in (a pending /pair request or an unused authorization code, all
        less than PENDING_SECONDS old).
        """
        self._purge()
        connected = self._connected_client_ids()
        tokenless = [c for cid, c in self._clients.items() if cid not in connected]
        if len(tokenless) <= MAX_CLIENTS:
            return
        busy = {p["client_id"] for p in self._pending.values()}
        busy |= {c.client_id for c in self._codes.values()}
        spare = sorted(
            (c for c in tokenless if c.client_id not in busy),
            key=lambda c: c.client_id_issued_at or 0,
        )  # stable sort: same-second registrations stay oldest first
        excess = len(tokenless) - MAX_CLIENTS
        for victim in spare[:excess]:
            self._clients.pop(victim.client_id or "", None)

    async def _cimd_client(self, url: str) -> OAuthClientInformationFull | None:
        now = time.time()
        with self._lock:
            cached = self._cimd_cache.get(url)
        if cached and cached[0] > now:
            return cached[1]
        host = _cimd_host(url)
        if host is None:
            st.log("remote: client id address refused (not an allowed https address)")
            return None
        doc = await self._fetch_cimd(url, host)
        if doc is None:
            return None
        if doc.get("client_id") != url:
            st.log(f"remote: client document from {host} refused (client_id doesn't match)")
            return None
        uris = doc.get("redirect_uris")
        if not isinstance(uris, list) or CLAUDE_CALLBACK not in uris:
            st.log(f"remote: client document from {host} refused (no Claude callback)")
            return None
        scope = doc.get("scope") if isinstance(doc.get("scope"), str) else None
        try:
            client = OAuthClientInformationFull(
                client_id=url,
                client_name=_clean_name(doc.get("client_name")),
                redirect_uris=[CLAUDE_CALLBACK],
                # A metadata-document client is a public client: PKCE protects the code.
                token_endpoint_auth_method="none",
                grant_types=["authorization_code", "refresh_token"],
                response_types=["code"],
                scope=scope,
            )
        except ValidationError:
            st.log(f"remote: client document from {host} refused (invalid)")
            return None
        with self._lock:
            if len(self._cimd_cache) >= MAX_CLIENTS:
                self._cimd_cache.clear()
            self._cimd_cache[url] = (now + CIMD_CACHE_SECONDS, client)
        st.log(f"remote: client document from {host} accepted")
        return client

    async def _fetch_cimd(self, url: str, host: str) -> dict[str, Any] | None:
        try:
            async with httpx.AsyncClient(
                timeout=CIMD_TIMEOUT_SECONDS,
                follow_redirects=False,
                transport=self.cimd_transport,
                headers={"Accept": "application/json"},
            ) as client:
                async with client.stream("GET", url) as response:
                    if response.status_code != 200:
                        st.log(f"remote: client document from {host}: HTTP {response.status_code}")
                        return None
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > CIMD_MAX_BYTES:
                            st.log(f"remote: client document from {host} too big")
                            return None
        except (httpx.HTTPError, OSError) as exc:
            st.log(f"remote: could not fetch client document from {host}: {type(exc).__name__}")
            return None
        try:
            doc = json.loads(bytes(body).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            st.log(f"remote: client document from {host} isn't JSON")
            return None
        return doc if isinstance(doc, dict) else None

    # --- authorize and the /pair page -----------------------------------------------

    def _authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if str(params.redirect_uri) != CLAUDE_CALLBACK:
            raise AuthorizeError("invalid_request", "Only Claude's callback address is accepted.")
        if not params.code_challenge:
            raise AuthorizeError("invalid_request", "PKCE (S256) is required.")
        if params.resource and self.resource_url and not _same_url(params.resource, self.resource_url):
            raise AuthorizeError("invalid_request", "Unknown resource.")
        request_id = secrets.token_urlsafe(24)
        with self._lock:
            self._purge()
            while len(self._pending) >= MAX_PENDING:
                oldest = min(self._pending, key=lambda r: self._pending[r]["created"])
                del self._pending[oldest]
            self._pending[request_id] = {
                "client_id": client.client_id,
                "client_name": _clean_name(client.client_name),
                "params": params,
                "created": time.time(),
            }
        st.log(f"remote: sign-in started by {_clean_name(client.client_name)}")
        return f"{PAIR_PATH}?request={request_id}"

    async def _pair(self, request: Request) -> Response:
        if request.method == "GET":
            request_id = request.query_params.get("request", "")
            pending = self._get_pending(request_id)
            if pending is None:
                return _page(EXPIRED_TITLE, EXPIRED_TEXT, status=400)
            return _form_page(request_id, pending["client_name"])

        form = await _read_form(request)
        if form is None:
            return _page("Not connected", "That request was too big.", status=413)
        request_id = form.get("request", "")
        code = form.get("code", "")
        pending = self._get_pending(request_id)
        if pending is None:
            return _page(EXPIRED_TITLE, EXPIRED_TEXT, status=400)
        # No code showing and a wrong code get the same answer, so a stranger learns nothing.
        if not self.pairing.check(code):
            st.log("remote: wrong pairing code typed")
            dead = False
            with self._lock:
                pending = self._pending.get(request_id)
                if pending is not None:
                    pending["wrong"] = int(pending.get("wrong", 0)) + 1
                    if pending["wrong"] >= PAIR_REQUEST_MAX_WRONG:
                        del self._pending[request_id]
                        dead = True
            if pending is None:  # ran out meanwhile
                return _page(EXPIRED_TITLE, EXPIRED_TEXT, status=400)
            if dead:
                st.log("remote: sign-in request ended after too many wrong codes")
                return _page(TOO_MANY_TITLE, TOO_MANY_TEXT, status=400)
            return _form_page(request_id, pending["client_name"], WRONG_CODE_TEXT, status=400)
        with self._lock:
            pending = self._pending.pop(request_id, None)
        if pending is None:  # used up meanwhile (double submit)
            return _page(EXPIRED_TITLE, EXPIRED_TEXT, status=400)

        name = pending["client_name"]
        st.log(f"remote: pairing code accepted, asking on the PC ({name})")
        try:
            allowed = bool(await anyio.to_thread.run_sync(self.ask_allow, name))
        except Exception as exc:
            st.log(f"remote: Allow window failed: {exc!r}")
            allowed = False
        if not allowed:
            st.log(f"remote: connection not allowed on the PC ({name})")
            return _page("Not connected", NOT_ALLOWED_TEXT, status=403)

        params: AuthorizationParams = pending["params"]
        code_value = secrets.token_urlsafe(32)
        auth_code = AuthorizationCode(
            code=code_value,
            scopes=list(params.scopes or []),
            expires_at=time.time() + AUTH_CODE_SECONDS,
            client_id=pending["client_id"],
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=self.resource_url or params.resource,
        )
        with self._lock:
            self._codes[_hash(code_value)] = auth_code
        st.log(f"remote: connection allowed on the PC ({name})")
        target = construct_redirect_uri(str(params.redirect_uri), code=code_value, state=params.state)
        return RedirectResponse(target, status_code=303, headers=_NO_STORE)

    def _get_pending(self, request_id: str) -> dict[str, Any] | None:
        if not request_id:
            return None
        with self._lock:
            self._purge()
            return self._pending.get(request_id)

    # --- codes and tokens -----------------------------------------------------------

    def _load_authorization_code(
        self, client: OAuthClientInformationFull, code: str
    ) -> AuthorizationCode | None:
        with self._lock:
            self._purge()
            found = self._codes.get(_hash(code))
        if found is None or found.client_id != client.client_id:
            return None
        return found

    def _exchange_authorization_code(
        self, client: OAuthClientInformationFull, code: AuthorizationCode
    ) -> OAuthToken:
        with self._lock:
            if self._codes.pop(_hash(code.code), None) is None:
                raise TokenError("invalid_grant", "authorization code already used")
            token = self._issue(client, code.scopes, code.resource)
        st.log(f"remote: connected ({_clean_name(client.client_name)})")
        return token

    def _load_refresh_token(self, client: OAuthClientInformationFull, token: str) -> RefreshToken | None:
        digest = _hash(token)
        with self._lock:
            self._purge()
            record = self._refresh.get(digest)
            if record is None and digest in self._rotated:
                self._refresh_reused(digest)
                return None
        if record is None or record["client_id"] != client.client_id:
            return None
        return RefreshToken(
            token=token,
            client_id=record["client_id"],
            scopes=list(record.get("scopes") or []),
            expires_at=int(record["expires_at"]) if record.get("expires_at") else None,
            resource=record.get("resource"),
        )

    def _exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        with self._lock:
            digest = _hash(refresh.token)
            record = self._refresh.pop(digest, None)
            if record is None:
                if digest in self._rotated:  # two swaps of the same token at once
                    self._refresh_reused(digest)
                raise TokenError("invalid_grant", "refresh token already used")
            self._drop_access_for(digest)
            family = record.get("family") or secrets.token_hex(8)
            self._rotated[digest] = {
                "family": family,
                "client_id": record["client_id"],
                "expires_at": record.get("expires_at", 0),
            }
            token = self._issue(client, scopes, refresh.resource, family=family)
        return token

    def _refresh_reused(self, digest: str) -> None:
        """A swapped-out refresh token came back: sign out its whole family. Lock held."""
        family = self._rotated[digest].get("family")
        dropped = self._drop_family(family)
        self._save()
        st.log(
            "remote: an old sign-in token was used again (it may have been copied), so that "
            f"session was signed out ({dropped} token(s) dropped)"
        )

    def _drop_family(self, family: Any) -> int:
        """Drop every live access and refresh token of a family. Returns how many. Lock held."""
        if not isinstance(family, str) or not family:
            return 0
        count = 0
        for table in (self._access, self._refresh):
            for d in [d for d, r in table.items() if r.get("family") == family]:
                del table[d]
                count += 1
        return count

    def _issue(
        self,
        client: OAuthClientInformationFull,
        scopes: list[str],
        resource: str | None,
        family: str | None = None,
    ) -> OAuthToken:
        """New access + refresh token pair (a new family unless given). Call with the lock held."""
        now = time.time()
        family = family or secrets.token_hex(8)
        access = secrets.token_urlsafe(32)
        refresh = secrets.token_urlsafe(32)
        refresh_digest = _hash(refresh)
        resource = self.resource_url or resource
        client_id = client.client_id or ""
        name = _clean_name(client.client_name)
        self._refresh[refresh_digest] = {
            "client_id": client_id,
            "client_name": name,
            "scopes": list(scopes),
            "resource": resource,
            "expires_at": int(now + REFRESH_TOKEN_SECONDS),
            "family": family,
        }
        self._access[_hash(access)] = {
            "client_id": client_id,
            "scopes": list(scopes),
            "resource": resource,
            "expires_at": int(now + ACCESS_TOKEN_SECONDS),
            "refresh": refresh_digest,
            "family": family,
        }
        self._save()
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_SECONDS,
            scope=" ".join(scopes) if scopes else None,
            refresh_token=refresh,
        )

    def _drop_access_for(self, refresh_digest: str) -> None:
        for digest in [d for d, r in self._access.items() if r.get("refresh") == refresh_digest]:
            del self._access[digest]

    def _load_access_token(self, token: str) -> AccessToken | None:
        with self._lock:
            self._purge()
            record = self._access.get(_hash(token))
        if record is None:
            return None
        return AccessToken(
            token=token,
            client_id=record["client_id"],
            scopes=list(record.get("scopes") or []),
            expires_at=int(record["expires_at"]),
            resource=record.get("resource"),
        )

    def _revoke_token(self, token: AccessToken | RefreshToken) -> None:
        digest = _hash(token.token)
        with self._lock:
            record = self._access.get(digest) or self._refresh.get(digest)
            if record is None:
                return
            if digest in self._access:
                refresh_digest = self._access.pop(digest).get("refresh")
                if refresh_digest:
                    self._refresh.pop(refresh_digest, None)
                    self._drop_access_for(refresh_digest)
            else:
                del self._refresh[digest]
                self._drop_access_for(digest)
            self._drop_family(record.get("family"))
            self._save()
        st.log("remote: a session was signed out by Claude")


def _expired(record: dict[str, Any], now: float) -> bool:
    try:
        return float(record.get("expires_at", 0)) <= now
    except (TypeError, ValueError):
        return True


def _cimd_host(url: str) -> str | None:
    """The host of an acceptable Client ID Metadata Document address, else None."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme != "https" or not host or parts.username or parts.password:
        return None
    if parts.fragment or parts.path in ("", "/") or "\\" in url:
        return None
    try:
        ipaddress.ip_address(host)
        return None  # never a bare address
    except ValueError:
        pass
    try:
        port = parts.port  # ValueError for "https://claude.ai:abc/x" or a port over 65535
    except ValueError:
        return None
    if port not in (None, 443):
        return None
    if not any(host == d or host.endswith("." + d) for d in CIMD_ALLOWED_DOMAINS):
        return None
    return host


# --- extra routes and middleware --------------------------------------------------------


def metadata_route(issuer_url: str) -> Route:
    """Authorization-server metadata (RFC 8414) that also advertises CIMD support.

    Replaces the MCP library's own route, which can't say client_id_metadata_document_supported.
    """
    issuer = str(AnyHttpUrl(issuer_url))  # same spelling as the library's resource metadata
    base = issuer.rstrip("/")
    auth_methods = ["client_secret_post", "client_secret_basic", "none"]
    body = {
        "issuer": issuer,
        "authorization_endpoint": base + "/authorize",
        "token_endpoint": base + TOKEN_PATH,
        "registration_endpoint": base + "/register",
        "revocation_endpoint": base + "/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_methods_supported": auth_methods,
        "revocation_endpoint_auth_methods_supported": auth_methods,
        "code_challenge_methods_supported": ["S256"],
        "client_id_metadata_document_supported": True,
    }

    async def handle(request: Request) -> Response:
        return JSONResponse(body, headers={"Cache-Control": "public, max-age=3600"})

    endpoint = CORSMiddleware(
        app=_as_asgi(handle), allow_origins="*", allow_methods=["GET", "OPTIONS"], allow_headers=["mcp-protocol-version"]
    )
    return Route(METADATA_PATH, endpoint=endpoint, methods=["GET", "OPTIONS"])


def _as_asgi(handler: Callable[[Request], Any]) -> ASGIApp:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        response = await handler(Request(scope, receive))
        await response(scope, receive, send)

    return app


class TokenIPGuard:
    """Starlette middleware: /token only answers Anthropic's addresses.

    The address comes from X-Forwarded-For (set by Tailscale Funnel); a request without one
    is refused too. /authorize and /pair are opened in the person's own browser, so they
    aren't limited this way.
    """

    def __init__(self, app: ASGIApp, paths: tuple[str, ...] = (TOKEN_PATH,)) -> None:
        self.app = app
        self.paths = paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path", "").rstrip("/") in self.paths:
            ip = remote_guard.client_ip_from_headers(Headers(scope=scope))
            if not remote_guard.ip_allowed(ip):
                st.log(f"remote: token request refused from {ip} (not Anthropic's address)")
                response = JSONResponse(
                    {"error": "access_denied", "error_description": "Requests are only accepted from Claude's servers."},
                    status_code=403,
                    headers=_NO_STORE,
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


# --- the pages --------------------------------------------------------------------------

_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
_PAGE_HEADERS = {
    **_NO_STORE,
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self' https://claude.ai; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

EXPIRED_TITLE = "This sign-in has expired"
EXPIRED_TEXT = "Go back to Claude and click Connect again."
HOW_TO_TEXT = "Open the peekaboo icon by your clock and choose Remote options, then Connect Claude… to see the code."
# One answer for "wrong code" and "no code showing", so a stranger learns nothing.
WRONG_CODE_TEXT = (
    "That code isn't right, or it has run out. Check the code on your PC and try again. "
    "To see a new code, open the peekaboo icon by your clock and choose Remote options, then Connect Claude…."
)
TOO_MANY_TITLE = "Too many wrong tries"
TOO_MANY_TEXT = "That sign-in was cancelled. Go back to Claude and click Connect again."
NOT_ALLOWED_TEXT = (
    "Claude wasn't connected, because nobody clicked Allow on the PC in time. "
    "Go back to Claude and click Connect to try again."
)

_STYLE = """
body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;max-width:28rem;margin:3rem auto;
padding:0 1rem;color:#222;background:#fafafa;line-height:1.5}
h1{font-size:1.4rem}.note{color:#555}.error{color:#b00020;font-weight:600}
input[name=code]{font-size:1.6rem;letter-spacing:.3em;width:9ch;padding:.3rem .5rem}
button{font-size:1.1rem;padding:.4rem 1.2rem;margin-left:.5rem}
"""


def _html(title: str, body: str) -> str:
    return (
        "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<meta name=\"referrer\" content=\"no-referrer\">"
        f"<title>{html.escape(title)} · peekaboo</title><style>{_STYLE}</style></head>"
        f"<body>{body}</body></html>"
    )


def _page(title: str, text: str, status: int = 200) -> HTMLResponse:
    body = f"<h1>{html.escape(title)}</h1><p>{html.escape(text)}</p>"
    return HTMLResponse(_html(title, body), status_code=status, headers=_PAGE_HEADERS)


def _form_page(request_id: str, client_name: str, error: str = "", status: int = 200) -> HTMLResponse:
    title = "Connect Claude to peekaboo"
    error_html = f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ""
    body = (
        f"<h1>{html.escape(title)}</h1>"
        f"<p>{html.escape(client_name)} wants to see your screen through peekaboo.</p>"
        "<p>Type the 6-digit code shown on your PC.</p>"
        f'<p class="note">{html.escape(HOW_TO_TEXT)}</p>'
        f"{error_html}"
        f'<form method="post" action="{PAIR_PATH}">'
        f'<input type="hidden" name="request" value="{html.escape(request_id, quote=True)}">'
        '<label for="code">Code: </label>'
        '<input id="code" name="code" inputmode="numeric" autocomplete="one-time-code" '
        'pattern="[0-9 ]*" maxlength="8" required autofocus>'
        '<button type="submit">Connect</button>'
        "</form>"
        '<p class="note">After that, click Allow in the window that opens on your PC.</p>'
    )
    return HTMLResponse(_html(title, body), status_code=status, headers=_PAGE_HEADERS)


async def _read_form(request: Request) -> dict[str, str] | None:
    """A small url-encoded form body, or None if it's too big."""
    length = request.headers.get("content-length")
    if length is not None:
        try:
            if int(length) > PAIR_BODY_LIMIT:
                return None
        except ValueError:
            return None
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > PAIR_BODY_LIMIT:
            return None
    parsed = parse_qs(bytes(body).decode("utf-8", errors="replace"), keep_blank_values=True)
    return {key: values[0] for key, values in parsed.items() if values}
