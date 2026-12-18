import base64
import hashlib
import json
import secrets
import socket
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from mcp.server.fastmcp import Image
from starlette.testclient import TestClient

from peekaboo import capture, mcp_server, remote_guard
from peekaboo import settings as st
from peekaboo.remote_auth import CLAUDE_CALLBACK
from peekaboo.remote_server import RemoteServer

BASE = "http://127.0.0.1:8765"
ANTHROPIC_IP = {"X-Forwarded-For": "160.79.104.10"}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def fake_take(monitor, settings):
    shots = [
        capture.Shot(1, True, (2560, 1440), (1568, 882), 0, b"\x89PNG fake", "png"),
        capture.Shot(2, False, (1920, 1080), (1568, 882), 0, b"\xff\xd8 fake", "jpeg"),
    ]
    return shots if monitor == 0 else [shots[monitor - 1]]


class Allow:
    def __init__(self, answer=True):
        self.answer = answer
        self.asked = []

    def __call__(self, name):
        self.asked.append(name)
        return self.answer


@pytest.fixture
def looks(monkeypatch):
    """Screenshots without a screen; the guard always says yes; records looks."""
    st.write_heartbeat()
    original = mcp_server.build_response
    calls = {"records": [], "build": []}

    def build(monitor=0, take=None, record=True):
        calls["build"].append(record)
        return original(monitor, fake_take, record)

    monkeypatch.setattr(mcp_server, "build_response", build)
    monkeypatch.setattr(remote_guard, "check_remote_look", lambda ip, now=None: None)
    monkeypatch.setattr(
        remote_guard, "record_remote_look", lambda n, client="Claude": calls["records"].append((n, client))
    )
    return calls


def pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def register(client, redirect=CLAUDE_CALLBACK):
    return client.post(
        "/register",
        json={
            "client_name": "Claude",
            "redirect_uris": [redirect],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )


def start_sign_in(client, client_id, challenge, state="xyz", redirect=CLAUDE_CALLBACK):
    response = client.get(
        "/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": redirect,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
            "resource": BASE + "/mcp",
        },
    )
    return response


def pair_request_id(response):
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith("/pair?request=")
    return parse_qs(urlsplit(location).query)["request"][0]


def sign_in(server, client, allow=True):
    """Full sign-in; returns (client_id, token response)."""
    client_id = register(client).json()["client_id"]
    verifier, challenge = pkce()
    request_id = pair_request_id(start_sign_in(client, client_id, challenge))
    code = server.new_pairing_code()
    response = client.post("/pair", data={"request": request_id, "code": code})
    assert response.status_code == 303
    target = urlsplit(response.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == CLAUDE_CALLBACK
    query = parse_qs(target.query)
    assert query["state"] == ["xyz"]
    tokens = client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": query["code"][0],
            "redirect_uri": CLAUDE_CALLBACK,
            "client_id": client_id,
            "code_verifier": verifier,
        },
        headers=ANTHROPIC_IP,
    )
    assert tokens.status_code == 200, tokens.text
    return client_id, tokens.json()


def mcp_call(client, token, method, params=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    headers = dict(MCP_HEADERS, **ANTHROPIC_IP)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return client.post("/mcp", content=json.dumps(body), headers=headers)


@pytest.fixture
def server():
    return RemoteServer(Allow(), port=8765)


def test_urls():
    s = RemoteServer(Allow(), public_url="https://pc.tail1234.ts.net/")
    assert s.local_url == "http://127.0.0.1:8765"
    assert s.public_url == "https://pc.tail1234.ts.net"
    assert s.connector_url == "https://pc.tail1234.ts.net/mcp"
    assert not s.running
    local = RemoteServer(Allow(), public_url="")
    assert local.public_url == "" and local.connector_url == ""
    assert RemoteServer(Allow(), public_url="http://plain.example").public_url == ""


def test_metadata_endpoints(server):
    with TestClient(server.app, base_url=BASE) as client:
        meta = client.get("/.well-known/oauth-authorization-server").json()
        assert meta["client_id_metadata_document_supported"] is True
        assert meta["code_challenge_methods_supported"] == ["S256"]
        assert meta["token_endpoint"] == BASE + "/token"
        assert meta["registration_endpoint"] == BASE + "/register"
        resource = client.get("/.well-known/oauth-protected-resource/mcp").json()
        assert resource["resource"] == BASE + "/mcp"
        assert resource["authorization_servers"] == [meta["issuer"]]


def test_mcp_needs_a_token(server):
    with TestClient(server.app, base_url=BASE) as client:
        response = mcp_call(client, None, "tools/list")
        assert response.status_code == 401
        assert "oauth-protected-resource/mcp" in response.headers["www-authenticate"]
        assert mcp_call(client, "made-up", "tools/list").status_code == 401


def test_full_sign_in_and_look(looks, peekaboo_home):
    seen = []
    allow = Allow()
    server = RemoteServer(allow, on_remote_look=seen.append)
    with TestClient(server.app, base_url=BASE, follow_redirects=False) as client:
        client_id = register(client).json()["client_id"]
        verifier, challenge = pkce()
        request_id = pair_request_id(start_sign_in(client, client_id, challenge))
        pair_page = client.get(f"/pair?request={request_id}")
        assert pair_page.status_code == 200
        assert "Connect Claude…" in pair_page.text
        assert "<script" not in pair_page.text
        assert "frame-ancestors 'none'" in pair_page.headers["content-security-policy"]

        code = server.new_pairing_code()
        wrong = "000000" if code != "000000" else "111111"
        page = client.post("/pair", data={"request": request_id, "code": wrong})
        assert page.status_code == 400 and "Check the code on your PC" in page.text
        assert allow.asked == []

        page = client.post("/pair", data={"request": request_id, "code": code})
        assert page.status_code == 303
        assert allow.asked == ["Claude"]
        query = parse_qs(urlsplit(page.headers["location"]).query)

        # The code only works with the right PKCE verifier.
        bad = client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": query["code"][0],
                "redirect_uri": CLAUDE_CALLBACK,
                "client_id": client_id,
                "code_verifier": "x" * 50,
            },
            headers=ANTHROPIC_IP,
        )
        assert bad.status_code == 400
        tokens = client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": query["code"][0],
                "redirect_uri": CLAUDE_CALLBACK,
                "client_id": client_id,
                "code_verifier": verifier,
            },
            headers=ANTHROPIC_IP,
        ).json()
        assert tokens["token_type"] == "Bearer" and tokens["expires_in"] == 3600
        assert server.connected_clients() == ["Claude"]

        # Codes are single use.
        again = client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": query["code"][0],
                "redirect_uri": CLAUDE_CALLBACK,
                "client_id": client_id,
                "code_verifier": verifier,
            },
            headers=ANTHROPIC_IP,
        )
        assert again.status_code == 400

        listed = mcp_call(client, tokens["access_token"], "tools/list")
        assert listed.status_code == 200, listed.text
        tools = listed.json()["result"]["tools"]
        assert [t["name"] for t in tools] == ["look_at_screen"]
        assert "what I just wrote" in tools[0]["description"]
        assert tools[0]["annotations"]["readOnlyHint"] is True

        result = mcp_call(client, tokens["access_token"], "tools/call", {"name": "look_at_screen", "arguments": {}})
        assert result.status_code == 200, result.text
        content = result.json()["result"]["content"]
        assert [c["type"] for c in content].count("image") == 2
        assert seen == [2]
        assert looks["records"] == [(2, "Claude")]
        assert looks["build"] == [False]  # no local amber blink
        assert st.last_capture_time() == 0.0

        one = mcp_call(client, tokens["access_token"], "tools/call", {"name": "look_at_screen", "arguments": {"monitor": 2}})
        assert [c["type"] for c in one.json()["result"]["content"]].count("image") == 1
        assert seen == [2, 1]

    text = (peekaboo_home / "remote_auth.json").read_text(encoding="utf-8")
    assert tokens["access_token"] not in text and tokens["refresh_token"] not in text
    log = (peekaboo_home / "peekaboo.log").read_text(encoding="utf-8")
    assert code not in log and tokens["access_token"] not in log and query["code"][0] not in log


def test_refused_look_returns_message_and_hook_errors_are_harmless(looks, monkeypatch):
    def broken_hook(n):
        raise RuntimeError("tray hiccup")

    server = RemoteServer(Allow(), on_remote_look=broken_hook)
    seen_ips = []

    with TestClient(server.app, base_url=BASE, follow_redirects=False) as client:
        _, tokens = sign_in(server, client)
        result = mcp_call(client, tokens["access_token"], "tools/call", {"name": "look_at_screen", "arguments": {}})
        assert [c["type"] for c in result.json()["result"]["content"]].count("image") == 2

        def refuse(ip, now=None):
            seen_ips.append(ip)
            return remote_guard.LOCKED_MESSAGE

        monkeypatch.setattr(remote_guard, "check_remote_look", refuse)
        result = mcp_call(client, tokens["access_token"], "tools/call", {"name": "look_at_screen", "arguments": {}})
        content = result.json()["result"]["content"]
        assert content == [{"type": "text", "text": remote_guard.LOCKED_MESSAGE}]
    assert seen_ips == ["160.79.104.10"]
    assert len(looks["records"]) == 1


def test_not_allowed_on_the_pc_gives_no_code():
    allow = Allow(answer=False)
    server = RemoteServer(allow)
    with TestClient(server.app, base_url=BASE, follow_redirects=False) as client:
        client_id = register(client).json()["client_id"]
        _, challenge = pkce()
        request_id = pair_request_id(start_sign_in(client, client_id, challenge))
        page = client.post("/pair", data={"request": request_id, "code": server.new_pairing_code()})
        assert page.status_code == 403
        assert "Not connected" in page.text
        assert "location" not in page.headers
        assert allow.asked == ["Claude"]
        # The sign-in request is used up.
        page = client.post("/pair", data={"request": request_id, "code": server.new_pairing_code()})
        assert page.status_code == 400
    assert server.connected_clients() == []


def test_pair_page_without_code_or_request():
    allow = Allow()
    server = RemoteServer(allow)
    with TestClient(server.app, base_url=BASE, follow_redirects=False) as client:
        assert client.get("/pair?request=<script>").status_code == 400
        client_id = register(client).json()["client_id"]
        _, challenge = pkce()
        request_id = pair_request_id(start_sign_in(client, client_id, challenge))
        page = client.post("/pair", data={"request": request_id, "code": "123456"})
        assert page.status_code == 400 and "no code showing" in page.text
        code = server.new_pairing_code()
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(5):
            page = client.post("/pair", data={"request": request_id, "code": wrong})
        assert "Too many wrong tries" in page.text
        page = client.post("/pair", data={"request": request_id, "code": code})
        assert page.status_code == 400
    assert allow.asked == []


def test_refresh_tokens_rotate(server):
    with TestClient(server.app, base_url=BASE, follow_redirects=False) as client:
        client_id, tokens = sign_in(server, client)

        def refresh(token):
            return client.post(
                "/token",
                data={"grant_type": "refresh_token", "refresh_token": token, "client_id": client_id},
                headers=ANTHROPIC_IP,
            )

        new = refresh(tokens["refresh_token"])
        assert new.status_code == 200, new.text
        new = new.json()
        assert new["refresh_token"] != tokens["refresh_token"]
        assert new["access_token"] != tokens["access_token"]
        assert refresh(tokens["refresh_token"]).status_code == 400  # old one is used up
        assert mcp_call(client, tokens["access_token"], "tools/list").status_code == 401
        assert mcp_call(client, new["access_token"], "tools/list").status_code == 200
        assert refresh(new["refresh_token"]).status_code == 200


def test_disconnect_all_kills_tokens(server):
    with TestClient(server.app, base_url=BASE, follow_redirects=False) as client:
        client_id, tokens = sign_in(server, client)
        assert mcp_call(client, tokens["access_token"], "tools/list").status_code == 200
        assert server.disconnect_all() == 1
        assert server.connected_clients() == []
        assert mcp_call(client, tokens["access_token"], "tools/list").status_code == 401
        refreshed = client.post(
            "/token",
            data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id},
            headers=ANTHROPIC_IP,
        )
        assert refreshed.status_code == 400


def test_other_redirect_uri_refused(server):
    with TestClient(server.app, base_url=BASE, follow_redirects=False) as client:
        assert register(client, "https://evil.example/callback").status_code == 400
        client_id = register(client).json()["client_id"]
        _, challenge = pkce()
        response = start_sign_in(client, client_id, challenge, redirect="https://evil.example/callback")
        assert response.status_code == 400
        assert "location" not in response.headers


def test_token_endpoint_only_answers_anthropic(server):
    with TestClient(server.app, base_url=BASE, follow_redirects=False) as client:
        refused = client.post(
            "/token",
            data={"grant_type": "refresh_token", "refresh_token": "x", "client_id": "y"},
            headers={"X-Forwarded-For": "203.0.113.7"},
        )
        assert refused.status_code == 403
        assert refused.json()["error"] == "access_denied"
        passed = client.post(
            "/token",
            data={"grant_type": "refresh_token", "refresh_token": "x", "client_id": "y"},
            headers=ANTHROPIC_IP,
        )
        assert passed.status_code != 403
        # The sign-in pages come from the person's own browser, so no address check there.
        assert client.get("/pair?request=x", headers={"X-Forwarded-For": "203.0.113.7"}).status_code == 400


def test_cimd_client_signs_in(monkeypatch):
    url = "https://claude.ai/oauth/claude-mcp-client-metadata"
    server = RemoteServer(Allow())
    doc = {
        "client_id": url,
        "client_name": "Claude",
        "redirect_uris": [CLAUDE_CALLBACK],
        "token_endpoint_auth_method": "none",
    }
    server.auth.cimd_transport = httpx.MockTransport(lambda request: httpx.Response(200, json=doc))
    with TestClient(server.app, base_url=BASE, follow_redirects=False) as client:
        verifier, challenge = pkce()
        request_id = pair_request_id(start_sign_in(client, url, challenge))
        page = client.post("/pair", data={"request": request_id, "code": server.new_pairing_code()})
        assert page.status_code == 303
        code = parse_qs(urlsplit(page.headers["location"]).query)["code"][0]
        tokens = client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": CLAUDE_CALLBACK,
                "client_id": url,
                "code_verifier": verifier,
            },
            headers=ANTHROPIC_IP,
        )
        assert tokens.status_code == 200, tokens.text
    assert server.connected_clients() == ["Claude"]


def test_public_host_is_accepted(looks):
    server = RemoteServer(Allow(), public_url="https://pc.tail1234.ts.net")
    with TestClient(server.app, base_url="https://pc.tail1234.ts.net", follow_redirects=False) as client:
        meta = client.get("/.well-known/oauth-authorization-server").json()
        assert meta["issuer"].startswith("https://pc.tail1234.ts.net")
        client_id = register(client).json()["client_id"]
        verifier, challenge = pkce()
        response = client.get(
            "/authorize",
            params={
                "client_id": client_id,
                "redirect_uri": CLAUDE_CALLBACK,
                "response_type": "code",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "s",
                "resource": "https://pc.tail1234.ts.net/mcp",
            },
        )
        request_id = pair_request_id(response)
        page = client.post("/pair", data={"request": request_id, "code": server.new_pairing_code()})
        code = parse_qs(urlsplit(page.headers["location"]).query)["code"][0]
        tokens = client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": CLAUDE_CALLBACK,
                "client_id": client_id,
                "code_verifier": verifier,
            },
            headers=ANTHROPIC_IP,
        ).json()
        assert mcp_call(client, tokens["access_token"], "tools/list").status_code == 200


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_real_server_starts_and_stops():
    port = _free_port()
    server = RemoteServer(Allow(), port=port)
    server.start()
    try:
        assert server.running
        with httpx.Client(trust_env=False, timeout=5) as http:
            meta = http.get(f"http://127.0.0.1:{port}/.well-known/oauth-authorization-server")
            assert meta.status_code == 200
            assert http.post(f"http://127.0.0.1:{port}/mcp", json={}).status_code == 401
    finally:
        server.stop()
    assert not server.running
    # It can start again after a stop.
    server.start()
    try:
        with httpx.Client(trust_env=False, timeout=5) as http:
            assert http.get(f"http://127.0.0.1:{port}/.well-known/oauth-authorization-server").status_code == 200
    finally:
        server.stop()


def test_port_in_use_gives_clear_error():
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    port = blocker.getsockname()[1]
    try:
        server = RemoteServer(Allow(), port=port)
        with pytest.raises(RuntimeError, match="already in use"):
            server.start()
        assert not server.running
    finally:
        blocker.close()
