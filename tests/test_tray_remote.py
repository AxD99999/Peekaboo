"""Remote access in the tray app, tested without a screen.

pystray, pynput and tkinter aren't usable here, so small stand-ins replace them for these
tests only, and fake remote_server / tailscale / remote_guard / remote_auth modules stand
in for the real ones.
"""

import sys
import threading
import time
import types

import pytest

import peekaboo
from peekaboo import icons
from peekaboo import settings as st

# ----- stand-ins for the GUI libraries -----


class FakeIcon:
    def __init__(self, name, icon, title, menu=None):
        self.icon, self.title, self.menu = icon, title, menu
        self.notes: list[str] = []
        self.stopped = False
        self.visible = False

    def notify(self, text, title=None):
        self.notes.append(text)

    def update_menu(self):
        pass

    def stop(self):
        self.stopped = True


class FakeMenuItem:
    def __init__(self, text, action, default=False, checked=None, enabled=True, **_):
        self.text, self.action, self.checked, self.enabled = text, action, checked, enabled

    def label(self):
        return self.text(self) if callable(self.text) else self.text

    def is_enabled(self):
        return self.enabled(self) if callable(self.enabled) else self.enabled

    def is_checked(self):
        return bool(self.checked(self)) if callable(self.checked) else bool(self.checked)


class FakeMenu:
    SEPARATOR = object()

    def __init__(self, *items):
        self.items = items


class FakeHotKeys:
    def __init__(self, mapping):
        pass

    def start(self):
        pass

    def stop(self):
        pass


def _stub_modules():
    pystray = types.ModuleType("pystray")
    pystray.Icon, pystray.MenuItem, pystray.Menu = FakeIcon, FakeMenuItem, FakeMenu
    pynput = types.ModuleType("pynput")
    keyboard = types.ModuleType("pynput.keyboard")
    keyboard.GlobalHotKeys = FakeHotKeys
    pynput.keyboard = keyboard
    tkinter = types.ModuleType("tkinter")
    ttk = types.ModuleType("tkinter.ttk")
    tkinter.ttk = ttk
    return {"pystray": pystray, "pynput": pynput, "pynput.keyboard": keyboard,
            "tkinter": tkinter, "tkinter.ttk": ttk}


# ----- fake remote modules -----


class FakeServer:
    instances: list["FakeServer"] = []
    fail = False

    def __init__(self, ask_allow, on_remote_look=None, port=None, public_url=None, auth_store=None):
        self.ask_allow, self.on_remote_look = ask_allow, on_remote_look
        self.port, self.public_url = port, public_url or ""
        self.running = False
        self.stopped = False
        FakeServer.instances.append(self)

    def start(self):
        if FakeServer.fail:
            raise OSError("port in use")
        self.running = True

    def stop(self):
        self.running = False
        self.stopped = True

    @property
    def connector_url(self):
        return self.public_url + "/mcp" if self.public_url else ""

    def new_pairing_code(self):
        return "123456"

    def disconnect_all(self):
        return 2


class FakeTailscale(types.ModuleType):
    def __init__(self):
        super().__init__("peekaboo.tailscale")
        self.installed = True
        self.url = "https://pc.tail1234.ts.net"
        self.active = False
        self.started: list[int] = []
        self.stopped: list[int] = []

    def find_tailscale(self):
        return "C:\\Program Files\\Tailscale\\tailscale.exe" if self.installed else None

    def funnel_url(self):
        return self.url

    def funnel_active(self, port):
        return self.active

    def start_funnel(self, port):
        self.started.append(port)
        self.active = True
        return True, "Tailscale Funnel is on."

    def stop_funnel(self, port):
        self.stopped.append(port)
        self.active = False
        return True, "Tailscale Funnel is off."


@pytest.fixture
def env(monkeypatch):
    for name, module in _stub_modules().items():
        monkeypatch.setitem(sys.modules, name, module)
    for name in ("tray", "dialogs"):
        monkeypatch.delitem(sys.modules, f"peekaboo.{name}", raising=False)
        monkeypatch.delattr(peekaboo, name, raising=False)

    FakeServer.instances = []
    FakeServer.fail = False
    server_mod = types.ModuleType("peekaboo.remote_server")
    server_mod.RemoteServer = FakeServer
    ts = FakeTailscale()
    guard = types.ModuleType("peekaboo.remote_guard")
    guard.recent_remote_looks = lambda limit=20: [{"time": 1.0, "monitors": 2}]
    for name, module in (("remote_server", server_mod), ("tailscale", ts), ("remote_guard", guard)):
        monkeypatch.setitem(sys.modules, f"peekaboo.{name}", module)

    import peekaboo.tray as tray

    yield types.SimpleNamespace(tray=tray, ts=ts)

    for name in ("tray", "dialogs"):
        sys.modules.pop(f"peekaboo.{name}", None)
        if hasattr(peekaboo, name):
            delattr(peekaboo, name)


def make_app(env, monkeypatch):
    app = env.tray.TrayApp()
    monkeypatch.setattr(app, "_in_background", lambda work: work())
    monkeypatch.setattr(app, "_in_dialog", lambda work: work())
    return app


def menu_item(app, label):
    for item in app.icon.menu.items:
        if isinstance(item, FakeMenuItem) and item.label() == label:
            return item
    raise AssertionError(f"no menu item {label!r}")


def same_image(a, b):
    return a.size == b.size and a.tobytes() == b.tobytes()


# ----- tests -----


def test_off_on_fresh_install(env, monkeypatch):
    assert st.load_settings()["remote_enabled"] is False
    app = make_app(env, monkeypatch)
    assert not app.remote_on()
    assert FakeServer.instances == []
    toggle = menu_item(app, "Remote access (Claude in the cloud)")
    assert not toggle.is_checked()
    assert not menu_item(app, "Connect Claude…").is_enabled()
    for label in ("Copy connector address", "Remote looks…",
                  "Disconnect all remote Claude sessions", "Remote setup guide"):
        assert menu_item(app, label).is_enabled()
    labels = [i.label() for i in app.icon.menu.items if isinstance(i, FakeMenuItem)]
    assert labels.index("Remote access (Claude in the cloud)") > labels.index("Open peekaboo folder")
    assert labels[-1] == "Quit peekaboo"


def test_turn_on_starts_server_funnel_and_badge(env, monkeypatch):
    app = make_app(env, monkeypatch)
    menu_item(app, "Remote access (Claude in the cloud)").action()
    server = FakeServer.instances[-1]
    assert server.running and server.port == 8765
    assert server.public_url == "https://pc.tail1234.ts.net"
    assert server.ask_allow == app.ask_allow and server.on_remote_look == app.on_remote_look
    assert env.ts.started == [8765]
    assert "Tailscale Funnel is on." in app.icon.notes
    assert st.load_settings()["remote_enabled"] is True
    assert app.remote_on()
    assert menu_item(app, "Remote access (Claude in the cloud)").is_checked()
    assert menu_item(app, "Connect Claude…").is_enabled()
    assert same_image(app.icon.icon, icons.make_icon("on", remote=True))
    assert "Remote access is on" in app.icon.title


def test_badge_stays_while_paused(env, monkeypatch):
    app = make_app(env, monkeypatch)
    app.turn_remote_on()
    app.set_paused(True)
    assert same_image(app.icon.icon, icons.make_icon("paused", remote=True))
    assert "paused" in app.icon.title and "Remote access is on" in app.icon.title
    assert app.remote_on()  # pause is separate: remote_guard refuses looks while paused


def test_start_failure_keeps_it_off(env, monkeypatch):
    FakeServer.fail = True
    app = make_app(env, monkeypatch)
    assert app.turn_remote_on() is False
    assert not app.remote_on()
    assert st.load_settings()["remote_enabled"] is False
    assert any("Couldn't turn on remote access" in n and "8765" in n for n in app.icon.notes)
    assert env.ts.started == []


def test_turn_off_stops_server_and_funnel(env, monkeypatch):
    app = make_app(env, monkeypatch)
    app.turn_remote_on()
    server = FakeServer.instances[-1]
    menu_item(app, "Remote access (Claude in the cloud)").action()
    assert server.stopped
    assert env.ts.stopped == [8765]
    assert st.load_settings()["remote_enabled"] is False
    assert not app.remote_on()
    assert same_image(app.icon.icon, icons.make_icon("on"))
    assert "Remote access" not in app.icon.title


def test_quit_stops_server_but_remembers(env, monkeypatch):
    app = make_app(env, monkeypatch)
    app.turn_remote_on()
    server = FakeServer.instances[-1]
    app.on_quit()
    assert server.stopped and app.icon.stopped
    assert st.load_settings()["remote_enabled"] is True
    assert env.ts.stopped == []


def test_starts_by_itself_after_restart(env, monkeypatch):
    settings = st.load_settings()
    settings.update(remote_enabled=True, welcomed=True)
    st.save_settings(settings)
    app = make_app(env, monkeypatch)
    try:
        app._setup(app.icon)
        assert app.remote_on()
        assert FakeServer.instances[-1].running
    finally:
        app._stop.set()


def test_typed_address_leaves_tailscale_alone(env, monkeypatch):
    settings = st.load_settings()
    settings["remote_public_url"] = "https://peek.example.org/"
    st.save_settings(settings)
    app = make_app(env, monkeypatch)
    app.turn_remote_on()
    assert FakeServer.instances[-1].public_url == "https://peek.example.org"
    app.turn_remote_off()
    assert env.ts.started == [] and env.ts.stopped == []


def test_copy_address(env, monkeypatch):
    copied = []
    monkeypatch.setattr(env.tray, "_copy_to_clipboard", lambda text: copied.append(text) or True)
    app = make_app(env, monkeypatch)
    app.turn_remote_on()
    app.on_copy_address()
    assert copied == ["https://pc.tail1234.ts.net/mcp"]
    assert any("Add custom connector" in n for n in app.icon.notes)


def test_copy_address_without_tailscale_points_to_guide(env, monkeypatch):
    copied = []
    monkeypatch.setattr(env.tray, "_copy_to_clipboard", lambda text: copied.append(text) or True)
    env.ts.installed = False
    app = make_app(env, monkeypatch)
    app.turn_remote_on()
    assert app.remote_on()
    app.on_copy_address()
    assert copied == []
    assert app.icon.notes[-1] == env.tray.NO_ADDRESS_HELP
    assert "Remote setup guide" in env.tray.NO_ADDRESS_HELP


def test_connect_claude_shows_code(env, monkeypatch):
    shown = []
    app = make_app(env, monkeypatch)
    monkeypatch.setattr(env.tray.dialogs, "show_pairing_code", lambda code, *a, **k: shown.append(code),
                        raising=False)
    app.turn_remote_on()
    menu_item(app, "Connect Claude…").action()
    assert shown == ["123456"]


def test_remote_looks_and_disconnect(env, monkeypatch):
    seen = []
    app = make_app(env, monkeypatch)
    monkeypatch.setattr(env.tray.dialogs, "show_remote_looks", lambda looks: seen.append(looks),
                        raising=False)
    app.on_remote_looks()
    assert seen == [[{"time": 1.0, "monitors": 2}]]
    app.turn_remote_on()
    app.on_disconnect_all()
    assert "2 remote Claude sessions" in app.icon.notes[-1]


def test_remote_look_blinks_red_and_notifies(env, monkeypatch):
    app = make_app(env, monkeypatch)
    app.turn_remote_on()
    FakeServer.instances[-1].on_remote_look(2)
    assert same_image(app.icon.icon, icons.make_icon("remote_looking", remote=True))
    assert app.icon.notes[-1] == "Claude looked at your screen remotely."
    app._remote_flash_until = time.time() - 1
    app._refresh()
    assert same_image(app.icon.icon, icons.make_icon("on", remote=True))


def test_ask_allow_one_window_at_a_time(env, monkeypatch):
    app = make_app(env, monkeypatch)
    opened, release = threading.Event(), threading.Event()

    def fake_ask_allow(name, timeout=120):
        opened.set()
        release.wait(5)
        return True

    monkeypatch.setattr(env.tray.dialogs, "ask_allow", fake_ask_allow, raising=False)
    assert app._dialog_lock.acquire()  # another peekaboo window is open: doesn't matter
    try:
        results = []
        first = threading.Thread(target=lambda: results.append(app.ask_allow("Claude")))
        first.start()
        assert opened.wait(5)
        started = time.monotonic()
        assert app.ask_allow("Someone else") is False  # refused, not stacked
        assert time.monotonic() - started < 1
        release.set()
        first.join(5)
        assert results == [True]
        opened.clear()
        release.set()
        assert app.ask_allow("Claude") is True  # free again afterwards
    finally:
        app._dialog_lock.release()


def test_ask_allow_error_means_no(env, monkeypatch):
    app = make_app(env, monkeypatch)

    def broken(name, timeout=120):
        raise RuntimeError("no display")

    monkeypatch.setattr(env.tray.dialogs, "ask_allow", broken, raising=False)
    assert app.ask_allow("Claude") is False


def test_tooltip_fits(env):
    text = env.tray.tooltip_text(False, "Ctrl+Alt+Shift+F12", True)
    assert len(text) <= 127 and text.endswith("Remote access is on.")


def test_client_name_is_cleaned(env):
    from peekaboo import dialogs

    assert dialogs.clean_client_name("Claude") == "Claude"
    assert dialogs.clean_client_name("evil\u202eexe.\n\x00name\tx") == "evil exe. name x"
    long = dialogs.clean_client_name("a" * 500)
    assert len(long) <= 60 and long.endswith("…")
    assert dialogs.clean_client_name(None) == "(no name given)"
    assert dialogs.clean_client_name("   ") == "(no name given)"


def test_remote_look_lines_newest_first(env):
    from peekaboo import dialogs

    lines = dialogs.remote_look_lines(
        [{"time": 1_700_000_000, "monitors": 1}, {"time": 1_800_000_000, "monitors": 2}, "junk"]
    )
    assert len(lines) == 2
    assert lines[0].endswith("2 monitors") and lines[1].endswith("1 monitor")
    assert dialogs.remote_look_lines([]) == []


def test_long_message_goes_to_a_window(env, monkeypatch):
    boxes = []
    app = make_app(env, monkeypatch)
    monkeypatch.setattr(env.tray.winapi, "message_box", lambda text, *a: boxes.append(text))
    long_text = "Tailscale needs you to allow Funnel once. " * 10
    app.notify(long_text)
    for _ in range(100):
        if boxes:
            break
        time.sleep(0.01)
    assert boxes == [long_text]
    assert long_text not in app.icon.notes
