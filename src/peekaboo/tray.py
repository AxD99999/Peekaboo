"""The tray app: the eye icon by the clock, the pause switch and its shortcut, and the
remote access switch (Claude in the cloud, through a Tailscale Funnel address).

It runs all the time (it starts with Windows). The screenshot tool only works while this
app is running and not paused. Pause stops remote looks too.
"""

from __future__ import annotations

import os
import re
import threading
import time
import webbrowser
from urllib.parse import urlsplit

import pystray
from pynput import keyboard

from . import __version__, capture, claude_setup, dialogs, hotkeys, icons, winapi
from . import settings as st

MUTEX_NAME = "Local\\peekaboo-tray"
FLASH_SECONDS = 1.5
REMOTE_FLASH_SECONDS = 3.0
PREVIEW_DELAY_SECONDS = 0.4
SETTINGS_CHECK_SECONDS = 5.0
REMOTE_GUIDE_URL = "https://github.com/AxD99999/Peekaboo/blob/main/docs/remote-setup.md"
REMOTE_LABEL = "Remote access (Claude in the cloud)"
TOOLTIP_MAX = 127  # Windows cuts tray tooltips at 127 characters
NOTIFY_MAX = 250  # Windows notifications take at most 255 characters

NO_ADDRESS_HELP = (
    "There's no internet address for peekaboo yet. Set up Tailscale Funnel first: "
    "click Remote options, then Remote setup guide, in the peekaboo menu."
)


# Tailscale may still be starting when Windows signs in: look for the address this often,
# for this long, before starting remote access without one.
ADDRESS_RETRY_SECONDS = 5.0
ADDRESS_WAIT_SECONDS = 90.0
# Remote access is on but has no address: keep looking this often, for this long, and
# restart the server once the address shows up.
ADDRESS_WATCH_SECONDS = 15.0
ADDRESS_WATCH_FOR_SECONDS = 15 * 60.0

_TAILSCALE_LINK = re.compile(r"https://login\.tailscale\.com/[^\s\"'<>]+")


def _optional(name: str):
    """Import one of peekaboo's remote modules, or None if it isn't there.

    Imported only when needed, so the tray still starts if remote access can't load.
    Each import is written out in full so PyInstaller sees it and bundles the module."""
    try:
        if name == "tailscale":
            from . import tailscale as module
        elif name == "remote_server":
            from . import remote_server as module
        elif name == "remote_guard":
            from . import remote_guard as module
        elif name == "remote_auth":
            from . import remote_auth as module
        else:
            raise ImportError(f"unknown peekaboo module {name}")
        return module
    except Exception as exc:  # ImportError, or a broken module
        st.log(f"couldn't load {name}: {exc!r}")
        return None


def tailscale_link(text: str) -> str | None:
    """The first https://login.tailscale.com/... link in a message, or None. Only links on
    login.tailscale.com are ever opened."""
    match = _TAILSCALE_LINK.search(text or "")
    if not match:
        return None
    link = match.group(0).rstrip(".,;:)]}")
    try:
        parts = urlsplit(link)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.hostname != "login.tailscale.com" or parts.port \
            or parts.username or parts.password:
        return None
    return link


def _copy_to_clipboard(text: str) -> bool:
    """Put text on the Windows clipboard. True if it worked."""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.EmptyClipboard.restype = wintypes.BOOL
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE
        user32.CloseClipboard.restype = wintypes.BOOL
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]

        data = ctypes.create_unicode_buffer(text)
        size = ctypes.sizeof(data)
        for _ in range(10):  # another program may hold the clipboard for a moment
            if user32.OpenClipboard(None):
                break
            time.sleep(0.05)
        else:
            raise OSError("clipboard busy")
        try:
            user32.EmptyClipboard()
            handle = kernel32.GlobalAlloc(0x0002, size)  # GMEM_MOVEABLE
            if not handle:
                raise OSError("GlobalAlloc failed")
            pointer = kernel32.GlobalLock(handle)
            if not pointer:
                kernel32.GlobalFree(handle)
                raise OSError("GlobalLock failed")
            ctypes.memmove(pointer, data, size)
            kernel32.GlobalUnlock(handle)
            if not user32.SetClipboardData(13, handle):  # CF_UNICODETEXT
                kernel32.GlobalFree(handle)
                raise OSError("SetClipboardData failed")
        finally:
            user32.CloseClipboard()
        return True
    except Exception as exc:
        st.log(f"clipboard (Windows) failed: {exc!r}")
    try:
        # Through peekaboo's one Tk thread, never a second Tk of our own.
        return dialogs.copy_text(text)
    except Exception as exc:
        st.log(f"clipboard (tk) failed: {exc!r}")
        return False


def tooltip_text(paused: bool, hotkey: str, remote_on: bool) -> str:
    if paused:
        text = "peekaboo: paused. Claude can't see your screen."
    else:
        text = f"peekaboo: on. Press {hotkeys.pretty(hotkey)} to pause."
    if remote_on:
        text += " Remote access is on."
    return text[:TOOLTIP_MAX]


class TrayApp:
    def __init__(self) -> None:
        self._settings_were_damaged = False
        try:
            self.settings = st.load_settings_strict()
        except st.SettingsUnreadable:
            # The hidden apps are lost, so share nothing until the person has looked.
            self._settings_were_damaged = True
            self.settings = {**st.load_settings(), "paused": True, "welcomed": True}
            st.save_settings(self.settings)
            st.log("settings.json couldn't be read: started paused with fresh settings")
        self._lock = threading.RLock()
        self._dialog_lock = threading.Lock()
        self._allow_lock = threading.Lock()  # one Allow window at a time
        self._remote_lock = threading.Lock()  # one remote on/off switch at a time
        self._update_lock = threading.Lock()  # one update check at a time
        self._icon_lock = threading.Lock()
        self._stop = threading.Event()
        self._hotkey_listener: keyboard.GlobalHotKeys | None = None
        self._last_capture = st.last_capture_time()
        self._flash_until = 0.0
        self._remote_flash_until = 0.0
        self._server = None  # remote_server.RemoteServer while remote access is on
        self._funnel_url = ""  # last Tailscale address found (memory only, never saved)
        self._shown: tuple[str, bool] | None = None
        self.icon = pystray.Icon(
            "peekaboo", icons.make_icon(self._state()), self._tooltip(), menu=self._menu()
        )

    # ----- look -----

    def _state(self) -> str:
        return "paused" if self.settings["paused"] else "on"

    def _display_state(self, now: float | None = None) -> str:
        now = time.time() if now is None else now
        if self._remote_flash_until > now:
            return "remote_looking"
        if self._flash_until > now:
            return "looking"
        return self._state()

    def remote_on(self) -> bool:
        server = self._server
        if server is None:
            return False
        try:
            return bool(server.running)
        except Exception:
            return True

    def _tooltip(self) -> str:
        return tooltip_text(self.settings["paused"], self.settings["hotkey"], self.remote_on())

    def _menu(self) -> pystray.Menu:
        item = pystray.MenuItem
        return pystray.Menu(
            item(
                lambda _: "Resume screen sharing" if self.settings["paused"] else "Pause screen sharing",
                self.on_toggle,
                default=True,  # also what a left click on the icon does
            ),
            item("What Claude sees…", self.on_preview),
            item("Recent looks…", self.on_recent_looks),
            item("Settings…", self.on_settings),
            pystray.Menu.SEPARATOR,
            item(REMOTE_LABEL, self.on_toggle_remote, checked=lambda _: self.remote_on()),
            item("Remote options", pystray.Menu(
                item("Connect Claude…", self.on_connect_claude, enabled=lambda _: self.remote_on()),
                item("Copy connector address", self.on_copy_address),
                item("Disconnect all remote Claude sessions", self.on_disconnect_all),
                item("Remote setup guide", self.on_remote_guide),
            )),
            pystray.Menu.SEPARATOR,
            item("Check for updates…", self.on_check_updates),
            item("Quit peekaboo", self.on_quit),
        )

    def _refresh(self, state: str | None = None) -> None:
        with self._icon_lock:
            shown = (state or self._display_state(), self.remote_on())
            self._shown = shown  # even if drawing fails, so the loop doesn't retry forever
            try:
                self.icon.icon = icons.make_icon(shown[0], remote=shown[1])
                self.icon.title = self._tooltip()
                self.icon.update_menu()
            except Exception as exc:
                st.log(f"icon refresh failed: {exc!r}")

    def notify(self, text: str) -> None:
        if len(text) > NOTIFY_MAX or "https://" in text:
            # Too long for a Windows notification (it would be dropped), or it holds a link,
            # which can't be clicked there: show a small message window instead. Ctrl+C in
            # that window copies its text, links included.
            st.log(f"message: {text}")
            self._in_background(lambda: winapi.message_box(text))
            return
        try:
            self.icon.notify(text, "peekaboo")
        except Exception as exc:
            st.log(f"notification failed: {exc!r}")

    # ----- settings -----

    def _change(self, **changes) -> None:
        """Change some settings, keeping whatever else is in the file (it may have been
        edited by hand). If the file can't be read, what we already know is kept."""
        with self._lock:
            try:
                latest = st.load_settings_strict()
            except st.SettingsUnreadable:
                latest = dict(self.settings)
            latest.update(changes)
            st.save_settings(latest)
            self.settings = latest

    def _pick_up_edits(self) -> None:
        with self._lock:
            try:
                latest = st.load_settings_strict()
            except st.SettingsUnreadable:
                return
            changed = latest != self.settings
            new_shortcut = latest["hotkey"] != self.settings["hotkey"]
            self.settings = latest
        if changed:
            self._refresh()
        if new_shortcut and not self._dialog_lock.locked():
            self.start_hotkey()

    def set_paused(self, paused: bool, announce: bool = True) -> None:
        self._change(paused=paused)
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
            self._change(hotkey=st.DEFAULT_HOTKEY)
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

    def _in_background(self, work) -> None:
        def run():
            try:
                work()
            except Exception as exc:
                st.log(f"background task failed: {exc!r}")

        threading.Thread(target=run, daemon=True).start()

    def on_settings(self, *_args) -> None:
        def work():
            while True:
                answer = dialogs.edit_settings(dict(self.settings), __version__)
                if answer is None:
                    return
                changes, then = answer
                self._change(**changes)
                st.log(f"settings saved: {changes}")
                self._refresh()
                if then == "hidden_apps":
                    self._edit_hidden_apps()
                elif then == "shortcut":
                    self._edit_shortcut()
                else:
                    if then == "reconnect":
                        self._reconnect()
                    elif then == "folder":
                        self.on_open_folder()
                    return

        self._in_dialog(work)

    def _edit_shortcut(self) -> None:
        self.stop_hotkey()  # so pressing the old shortcut while choosing doesn't pause
        try:
            chosen = dialogs.ask_shortcut(self.settings["hotkey"])
            if chosen and chosen != self.settings["hotkey"]:
                self._change(hotkey=chosen)
                self._refresh()
                self.notify(f"New pause shortcut: {hotkeys.pretty(chosen)}")
                st.log(f"shortcut changed to {chosen}")
        finally:
            self.start_hotkey()

    def _edit_hidden_apps(self) -> None:
        chosen = dialogs.edit_hidden_apps(self.settings["hidden_apps"], winapi.list_open_apps())
        if chosen is not None:
            self._change(hidden_apps=chosen)
            st.log(f"hidden apps: {chosen}")

    def _reconnect(self) -> None:
        notes = claude_setup.register()
        ok = [n.split(":")[0] for n in notes if ": connected" in n]
        if ok:
            self.notify("Connected to " + " and ".join(ok) + ". Fully quit Claude and open it again.")
        else:
            self.notify("Couldn't connect to Claude. Details are in peekaboo.log.")

    def on_preview(self, *_args) -> None:
        """Show what a look would send right now. Works while paused: nothing is sent."""
        def work():
            from . import mcp_server

            time.sleep(PREVIEW_DELAY_SECONDS)  # let the menu close first
            try:
                look = capture.take(capture.Want(), self.settings)
                parts = mcp_server.look_parts(look, self.settings)
            except capture.LookError as exc:
                self.notify(str(exc))
                return
            heading = "This is what Claude gets when it looks. This preview wasn't sent or saved."
            if self.settings["paused"]:
                heading += " Sharing is paused, so right now Claude gets nothing."
            dialogs.show_preview(parts, heading)

        self._in_dialog(work)

    def on_recent_looks(self, *_args) -> None:
        def work():
            guard = _optional("remote_guard")
            remote = guard.recent_remote_looks() if guard is not None else []
            dialogs.show_looks(st.recent_looks() + remote)

        self._in_dialog(work)

    def on_open_folder(self, *_args) -> None:
        try:
            os.startfile(st.data_dir())  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            pass

    # ----- remote access -----

    def _tailscale(self):
        """The tailscale helper module if Tailscale is installed, else None."""
        ts = _optional("tailscale")
        if ts is None:
            return None
        try:
            return ts if ts.find_tailscale() else None
        except Exception as exc:
            st.log(f"tailscale check failed: {exc!r}")
            return None

    def offer_link(self, message: str) -> None:
        """Show a message that holds a Tailscale approval link, and offer to open it."""
        link = tailscale_link(message)
        if link is None:
            self.notify(message)
            return
        st.log(f"message: {message}")

        def work():
            if winapi.ask_yes_no(f"{message}\n\nOpen the Tailscale page now?"):
                webbrowser.open(link)

        self._in_background(work)

    def _public_url(self, ts) -> str:
        typed = self.settings.get("remote_public_url") or ""
        if typed:
            return typed
        if ts is None:
            return ""
        try:
            found = (ts.funnel_url() or "").rstrip("/")
        except Exception as exc:
            st.log(f"tailscale address failed: {exc!r}")
            found = ""
        if found:
            self._funnel_url = found
            return found
        # Tailscale may not answer for a moment (starting, reconnecting): the PC's address
        # doesn't change, so the last one found this session still works.
        return self._funnel_url

    def _wait_for_address(self, ts, seconds: float) -> str:
        """Look for the Tailscale address every few seconds, for up to ``seconds``."""
        deadline = time.monotonic() + seconds
        while True:
            public = self._public_url(ts)
            if public or time.monotonic() >= deadline:
                return public
            if self._stop.wait(ADDRESS_RETRY_SECONDS):
                return ""

    def start_remote_at_startup(self) -> bool:
        """Turn remote access on at Windows sign-in. Tailscale may not be up yet, so wait
        a while for its address before starting the server without one."""
        ts = self._tailscale()
        if ts is not None and not self._public_url(ts):
            st.log("remote access: waiting for the Tailscale address")
            if not self._wait_for_address(ts, ADDRESS_WAIT_SECONDS):
                st.log("remote access: still no Tailscale address")
        if self._stop.is_set():
            return False
        return self.turn_remote_on(at_startup=True)

    def _watch_for_address(self, server) -> None:
        """Remote access is on without an address: restart it once Tailscale has one."""
        deadline = time.monotonic() + ADDRESS_WATCH_FOR_SECONDS
        while time.monotonic() < deadline:
            if self._stop.wait(ADDRESS_WATCH_SECONDS):
                return
            if self._server is not server or not self.remote_on():
                return  # turned off or restarted meanwhile
            public = self._public_url(self._tailscale())
            if public:
                st.log(f"remote access: Tailscale address found ({public}), restarting")
                if self._remote_lock.locked() or self._server is not server:
                    return
                self.turn_remote_off(announce=False, remember=False)
                self.turn_remote_on(at_startup=True)
                return

    def _set_remote_enabled(self, on: bool) -> None:
        self._change(remote_enabled=on)

    def _start_server(self, public_url: str):
        remote_server = _optional("remote_server")
        if remote_server is None:
            raise RuntimeError("the remote access part of peekaboo is missing")
        server = remote_server.RemoteServer(
            ask_allow=self.ask_allow,
            on_remote_look=self.on_remote_look,
            port=self.settings["remote_port"],
            public_url=public_url or None,
        )
        server.start()
        return server

    def _discard_server(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            try:
                server.stop()
            except Exception as exc:
                st.log(f"remote server stop failed: {exc!r}")

    def turn_remote_on(self, at_startup: bool = False) -> bool:
        """Start the remote web server (and Tailscale Funnel if needed). True if it's on."""
        with self._remote_lock:
            if self._server is not None:
                if self.remote_on():
                    return True
                self._discard_server()  # it stopped by itself: start a fresh one
            port = self.settings["remote_port"]
            ts = self._tailscale()
            public_url = self._public_url(ts)
            try:
                server = self._start_server(public_url)
            except Exception as exc:
                st.log(f"remote access failed to start on port {port}: {exc!r}")
                self._set_remote_enabled(False)
                self._refresh()
                self.notify(
                    "Couldn't turn on remote access. Another program may be using "
                    f"port {port}, or something else went wrong. Details are in peekaboo.log."
                )
                return False
            self._server = server
            self._set_remote_enabled(True)
            st.log(f"remote access on (port {port}, address {public_url or 'none'})")
            self._refresh()

            messages: list[str] = []
            if ts is not None and not self.settings.get("remote_public_url"):
                try:
                    if ts.funnel_active(port) is False:
                        ok, message = ts.start_funnel(port)
                        st.log(f"tailscale funnel start: ok={ok} {message}")
                        if message:
                            messages.append(message)
                except Exception as exc:
                    st.log(f"tailscale funnel start failed: {exc!r}")
                    messages.append("Couldn't turn on Tailscale Funnel. Details are in peekaboo.log.")
            if not public_url:
                messages.append(NO_ADDRESS_HELP)
            elif not at_startup:
                messages.insert(
                    0, "Remote access is on. Next: click Copy connector address and add it in Claude."
                )
            for message in messages:
                if tailscale_link(message):
                    self.offer_link(message)
                else:
                    self.notify(message)
            if not public_url and ts is not None:
                threading.Thread(target=self._watch_for_address, args=(server,), daemon=True).start()
            return True

    def turn_remote_off(self, announce: bool = True, remember: bool = True) -> None:
        """Stop the remote web server and Tailscale Funnel, so nothing on the internet
        points at this PC. ``remember=False`` (quitting) keeps the setting for next start."""
        with self._remote_lock:
            self._discard_server()
            if remember:
                self._set_remote_enabled(False)
                ts = self._tailscale() if not self.settings.get("remote_public_url") else None
                if ts is not None:
                    port = self.settings["remote_port"]
                    try:
                        if ts.funnel_active(port) is not False:
                            ok, message = ts.stop_funnel(port)
                            st.log(f"tailscale funnel stop: ok={ok} {message}")
                    except Exception as exc:
                        st.log(f"tailscale funnel stop failed: {exc!r}")
            st.log("remote access off")
        self._remote_flash_until = 0.0
        self._refresh()
        if announce:
            self.notify("Remote access is off. Claude in the cloud can't see your screen.")

    def on_toggle_remote(self, *_args) -> None:
        if self._remote_lock.locked():
            self.notify("Remote access is still switching. Try again in a moment.")
            return
        if not self.remote_on():
            self._in_background(self.turn_remote_on)
        else:
            self._in_background(self.turn_remote_off)

    def _connector_url(self) -> str:
        server = self._server
        if server is not None:
            try:
                if server.public_url:
                    return server.connector_url
            except Exception as exc:
                st.log(f"connector address failed: {exc!r}")
            return ""
        public = self._public_url(self._tailscale())
        return f"{public}/mcp" if public else ""

    def on_copy_address(self, *_args) -> None:
        def work():
            url = self._connector_url()
            if not url and self._server is not None:
                # Tailscale may have been set up since remote access was turned on:
                # start again so the sign-in pages use the new address.
                public = self._public_url(self._tailscale())
                if public:
                    self.turn_remote_off(announce=False, remember=False)
                    if self.turn_remote_on(at_startup=True):
                        url = self._connector_url()
            if not url:
                self.notify(NO_ADDRESS_HELP)
                return
            if _copy_to_clipboard(url):
                note = "" if self.remote_on() else " Turn on remote access too."
                self.notify(
                    "Copied the connector address. In Claude, go to Customize > Connectors > "
                    f"Add custom connector and paste it.{note}"
                )
            else:
                self.notify(f"Couldn't copy. The address is {url}")

        self._in_background(work)

    def on_connect_claude(self, *_args) -> None:
        def work():
            server = self._server
            if server is None:
                self.notify("Turn on remote access first.")
                return
            code = server.new_pairing_code()
            dialogs.show_pairing_code(code)

        self._in_dialog(work)

    def on_disconnect_all(self, *_args) -> None:
        def work():
            server = self._server
            try:
                if server is not None:
                    count = server.disconnect_all()
                else:
                    auth = _optional("remote_auth")
                    if auth is None:
                        count = 0
                    else:
                        count = auth.PeekabooAuth(ask_allow=lambda _name: False).disconnect_all()
            except Exception as exc:
                st.log(f"disconnect all failed: {exc!r}")
                self.notify("Couldn't disconnect. Details are in peekaboo.log.")
                return
            st.log(f"disconnected {count} remote sessions")
            if not count:
                self.notify("No remote Claude sessions were connected.")
            else:
                sessions = "1 remote Claude session" if count == 1 else f"{count} remote Claude sessions"
                self.notify(
                    f"Disconnected {sessions}. To connect again, Claude will need a new pairing code."
                )

        self._in_background(work)

    def on_remote_guide(self, *_args) -> None:
        try:
            webbrowser.open(REMOTE_GUIDE_URL)
        except Exception as exc:
            st.log(f"couldn't open the guide: {exc!r}")

    def on_remote_look(self, monitors: int = 1) -> None:
        """Called from the web server's thread after each remote look."""
        self._remote_flash_until = time.time() + REMOTE_FLASH_SECONDS
        self._refresh()
        # The look is already in peekaboo.log and the Recent looks list (remote_guard
        # records it before calling this), so turning the message off loses no record.
        if self.settings["remote_notify_looks"]:
            self.notify("Claude looked at your screen remotely.")

    # ----- updates -----

    def on_check_updates(self, *_args) -> None:
        if not self._update_lock.acquire(blocking=False):
            self.notify("peekaboo is already checking for updates.")
            return

        def work():
            try:
                self._check_and_install()
            finally:
                self._update_lock.release()

        self._in_background(work)

    def _check_and_install(self) -> None:
        from . import updater

        try:
            found = updater.check()
        except updater.UpdateError as exc:
            self.notify(str(exc))
            return
        if found is None:
            updater.remove_old_downloads()
            self.notify(f"peekaboo is up to date (version {__version__}).")
            return
        size = f" ({found.size / (1024 * 1024):.0f} MB)" if found.size else ""
        if not winapi.ask_yes_no(
            f"peekaboo {found.version} is ready{size}. You have {__version__}.\n\n"
            "Download and install it now? peekaboo closes for a moment and starts again "
            "by itself. Your settings stay as they are."
        ):
            st.log(f"update {found.version} declined")
            return
        self.notify(f"Downloading peekaboo {found.version}…")
        try:
            path = updater.download(found)
        except updater.UpdateError as exc:
            self.notify(str(exc))
            return
        updater.remove_old_downloads(keep=path)
        try:
            updater.launch_installer(path)
        except OSError as exc:
            st.log(f"couldn't start the installer: {exc!r}")
            self.notify("Couldn't start the installer. Details are in peekaboo.log.")
            return
        # The installer stops this app anyway; quitting first switches remote access off
        # cleanly. It comes back after the update if it was on.
        self.on_quit()

    def ask_allow(self, client_name: str) -> bool:
        """Called from the web server's thread when Claude signs in. Blocks until the
        person answers. Only one Allow window at a time: a second request while one is
        open is refused (returns False) instead of stacking windows."""
        if not self._allow_lock.acquire(blocking=False):
            st.log("connect request refused: an Allow window is already open")
            return False
        try:
            allowed = bool(dialogs.ask_allow(client_name))
        except Exception as exc:
            st.log(f"Allow window failed: {exc!r}")
            allowed = False
        finally:
            self._allow_lock.release()
        st.log(f"connect request {'allowed' if allowed else 'not allowed'}")
        return allowed

    # ----- quit -----

    def on_quit(self, *_args) -> None:
        st.log("tray app quit")
        self._stop.set()
        self.stop_hotkey()
        # Stop the web server but remember the choice, so it comes back after a restart.
        self.turn_remote_off(announce=False, remember=False)
        st.clear_heartbeat()
        self.icon.stop()

    # ----- background loop: heartbeat and the blinks when Claude looks -----

    def _loop(self) -> None:
        next_beat = 0.0
        next_check = time.time() + SETTINGS_CHECK_SECONDS
        while not self._stop.is_set():
            now = time.time()
            if now >= next_beat:
                try:
                    st.write_heartbeat()
                except OSError as exc:
                    st.log(f"heartbeat failed: {exc!r}")
                next_beat = now + st.HEARTBEAT_INTERVAL_SECONDS
            if now >= next_check:
                next_check = now + SETTINGS_CHECK_SECONDS
                try:
                    self._pick_up_edits()
                except Exception as exc:
                    st.log(f"settings check failed: {exc!r}")
            seen = st.last_capture_time()
            if seen > self._last_capture:
                self._last_capture = seen
                self._flash_until = now + FLASH_SECONDS
            wanted = (self._display_state(now), self.remote_on())
            if wanted != self._shown:
                self._refresh()
            self._stop.wait(0.4)

    def _setup(self, icon: pystray.Icon) -> None:
        icon.visible = True
        st.write_heartbeat()
        threading.Thread(target=self._loop, daemon=True).start()
        self.start_hotkey()
        if self._settings_were_damaged:
            self.notify(
                "peekaboo's settings were damaged and had to be reset, so sharing is paused. "
                "Check your hidden apps in Settings, then resume."
            )
        if not self.settings["welcomed"]:
            self._change(welcomed=True)
            self.notify(
                "peekaboo is on. Claude can look at your screen when you ask. "
                f"Press {hotkeys.pretty(self.settings['hotkey'])} to pause."
            )
        if self.settings["remote_enabled"]:
            self._in_background(self.start_remote_at_startup)

    def run(self) -> None:
        st.log(f"tray app started (version {__version__})")
        self.icon.run(setup=self._setup)


def run_tray() -> int:
    winapi.set_dpi_aware()
    if not winapi.claim_single_instance(MUTEX_NAME):
        return 0  # already running
    TrayApp().run()
    return 0
