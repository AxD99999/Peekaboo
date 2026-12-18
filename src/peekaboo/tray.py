"""The tray app: the eye icon by the clock, the pause switch and its shortcut.

It runs all the time (it starts with Windows). The screenshot tool only works while this
app is running and not paused.
"""

from __future__ import annotations

import os
import threading
import time

import pystray
from pynput import keyboard

from . import __version__, claude_setup, dialogs, hotkeys, icons, winapi
from . import settings as st

MUTEX_NAME = "Local\\peekaboo-tray"
FLASH_SECONDS = 1.5


class TrayApp:
    def __init__(self) -> None:
        self.settings = st.load_settings()
        self._lock = threading.RLock()
        self._dialog_lock = threading.Lock()
        self._stop = threading.Event()
        self._hotkey_listener: keyboard.GlobalHotKeys | None = None
        self._last_capture = st.last_capture_time()
        self._flash_until = 0.0
        self.icon = pystray.Icon(
            "peekaboo", icons.make_icon(self._state()), self._tooltip(), menu=self._menu()
        )

    # ----- look -----

    def _state(self) -> str:
        return "paused" if self.settings["paused"] else "on"

    def _tooltip(self) -> str:
        if self.settings["paused"]:
            return "peekaboo: paused. Claude can't see your screen."
        return f"peekaboo: on. Press {hotkeys.pretty(self.settings['hotkey'])} to pause."

    def _menu(self) -> pystray.Menu:
        item = pystray.MenuItem
        return pystray.Menu(
            item(
                lambda _: "Resume screen sharing" if self.settings["paused"] else "Pause screen sharing",
                self.on_toggle,
                default=True,  # also what a left click on the icon does
            ),
            item(lambda _: f"Pause shortcut: {hotkeys.pretty(self.settings['hotkey'])}",
                 lambda *_: None, enabled=False),
            item("Change shortcut…", self.on_change_shortcut),
            item("Hidden apps…", self.on_hidden_apps),
            pystray.Menu.SEPARATOR,
            item("Connect to Claude again", self.on_reconnect),
            item("Open peekaboo folder", self.on_open_folder),
            item(f"peekaboo {__version__}", lambda *_: None, enabled=False),
            pystray.Menu.SEPARATOR,
            item("Quit peekaboo", self.on_quit),
        )

    def _refresh(self, state: str | None = None) -> None:
        try:
            self.icon.icon = icons.make_icon(state or self._state())
            self.icon.title = self._tooltip()
            self.icon.update_menu()
        except Exception as exc:
            st.log(f"icon refresh failed: {exc!r}")

    def notify(self, text: str) -> None:
        try:
            self.icon.notify(text, "peekaboo")
        except Exception as exc:
            st.log(f"notification failed: {exc!r}")

    # ----- settings -----

    def _save(self) -> None:
        with self._lock:
            st.save_settings(self.settings)

    def set_paused(self, paused: bool, announce: bool = True) -> None:
        with self._lock:
            self.settings["paused"] = paused
            self._save()
        self._refresh()
        st.log("paused" if paused else "resumed")
        if announce:
            self.notify(
                "Screen sharing paused. Claude can't see your screen."
                if paused
                else "Screen sharing is back on."
            )

    # ----- keyboard shortcut -----

    def start_hotkey(self) -> None:
        self.stop_hotkey()
        try:
            combo = hotkeys.to_pynput(self.settings["hotkey"])
        except hotkeys.HotkeyError:
            self.settings["hotkey"] = st.DEFAULT_HOTKEY
            self._save()
            combo = hotkeys.to_pynput(st.DEFAULT_HOTKEY)
        try:
            self._hotkey_listener = keyboard.GlobalHotKeys({combo: self.on_hotkey})
            self._hotkey_listener.start()
        except Exception as exc:
            st.log(f"shortcut failed to start: {exc!r}")

    def stop_hotkey(self) -> None:
        if self._hotkey_listener is not None:
            try:
                self._hotkey_listener.stop()
            except Exception:
                pass
            self._hotkey_listener = None

    def on_hotkey(self) -> None:
        self.set_paused(not self.settings["paused"])

    # ----- menu actions -----

    def on_toggle(self, *_args) -> None:
        self.set_paused(not self.settings["paused"])

    def _in_dialog(self, work) -> None:
        if not self._dialog_lock.acquire(blocking=False):
            self.notify("A peekaboo window is already open.")
            return

        def run():
            try:
                work()
            except Exception as exc:
                st.log(f"window failed: {exc!r}")
            finally:
                self._dialog_lock.release()

        threading.Thread(target=run, daemon=True).start()

    def on_change_shortcut(self, *_args) -> None:
        def work():
            self.stop_hotkey()  # so pressing the old shortcut while choosing doesn't pause
            try:
                chosen = dialogs.ask_shortcut(self.settings["hotkey"])
                if chosen and chosen != self.settings["hotkey"]:
                    self.settings["hotkey"] = chosen
                    self._save()
                    self._refresh()
                    self.notify(f"New pause shortcut: {hotkeys.pretty(chosen)}")
                    st.log(f"shortcut changed to {chosen}")
            finally:
                self.start_hotkey()

        self._in_dialog(work)

    def on_hidden_apps(self, *_args) -> None:
        def work():
            chosen = dialogs.edit_hidden_apps(self.settings["hidden_apps"], winapi.list_open_apps())
            if chosen is not None:
                self.settings["hidden_apps"] = chosen
                self._save()
                st.log(f"hidden apps: {chosen}")

        self._in_dialog(work)

    def on_reconnect(self, *_args) -> None:
        def work():
            notes = claude_setup.register()
            ok = [n.split(":")[0] for n in notes if ": connected" in n]
            if ok:
                self.notify(
                    "Connected to " + " and ".join(ok) + ". Fully quit Claude and open it again."
                )
            else:
                self.notify("Couldn't connect to Claude. Details are in peekaboo.log.")

        threading.Thread(target=work, daemon=True).start()

    def on_open_folder(self, *_args) -> None:
        try:
            os.startfile(st.data_dir())  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            pass

    def on_quit(self, *_args) -> None:
        st.log("tray app quit")
        self._stop.set()
        self.stop_hotkey()
        st.clear_heartbeat()
        self.icon.stop()

    # ----- background loop: heartbeat and the blink when Claude looks -----

    def _loop(self) -> None:
        next_beat = 0.0
        while not self._stop.is_set():
            now = time.time()
            if now >= next_beat:
                try:
                    st.write_heartbeat()
                except OSError as exc:
                    st.log(f"heartbeat failed: {exc!r}")
                next_beat = now + st.HEARTBEAT_INTERVAL_SECONDS
            seen = st.last_capture_time()
            if seen > self._last_capture:
                self._last_capture = seen
                self._flash_until = now + FLASH_SECONDS
                self._refresh("looking")
            elif self._flash_until and now >= self._flash_until:
                self._flash_until = 0.0
                self._refresh()
            self._stop.wait(0.4)

    def _setup(self, icon: pystray.Icon) -> None:
        icon.visible = True
        st.write_heartbeat()
        threading.Thread(target=self._loop, daemon=True).start()
        self.start_hotkey()
        if not self.settings["welcomed"]:
            self.settings["welcomed"] = True
            self._save()
            self.notify(
                "peekaboo is on. Claude can look at your screen when you ask. "
                f"Press {hotkeys.pretty(self.settings['hotkey'])} to pause."
            )

    def run(self) -> None:
        st.log(f"tray app started (version {__version__})")
        self.icon.run(setup=self._setup)


def run_tray() -> int:
    winapi.set_dpi_aware()
    if not winapi.claim_single_instance(MUTEX_NAME):
        return 0  # already running
    TrayApp().run()
    return 0
