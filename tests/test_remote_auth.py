import json

import anyio
import httpx
import pytest
from mcp.server.auth.provider import AuthorizationParams, AuthorizeError, RegistrationError
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from peekaboo import remote_auth
from peekaboo import settings as st
from peekaboo.remote_auth import CLAUDE_CALLBACK, PairingCodes, PeekabooAuth

CIMD_URL = "https://claude.ai/oauth/claude-mcp-client-metadata"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


# --- pairing codes ----------------------------------------------------------------------


def test_pairing_code_is_six_digits_and_single_use():
    codes = PairingCodes()
    assert not codes.active()
    code = codes.new_code()
    assert len(code) == 6 and code.isdigit()
    assert codes.active()
    assert codes.check(code)
    assert not codes.active()
    assert not codes.check(code)


def test_pairing_code_expires_after_five_minutes():
    clock = Clock()
    codes = PairingCodes(clock=clock)
    code = codes.new_code()
    clock.now += 299
    assert codes.active()
    clock.now += 2
    assert not codes.active()
    assert not codes.check(code)


def test_five_wrong_tries_cancel_the_code():
    codes = PairingCodes()
    code = codes.new_code()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(4):
        assert not codes.check(wrong)
    assert codes.active()
    assert not codes.check(wrong)
    assert not codes.active()
    assert not codes.check(code)


def test_new_code_replaces_old_one_and_spaces_are_ignored():
    codes = PairingCodes()
    first = codes.new_code()
    second = codes.new_code()
    if first != second:
        assert not codes.check(first)
    assert codes.check(f" {second[:3]} {second[3:]} ")


# --- registration and clients -----------------------------------------------------------


def _client(redirect=CLAUDE_CALLBACK, client_id="abc", name="Claude"):
    return OAuthClientInformationFull(
        client_id=client_id,
        client_name=name,
        redirect_uris=[AnyUrl(redirect)],
        token_endpoint_auth_method="none",
    )


def test_registration_only_accepts_claude_callback():
    auth = PeekabooAuth(lambda name: True)

    async def run():
        with pytest.raises(RegistrationError):
            await auth.provider.register_client(_client("https://evil.example/cb"))
        await auth.provider.register_client(_client())
        assert (await auth.provider.get_client("abc")).client_name == "Claude"
        assert await auth.provider.get_client("nope") is None

    anyio.run(run)


def test_clients_and_tokens_survive_restart_hashed(peekaboo_home):
    auth = PeekabooAuth(lambda name: True)

    async def run():
        await auth.provider.register_client(_client())
        client = await auth.provider.get_client("abc")
        token = auth._issue(client, [], None)
        return token

    token = anyio.run(run)
    text = (peekaboo_home / "remote_auth.json").read_text(encoding="utf-8")
    assert token.access_token not in text
    assert token.refresh_token not in text
    again = PeekabooAuth(lambda name: True)
    assert again.connected_clients() == ["Claude"]
    assert anyio.run(again.provider.load_access_token, token.access_token) is not None


def test_authorize_refuses_other_redirect_and_other_resource():
    auth = PeekabooAuth(lambda name: True, resource_url="https://pc.example.ts.net/mcp")
    client = _client()

    def params(redirect=CLAUDE_CALLBACK, resource=None):
        return AuthorizationParams(
            state="s",
            scopes=None,
            code_challenge="x" * 43,
            redirect_uri=AnyUrl(redirect),
            redirect_uri_provided_explicitly=True,
            resource=resource,
        )

    async def run():
        with pytest.raises(AuthorizeError):
            await auth.provider.authorize(client, params("https://evil.example/cb"))
        with pytest.raises(AuthorizeError):
            await auth.provider.authorize(client, params(resource="https://other.example/mcp"))
        url = await auth.provider.authorize(client, params(resource="https://pc.example.ts.net/mcp/"))
        assert url.startswith("/pair?request=")

    anyio.run(run)


# --- client ID metadata documents -------------------------------------------------------


def _cimd_transport(doc, status=200, calls=None):
    def handler(request):
        if calls is not None:
            calls.append(str(request.url))
        body = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
        return httpx.Response(status, content=body, headers={"content-type": "application/json"})

    return httpx.MockTransport(handler)


def _doc(**changes):
    doc = {
        "client_id": CIMD_URL,
        "client_name": "Claude",
        "redirect_uris": [CLAUDE_CALLBACK],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    doc.update(changes)
    return doc


def test_cimd_client_is_fetched_checked_and_cached():
    calls = []
    auth = PeekabooAuth(lambda name: True)
    auth.cimd_transport = _cimd_transport(_doc(), calls=calls)
    client = anyio.run(auth.provider.get_client, CIMD_URL)
    assert client is not None
    assert client.client_id == CIMD_URL
    assert [str(u) for u in client.redirect_uris] == [CLAUDE_CALLBACK]
    assert client.token_endpoint_auth_method == "none"
    assert anyio.run(auth.provider.get_client, CIMD_URL) is not None
    assert len(calls) == 1  # cached


@pytest.mark.parametrize(
    "doc,status",
    [
        (_doc(client_id="https://claude.ai/other"), 200),
        (_doc(redirect_uris=["https://evil.example/cb"]), 200),
        (_doc(), 404),
        (b"not json", 200),
        (b"{" + b" " * (remote_auth.CIMD_MAX_BYTES + 10) + b"}", 200),
    ],
)
def test_cimd_bad_documents_refused(doc, status):
    auth = PeekabooAuth(lambda name: True)
    auth.cimd_transport = _cimd_transport(doc, status)
    assert anyio.run(auth.provider.get_client, CIMD_URL) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/client.json",
        "https://192.168.1.1/client.json",
        "https://claude.ai.evil.example/x",
        "https://claude.ai/",
        "https://claude.ai:8443/x",
        "https://user@claude.ai/x",
    ],
)
def test_cimd_only_fetched_from_claude_sites(url):
    calls = []
    auth = PeekabooAuth(lambda name: True)
    auth.cimd_transport = _cimd_transport(_doc(client_id=url), calls=calls)
    assert anyio.run(auth.provider.get_client, url) is None
    assert calls == []


# --- disconnect -------------------------------------------------------------------------


def test_disconnect_all_drops_tokens_and_counts_clients():
    auth = PeekabooAuth(lambda name: True)

    async def run():
        await auth.provider.register_client(_client(client_id="a", name="Claude"))
        await auth.provider.register_client(_client(client_id="b", name="Other"))
        a = await auth.provider.get_client("a")
        b = await auth.provider.get_client("b")
        t1 = auth._issue(a, [], None)
        auth._issue(a, [], None)
        auth._issue(b, [], None)
        return t1

    t1 = anyio.run(run)
    assert sorted(auth.connected_clients()) == ["Claude", "Other"]
    assert auth.disconnect_all() == 2
    assert auth.connected_clients() == []
    assert anyio.run(auth.provider.load_access_token, t1.access_token) is None
    assert PeekabooAuth(lambda name: True).connected_clients() == []
    log = (st.data_dir() / "peekaboo.log").read_text(encoding="utf-8")
    assert t1.access_token not in log
