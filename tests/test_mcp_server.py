import anyio
from mcp.server.fastmcp import Image
from mcp.shared.memory import create_connected_server_and_client_session

from peekaboo import capture, mcp_server
from peekaboo import settings as st


def fake_take(monitor, settings):
    shots = [
        capture.Shot(1, True, (2560, 1440), (1568, 882), 0, b"\x89PNG fake", "png"),
        capture.Shot(2, False, (1920, 1080), (1568, 882), 1, b"\xff\xd8 fake", "jpeg"),
    ]
    return shots if monitor == 0 else [shots[monitor - 1]]


def test_refuses_when_tray_not_running():
    assert mcp_server.build_response(0, fake_take) == mcp_server.NOT_RUNNING_MESSAGE


def test_refuses_when_paused():
    st.write_heartbeat()
    st.save_settings({"paused": True})
    assert mcp_server.build_response(0, fake_take) == mcp_server.PAUSED_MESSAGE


def test_returns_one_image_per_monitor():
    st.write_heartbeat()
    parts = mcp_server.build_response(0, fake_take)
    images = [p for p in parts if isinstance(p, Image)]
    assert len(images) == 2
    assert "2 monitor(s)" in parts[0]
    assert any("blacked out" in p for p in parts if isinstance(p, str))
    assert st.last_capture_time() > 0


def test_bad_monitor_number():
    st.write_heartbeat()

    def take(monitor, settings):
        raise capture.MonitorChoiceError("There is no monitor 5.")

    assert mcp_server.build_response(5, take) == "There is no monitor 5."


def test_over_the_protocol(monkeypatch):
    st.write_heartbeat()
    monkeypatch.setattr(capture, "take", fake_take)
    monkeypatch.setattr(mcp_server.build_response, "__defaults__", (0, fake_take, True))

    async def run():
        async with create_connected_server_and_client_session(mcp_server.mcp._mcp_server) as client:
            tools = await client.list_tools()
            assert [t.name for t in tools.tools] == ["look_at_screen"]
            assert "what I just wrote" in tools.tools[0].description
            result = await client.call_tool("look_at_screen", {})
            kinds = [c.type for c in result.content]
            assert kinds.count("image") == 2
            assert {c.mimeType for c in result.content if c.type == "image"} == {"image/png", "image/jpeg"}
            one = await client.call_tool("look_at_screen", {"monitor": 2})
            assert [c.type for c in one.content].count("image") == 1

    anyio.run(run)
