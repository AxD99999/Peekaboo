import anyio
from mcp.server.fastmcp import Image
from mcp.shared.memory import create_connected_server_and_client_session

from peekaboo import capture, mcp_server
from peekaboo import settings as st


def fake_take(want, settings):
    shots = [
        capture.Shot("Monitor 1", (2560, 1440), (1568, 882), 0, b"\x89PNG fake", "png"),
        capture.Shot("Monitor 2", (1920, 1080), (1568, 882), 1, b"\xff\xd8 fake", "jpeg"),
    ]
    return capture.Look(shots if want.monitor == 0 else [shots[want.monitor - 1]],
                        ["The user has 2 monitor(s)."])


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

    def take(want, settings):
        raise capture.LookError("There is no monitor 5.")

    assert mcp_server.build_response(5, take) == "There is no monitor 5."


def test_over_the_protocol(monkeypatch):
    st.write_heartbeat()
    monkeypatch.setattr(capture, "take", fake_take)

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


def test_pausing_during_the_look_stops_it():
    st.write_heartbeat()

    def take(want, settings):
        st.save_settings({"paused": True})
        return fake_take(want, settings)

    assert mcp_server.build_response(0, take) == mcp_server.PAUSED_MESSAGE
    assert st.recent_looks() == []


def test_hiding_an_app_during_the_look_stops_it():
    st.write_heartbeat()

    def take(want, settings):
        st.save_settings({"hidden_apps": ["bank.exe"]})
        return fake_take(want, settings)

    assert "thrown away" in mcp_server.build_response(0, take)


def test_unreadable_settings_mean_no_look():
    st.write_heartbeat()
    (st.data_dir() / "settings.json").write_text("{oops", encoding="utf-8")
    assert mcp_server.build_response(0, fake_take) == mcp_server.UNREADABLE_MESSAGE


def test_text_comes_along_unless_turned_off(monkeypatch):
    from peekaboo import screen_text, winapi

    st.write_heartbeat()
    monkeypatch.setattr(screen_text, "read", lambda hwnd: screen_text.ScreenText("teh cat", True))

    def take(want, settings):
        look = fake_take(want, settings)
        look.focus = winapi.Window(5, "notepad.exe", "Letter", (0, 0, 1, 1))
        return look

    assert mcp_server.build_response(0, take)[-1].endswith("teh cat")
    st.save_settings({"read_text": False})
    assert "teh cat" not in str(mcp_server.build_response(0, take))


def test_looks_are_listed_without_titles():
    st.write_heartbeat()
    mcp_server.build_response(0, fake_take, window="Letter to mum")
    mcp_server.build_response(1, fake_take)
    assert [(k["what"], k["pictures"]) for k in st.recent_looks()] == [("one monitor", 1), ("one window", 2)]
    assert "mum" not in (st.data_dir() / st.LOOKS_FILE).read_text()


def test_tidy_text():
    from peekaboo.screen_text import tidy

    assert tidy("a  \r\nb\x00\r\r\r\nc\ufffc\n") == "a\nb\n\nc"
    assert tidy("x" * 50, 10).startswith("x" * 10 + "\n[cut")
