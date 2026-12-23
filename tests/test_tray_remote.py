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
        # tray.py imports these as ``from . import name``, which reads the package attribute
        # first (set by any earlier real import), so point that at the fake too.
        monkeypatch.setattr(peekaboo, name, module, raising=False)
    boxes: list[str] = []
    questions: list[str] = []
    answers: list[bool] = []
    opened: list[str] = []

    import peekaboo.tray as tray

    monkeypatch.setattr(tray.winapi, "message_box", lambda text, *a: boxes.append(text))
    monkeypatch.setattr(tray.winapi, "ask_yes_no",
                        lambda text, *a: questions.append(text) or (answers.pop(0) if answers else False),
                        raising=False)
    monkeypatch.setattr(tray.webbrowser, "open", lambda url, *a, **k: opened.append(url) or True)

    yield types.SimpleNamespace(tray=tray, ts=ts, boxes=boxes, questions=questions,
                                answers=answers, opened=opened)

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
    todo = list(app.icon.menu.items)
    for item in todo:
        if isinstance(item, FakeMenuItem):
            if item.label() == label:
                return item
            if isinstance(item.action, FakeMenu):
                todo.extend(item.action.items)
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
    for label in ("Copy connector address", "Recent looks…",
                  "Disconnect all remote Claude sessions", "Remote setup guide"):
        assert menu_item(app, label).is_enabled()
    labels = [i.label() for i in app.icon.menu.items if isinstance(i, FakeMenuItem)]
    assert labels.index("Remote access (Claude in the cloud)") > labels.index("Settings…")
    assert len(labels) <= 9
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
    # a short plain notification (the address itself is on the clipboard)
    assert any("Add custom connector" in n for n in app.icon.notes)


def test_couldnt_copy_shows_address_in_a_window(env, monkeypatch):
    monkeypatch.setattr(env.tray, "_copy_to_clipboard", lambda text: False)
    app = make_app(env, monkeypatch)
    app.turn_remote_on()
    app.on_copy_address()
    assert env.boxes[-1] == "Couldn't copy. The address is https://pc.tail1234.ts.net/mcp"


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
    monkeypatch.setattr(env.tray.dialogs, "show_looks", lambda looks: seen.append(looks),
                        raising=False)
    app.on_recent_looks()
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

    lines = dialogs.look_lines(
        [{"time": 1_700_000_000, "monitors": 1}, {"time": 1_800_000_000, "monitors": 2}, "junk"]
    )
    assert len(lines) == 2
    assert lines[0].endswith("remote   2 pictures") and lines[1].endswith("remote   1 picture")
    assert dialogs.look_lines([]) == []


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


def test_link_messages_go_to_a_window(env, monkeypatch):
    app = make_app(env, monkeypatch)
    app.notify("See https://example.org for more.")
    assert env.boxes == ["See https://example.org for more."]
    assert app.icon.notes == []
    app.notify("Short and plain.")
    assert app.icon.notes == ["Short and plain."]


APPROVAL = ("Tailscale needs you to allow Funnel (public access) once. Open this link, "
            "sign in and approve it: https://login.tailscale.com/f/funnel?node=abc123 . Then turn "
            "remote access off and on again in the peekaboo menu.")


@pytest.mark.parametrize("say_yes", [True, False])
def test_funnel_approval_offers_to_open_the_page(env, monkeypatch, say_yes):
    env.ts.start_funnel = lambda port: (False, APPROVAL)
    env.answers.append(say_yes)
    app = make_app(env, monkeypatch)
    assert app.turn_remote_on() is True
    assert len(env.questions) == 1
    assert env.questions[0].startswith(APPROVAL)
    assert env.questions[0].endswith("Open the Tailscale page now?")
    assert APPROVAL not in app.icon.notes and APPROVAL not in env.boxes
    expected = ["https://login.tailscale.com/f/funnel?node=abc123"] if say_yes else []
    assert env.opened == expected


def test_tailscale_link_only_trusts_login_tailscale_com(env):
    link = env.tray.tailscale_link
    assert link(APPROVAL) == "https://login.tailscale.com/f/funnel?node=abc123"
    assert link("go to https://login.tailscale.com/admin/acls.") == "https://login.tailscale.com/admin/acls"
    assert link("https://login.tailscale.com.evil.example/x") is None
    assert link("https://evil.example/login.tailscale.com/x") is None
    assert link("http://login.tailscale.com/x") is None
    assert link("no link here") is None
    assert link("") is None


def test_other_https_message_from_funnel_is_not_a_question(env, monkeypatch):
    env.ts.start_funnel = lambda port: (True, "Tailscale Funnel is on at https://pc.tail1234.ts.net.")
    app = make_app(env, monkeypatch)
    app.turn_remote_on()
    assert env.questions == [] and env.opened == []
    assert "Tailscale Funnel is on at https://pc.tail1234.ts.net." in env.boxes


def _late_address(env, ready_after):
    calls = {"n": 0}

    def funnel_url():
        calls["n"] += 1
        return "https://pc.tail1234.ts.net" if calls["n"] > ready_after else None

    env.ts.funnel_url = funnel_url
    return calls


def test_startup_waits_for_the_tailscale_address(env, monkeypatch):
    monkeypatch.setattr(env.tray, "ADDRESS_RETRY_SECONDS", 0.01)
    calls = _late_address(env, ready_after=3)
    settings = st.load_settings()
    settings.update(remote_enabled=True, welcomed=True)
    st.save_settings(settings)
    app = make_app(env, monkeypatch)
    try:
        app._setup(app.icon)
        assert calls["n"] >= 4
        assert len(FakeServer.instances) == 1  # started once, with the address
        assert FakeServer.instances[-1].public_url == "https://pc.tail1234.ts.net"
        assert env.tray.NO_ADDRESS_HELP not in app.icon.notes
        assert st.load_settings()["remote_public_url"] == ""  # nothing typed was saved
    finally:
        app._stop.set()


def test_startup_without_address_tells_once_then_restarts_when_it_appears(env, monkeypatch):
    monkeypatch.setattr(env.tray, "ADDRESS_RETRY_SECONDS", 0.01)
    monkeypatch.setattr(env.tray, "ADDRESS_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(env.tray, "ADDRESS_WATCH_SECONDS", 0.01)
    env.ts.funnel_url = lambda: None
    app = make_app(env, monkeypatch)
    try:
        assert app.start_remote_at_startup() is True
        first = FakeServer.instances[-1]
        assert first.running and first.public_url == ""
        assert app.icon.notes.count(env.tray.NO_ADDRESS_HELP) == 1
        env.ts.funnel_url = lambda: "https://pc.tail1234.ts.net"
        for _ in range(500):
            if len(FakeServer.instances) > 1 and FakeServer.instances[-1].running:
                break
            time.sleep(0.01)
        assert first.stopped
        assert FakeServer.instances[-1].running
        assert FakeServer.instances[-1].public_url == "https://pc.tail1234.ts.net"
        assert st.load_settings()["remote_enabled"] is True
    finally:
        app._stop.set()


def test_last_address_is_remembered_in_memory_only(env, monkeypatch):
    app = make_app(env, monkeypatch)
    app.turn_remote_on()
    app.turn_remote_off(announce=False)
    env.ts.funnel_url = lambda: None  # Tailscale not answering for a moment
    app.turn_remote_on()
    assert FakeServer.instances[-1].public_url == "https://pc.tail1234.ts.net"
    assert st.load_settings()["remote_public_url"] == ""


def test_remote_modules_are_imported_so_pyinstaller_sees_them():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    source = (root / "src" / "peekaboo" / "tray.py").read_text(encoding="utf-8")
    assert "importlib" not in source and "__import__" not in source
    for name in ("tailscale", "remote_server", "remote_guard", "remote_auth"):
        assert f"from . import {name} as module" in source
    workflow = (root / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
    tray_build = workflow.split("--name peekaboo `", 1)[1].split("packaging/peekaboo_tray.py", 1)[0]
    for name in ("tailscale", "remote_server", "remote_auth", "remote_guard"):
        assert f"--hidden-import peekaboo.{name}" in tray_build


def answer_settings(env, monkeypatch, *answers):
    left = list(answers)
    monkeypatch.setattr(env.tray.dialogs, "edit_settings", lambda current, version: left.pop(0))


def test_look_notifications_can_be_turned_off(env, monkeypatch):
    app = make_app(env, monkeypatch)
    app.turn_remote_on()
    answer_settings(env, monkeypatch, ({"remote_notify_looks": False}, None),
                    ({"remote_notify_looks": True}, None))
    app.on_settings()
    assert st.load_settings()["remote_notify_looks"] is False  # remembered
    before = list(app.icon.notes)
    FakeServer.instances[-1].on_remote_look(1)
    assert app.icon.notes == before  # no message
    assert same_image(app.icon.icon, icons.make_icon("remote_looking", remote=True))  # still blinks
    app.on_settings()
    FakeServer.instances[-1].on_remote_look(1)
    assert app.icon.notes[-1] == "Claude looked at your screen remotely."


def test_settings_opens_hidden_apps_and_comes_back(env, monkeypatch):
    app = make_app(env, monkeypatch)
    answer_settings(env, monkeypatch, ({"read_text": False}, "hidden_apps"), None)
    monkeypatch.setattr(env.tray.dialogs, "edit_hidden_apps", lambda current, open_apps: ["bank.exe"])
    app.on_settings()
    saved = st.load_settings()
    assert saved["hidden_apps"] == ["bank.exe"] and saved["read_text"] is False


def test_changes_made_in_the_file_survive(env, monkeypatch):
    app = make_app(env, monkeypatch)
    st.save_settings({**st.load_settings(), "remote_port": 9000, "hidden_apps": ["bank.exe"]})
    app.set_paused(True)
    saved = st.load_settings()
    assert saved["remote_port"] == 9000 and saved["hidden_apps"] == ["bank.exe"] and saved["paused"]
    st.save_settings({**saved, "paused": False})
    app._pick_up_edits()
    assert app.settings["paused"] is False


def test_unreadable_file_never_unhides(env, monkeypatch):
    st.save_settings({"hidden_apps": ["bank.exe"]})
    app = make_app(env, monkeypatch)
    (st.data_dir() / "settings.json").write_text("{oops", encoding="utf-8")
    app._pick_up_edits()
    app.set_paused(False)
    assert st.load_settings()["hidden_apps"] == ["bank.exe"]


def test_damaged_file_at_start_means_paused(env, monkeypatch):
    (st.data_dir() / "settings.json").write_text("{oops", encoding="utf-8")
    app = make_app(env, monkeypatch)
    assert app.settings["paused"] and st.load_settings()["paused"]


def test_preview_shows_the_look_and_sends_nothing(env, monkeypatch):
    app = make_app(env, monkeypatch)
    monkeypatch.setattr(env.tray, "PREVIEW_DELAY_SECONDS", 0)
    shot = env.tray.capture.Shot("Monitor 1", (10, 10), (10, 10), 0, b"x", "png")
    monkeypatch.setattr(env.tray.capture, "take", lambda want, s: env.tray.capture.Look([shot]))
    shown = []
    monkeypatch.setattr(env.tray.dialogs, "show_preview", lambda parts, heading: shown.append((parts, heading)))
    app.set_paused(True)
    app.on_preview()
    assert len(shown[0][0]) == 3 and "paused" in shown[0][1]
    assert st.last_capture_time() == 0 and st.recent_looks() == []


class _FakeUpdater(types.ModuleType):
    def __init__(self):
        super().__init__("peekaboo.updater")
        self.found = None
        self.error = None
        self.download_error = None
        self.launched = []

        class UpdateError(Exception):
            pass

        self.UpdateError = UpdateError

    def check(self):
        if self.error:
            raise self.UpdateError(self.error)
        return self.found

    def download(self, found):
        if self.download_error:
            raise self.UpdateError(self.download_error)
        return f"C:/updates/peekaboo-setup-{found.version}.exe"

    def launch_installer(self, path):
        self.launched.append(path)

    def remove_old_downloads(self, keep=None):
        pass


@pytest.fixture
def fake_updater(env, monkeypatch):
    upd = _FakeUpdater()
    monkeypatch.setitem(sys.modules, "peekaboo.updater", upd)
    monkeypatch.setattr(peekaboo, "updater", upd, raising=False)
    return upd


def test_check_for_updates_up_to_date(env, monkeypatch, fake_updater):
    app = make_app(env, monkeypatch)
    menu_item(app, "Check for updates…").action()
    assert app.icon.notes[-1] == f"peekaboo is up to date (version {peekaboo.__version__})."
    assert env.questions == []


def test_check_for_updates_error_is_shown(env, monkeypatch, fake_updater):
    fake_updater.error = "Couldn't reach peekaboo's update page."
    app = make_app(env, monkeypatch)
    app.on_check_updates()
    assert app.icon.notes[-1] == "Couldn't reach peekaboo's update page."


def test_update_never_installs_without_a_yes(env, monkeypatch, fake_updater):
    fake_updater.found = types.SimpleNamespace(version="9.9.9", size=40 * 1024 * 1024)
    app = make_app(env, monkeypatch)
    env.answers.append(False)
    app.on_check_updates()
    assert "9.9.9" in env.questions[-1] and "40 MB" in env.questions[-1]
    assert fake_updater.launched == []
    assert not app.icon.stopped


def test_update_installs_after_yes_and_quits(env, monkeypatch, fake_updater):
    fake_updater.found = types.SimpleNamespace(version="9.9.9", size=0)
    app = make_app(env, monkeypatch)
    app.turn_remote_on()
    env.answers.append(True)
    app.on_check_updates()
    assert fake_updater.launched == ["C:/updates/peekaboo-setup-9.9.9.exe"]
    assert app.icon.stopped
    assert st.load_settings()["remote_enabled"] is True  # comes back after the update


def test_bad_download_doesnt_install(env, monkeypatch, fake_updater):
    fake_updater.found = types.SimpleNamespace(version="9.9.9", size=0)
    fake_updater.download_error = "The downloaded installer didn't match its checksum."
    app = make_app(env, monkeypatch)
    env.answers.append(True)
    app.on_check_updates()
    assert fake_updater.launched == []
    assert app.icon.notes[-1] == "The downloaded installer didn't match its checksum."
    assert not app.icon.stopped
