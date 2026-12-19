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


def test_ten_wrong_tries_cancel_the_code():
    assert remote_auth.PAIRING_MAX_WRONG == 10
    codes = PairingCodes()
    code = codes.new_code()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(9):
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
        "https://claude.ai:abc/x",
        "https://claude.ai:99999/x",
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


# --- registration cap -------------------------------------------------------------------


def _sign_in_params():
    return AuthorizationParams(
        state="s",
        scopes=None,
        code_challenge="x" * 43,
        redirect_uri=AnyUrl(CLAUDE_CALLBACK),
        redirect_uri_provided_explicitly=True,
        resource=None,
    )


def test_registration_keeps_at_most_20_token_less_clients():
    auth = PeekabooAuth(lambda name: True)

    async def run():
        await auth.provider.register_client(_client(client_id="connected"))
        auth._issue(await auth.provider.get_client("connected"), [], None)
        await auth.provider.register_client(_client(client_id="busy"))
        await auth.provider.authorize(await auth.provider.get_client("busy"), _sign_in_params())
        for i in range(25):
            await auth.provider.register_client(_client(client_id=f"c{i}"))

    anyio.run(run)
    ids = set(auth._clients)
    assert "connected" in ids and "busy" in ids  # never dropped
    tokenless = ids - {"connected"}
    assert len(tokenless) == remote_auth.MAX_CLIENTS == 20
    assert {f"c{i}" for i in range(6)}.isdisjoint(ids)  # the oldest spare ones went first
    assert {f"c{i}" for i in range(6, 25)} <= ids


def test_registration_refused_when_every_spare_client_is_mid_sign_in():
    auth = PeekabooAuth(lambda name: True)

    async def run():
        for i in range(remote_auth.MAX_CLIENTS):
            await auth.provider.register_client(_client(client_id=f"c{i}"))
            await auth.provider.authorize(await auth.provider.get_client(f"c{i}"), _sign_in_params())
        with pytest.raises(RegistrationError):
            await auth.provider.register_client(_client(client_id="one-too-many"))

    anyio.run(run)
    assert "one-too-many" not in auth._clients
    assert len(auth._clients) == remote_auth.MAX_CLIENTS


def test_old_tokens_without_family_still_work_and_rotate(peekaboo_home):
    auth = PeekabooAuth(lambda name: True)

    async def run():
        await auth.provider.register_client(_client())
        return auth._issue(await auth.provider.get_client("abc"), [], None)

    token = anyio.run(run)
    path = peekaboo_home / "remote_auth.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for table in ("access_tokens", "refresh_tokens"):
        for record in data[table].values():
            del record["family"]
    path.write_text(json.dumps(data), encoding="utf-8")

    again = PeekabooAuth(lambda name: True)

    async def rotate():
        client = await again.provider.get_client("abc")
        refresh = await again.provider.load_refresh_token(client, token.refresh_token)
        new = await again.provider.exchange_refresh_token(client, refresh, [])
        assert await again.provider.load_access_token(token.access_token) is None
        # Replaying the old one signs out the new pair too.
        assert await again.provider.load_refresh_token(client, token.refresh_token) is None
        assert await again.provider.load_access_token(new.access_token) is None

    anyio.run(rotate)
