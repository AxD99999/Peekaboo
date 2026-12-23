"""The small peekaboo windows: settings, the pause shortcut, hidden apps, what Claude sees,
recent looks, and remote access (the Allow question and the pairing code).

Tk must only ever be used from one thread. So one dedicated thread (``UiThread``) owns a
hidden Tk root, and every window is a Toplevel created on that thread. Other threads hand
it work through a queue that the Tk thread polls with ``root.after``, and wait on a
``concurrent.futures.Future`` for the answer. Several windows can be open at once (say the
pairing code and the Allow question) because they all live on that one thread.

The public functions keep their old shape: each opens its window, waits until it's closed
and returns the result. Call them from any thread except the Tk thread itself.
"""

from __future__ import annotations

import base64
import io
import queue
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, InvalidStateError
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime
from typing import Any

try:
    import tkinter as tk
    from tkinter import ttk
except ImportError:  # pragma: no cover - Python built without Tk
    tk = ttk = None  # type: ignore[assignment]

from . import hotkeys, winapi

PAD = {"padx": 12, "pady": 6}
POLL_MS = 50


# ----- the one Tk thread -----


def _make_tk_root():
    if tk is None or not hasattr(tk, "Tk"):
        raise RuntimeError("Tk isn't available")
    root = tk.Tk()
    root.withdraw()  # never shown: it only owns the real windows (Toplevels)
    return root


def _settle(future: Future, value: Any = None, error: BaseException | None = None) -> None:
    """Give a future its answer, unless it already has one."""
    try:
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(value)
    except InvalidStateError:
        pass


class UiThread:
    """The single thread that owns every peekaboo window.

    ``open(build)`` runs ``build(root, finish)`` on the Tk thread; ``build`` makes a window
    and calls ``finish(value)`` when it closes, which answers the returned Future.
    ``call(fn)`` runs ``fn(root)`` there and answers the Future with what it returns.
    """

    def __init__(self, make_root: Callable[[], Any] | None = None, poll_ms: int = POLL_MS) -> None:
        self._make_root = make_root or _make_tk_root
        self._poll_ms = poll_ms
        self._jobs: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._open: set[Future] = set()  # windows still waiting for an answer

    @property
    def thread(self) -> threading.Thread | None:
        return self._thread

    def _submit(self, job: Callable[[Any, Future], None]) -> Future:
        future: Future = Future()
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._main, name="peekaboo-tk", daemon=True)
                self._thread.start()
            elif self._thread is threading.current_thread():
                raise RuntimeError("can't wait for a window from the window thread itself")
            self._jobs.put((job, future))
        return future

    def open(self, build: Callable[[Any, Callable[[Any], None]], None]) -> Future:
        def job(root, future):
            build(root, lambda value=None: _settle(future, value))
        return self._submit(job)

    def call(self, fn: Callable[[Any], Any]) -> Future:
        def job(root, future):
            _settle(future, fn(root))
        return self._submit(job)

    def _drain(self, root) -> None:
        while True:
            try:
                job, future = self._jobs.get_nowait()
            except queue.Empty:
                return
            if not future.set_running_or_notify_cancel():
                continue
            self._open.add(future)
            future.add_done_callback(self._open.discard)
            try:
                job(root, future)
            except BaseException as exc:  # a broken window must not stop the Tk thread
                _settle(future, error=exc)

    def _main(self) -> None:
        error: BaseException = RuntimeError("the peekaboo window thread stopped")
        try:
            root = self._make_root()

            def poll():
                try:
                    self._drain(root)
                finally:
                    root.after(self._poll_ms, poll)

            root.after(0, poll)
            root.mainloop()
        except BaseException as exc:
            error = exc
        finally:
            self._stopped(error)

    def _stopped(self, error: BaseException) -> None:
        """The Tk thread ended: fail everything still waiting, and let the next call start
        a fresh thread."""
        with self._lock:
            self._thread = None
            waiting = list(self._open)
            self._open.clear()
            while True:
                try:
                    _job, future = self._jobs.get_nowait()
                except queue.Empty:
                    break
                waiting.append(future)
        for future in waiting:
            _settle(future, error=error)


_ui = UiThread()


def _wait(future: Future, timeout: float | None = None):
    return future.result(timeout=timeout)


def _window(root, title: str):
    win = tk.Toplevel(root)
    win.title(title)
    win.resizable(False, False)
    win.attributes("-topmost", True)
    win.lift()
    win.after(50, win.focus_force)
    return win


def _closer(win, finish: Callable[[Any], None]) -> Callable[..., None]:
    """close(value) answers the caller and destroys the window, once."""
    def close(value=None):
        finish(value)
        try:
            win.destroy()
        except Exception:
            pass
    return close


def start_countdown(widget, deadline: float, show: Callable[[float], None],
                    on_end: Callable[[], None], clock: Callable[[], float] = time.monotonic,
                    every_ms: int = 500) -> None:
    """Call show(seconds left) every half second on the Tk thread, then on_end() once
    the deadline has passed. Driven by widget.after, so it never blocks the Tk thread."""
    def tick():
        remaining = deadline - clock()
        if remaining <= 0:
            on_end()
            return
        show(remaining)
        widget.after(every_ms, tick)
    tick()


def copy_text(text: str, timeout: float = 10) -> bool:
    """Put text on the clipboard through Tk (the fallback when the Windows API fails)."""
    def job(root):
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update_idletasks()
        return True
    return bool(_wait(_ui.call(job), timeout))


# ----- the pause shortcut -----


def _build_shortcut(root, finish, current: str) -> None:
    win = _window(root, "peekaboo: pause shortcut")
    close = _closer(win, finish)
    value = tk.StringVar(master=win, value=hotkeys.pretty(current))
    message = tk.StringVar(master=win,
                           value="Click in the box, then press the keys you want to use together.")

    frame = ttk.Frame(win, padding=10)
    frame.grid()
    ttk.Label(frame, text=f"Current shortcut: {hotkeys.pretty(current)}").grid(sticky="w", **PAD)
    ttk.Label(frame, textvariable=message, wraplength=340).grid(sticky="w", **PAD)
    entry = ttk.Entry(frame, textvariable=value, width=28, font=("Segoe UI", 13), justify="center")
    entry.grid(**PAD)
    entry.focus_set()

    def on_key(event):
        key = hotkeys.from_vk(event.keycode) if winapi.IS_WINDOWS else None
        if key is None and not winapi.IS_WINDOWS and len(event.keysym) == 1:
            key = event.keysym.upper()
        if key is None:
            return "break"  # a modifier on its own, wait for the rest
        combo = "+".join(winapi.pressed_modifiers() + [key])
        try:
            value.set(hotkeys.pretty(hotkeys.normalize(combo)))
            message.set("Looks good. Click Save to use it.")
        except hotkeys.HotkeyError as exc:
            message.set(str(exc))
        return "break"

    entry.bind("<KeyPress>", on_key)

    def save():
        try:
            chosen = hotkeys.normalize(value.get())
        except hotkeys.HotkeyError as exc:
            message.set(str(exc))
            return
        close(chosen)

    buttons = ttk.Frame(frame)
    buttons.grid(sticky="e", **PAD)
    ttk.Button(buttons, text="Save", command=save).grid(row=0, column=0, padx=4)
    ttk.Button(buttons, text="Cancel", command=lambda: close(None)).grid(row=0, column=1, padx=4)
    win.protocol("WM_DELETE_WINDOW", lambda: close(None))


def ask_shortcut(current: str) -> str | None:
    """Let the person press a new key combination. Returns it, or None if cancelled."""
    return _wait(_ui.open(lambda root, finish: _build_shortcut(root, finish, current)))


# ----- hidden apps -----


def _build_hidden_apps(root, finish, current: list[str], open_apps: list[tuple[str, str]]) -> None:
    win = _window(root, "peekaboo: hidden apps")
    close = _closer(win, finish)
    hidden = list(current)

    frame = ttk.Frame(win, padding=10)
    frame.grid()
    ttk.Label(
        frame,
        wraplength=620,
        text="Windows of hidden apps are blacked out before Claude sees your screen. "
        "Pick an app on the left and click Hide. To stop hiding one, pick it on the right "
        "and click Show again.",
    ).grid(row=0, column=0, columnspan=3, sticky="w", **PAD)

    ttk.Label(frame, text="Apps open right now").grid(row=1, column=0, sticky="w", padx=12)
    ttk.Label(frame, text="Hidden apps").grid(row=1, column=2, sticky="w", padx=12)
    left = tk.Listbox(frame, width=42, height=14, exportselection=False)
    right = tk.Listbox(frame, width=30, height=14, exportselection=False)
    left.grid(row=2, column=0, **PAD)
    right.grid(row=2, column=2, **PAD)

    open_names = [exe for exe, _ in open_apps]
    for exe, title in open_apps:
        short = title if len(title) <= 28 else title[:27] + "…"
        left.insert("end", f"{exe}   ({short})")

    def refresh_right():
        right.delete(0, "end")
        for app in hidden:
            right.insert("end", app)

    def hide():
        for i in left.curselection():
            if open_names[i] not in hidden:
                hidden.append(open_names[i])
        refresh_right()

    def show_again():
        for i in reversed(right.curselection()):
            del hidden[i]
        refresh_right()

    middle = ttk.Frame(frame)
    middle.grid(row=2, column=1)
    ttk.Button(middle, text="Hide  →", command=hide).grid(pady=4)
    ttk.Button(middle, text="←  Show again", command=show_again).grid(pady=4)

    typed = tk.StringVar(master=win)
    add_row = ttk.Frame(frame)
    add_row.grid(row=3, column=0, columnspan=3, sticky="w", **PAD)
    ttk.Label(add_row, text="Or type an app's file name (like telegram.exe):").grid(row=0, column=0)
    ttk.Entry(add_row, textvariable=typed, width=24).grid(row=0, column=1, padx=6)

    def add_typed():
        name = typed.get().strip().lower()
        if name:
            if not name.endswith(".exe"):
                name += ".exe"
            if name not in hidden:
                hidden.append(name)
            typed.set("")
            refresh_right()

    ttk.Button(add_row, text="Add", command=add_typed).grid(row=0, column=2)

    buttons = ttk.Frame(frame)
    buttons.grid(row=4, column=0, columnspan=3, sticky="e", **PAD)
    ttk.Button(buttons, text="Save", command=lambda: close(list(hidden))).grid(row=0, column=0, padx=4)
    ttk.Button(buttons, text="Cancel", command=lambda: close(None)).grid(row=0, column=1, padx=4)
    refresh_right()
    win.protocol("WM_DELETE_WINDOW", lambda: close(None))


def edit_hidden_apps(current: list[str], open_apps: list[tuple[str, str]]) -> list[str] | None:
    """Pick apps whose windows get blacked out. Returns the new list, or None if cancelled."""
    return _wait(_ui.open(
        lambda root, finish: _build_hidden_apps(root, finish, current, open_apps)))


# ----- remote access -----

CLIENT_NAME_MAX = 60


def clean_client_name(name: object) -> str:
    """Make a name that came from the internet safe to show: printable characters only
    (no control or direction-changing characters), one line, at most 60 characters."""
    text = name if isinstance(name, str) else ""
    text = "".join(ch if ch.isprintable() else " " for ch in text)
    text = " ".join(text.split())
    if len(text) > CLIENT_NAME_MAX:
        text = text[: CLIENT_NAME_MAX - 1].rstrip() + "…"
    return text or "(no name given)"


def _clock(seconds: float) -> str:
    seconds = max(0, int(seconds + 0.999))
    return f"{seconds // 60}:{seconds % 60:02d}"


ALLOW_GRACE_SECONDS = 30  # extra wait for the Allow window, beyond its own countdown


def _build_allow(root, finish, client_name: str, timeout: float) -> None:
    win = _window(root, "peekaboo: allow Claude to connect?")
    close = _closer(win, finish)
    deadline = time.monotonic() + max(1.0, float(timeout))

    frame = ttk.Frame(win, padding=14)
    frame.grid()
    ttk.Label(
        frame,
        wraplength=420,
        font=("Segoe UI", 11),
        text="Claude wants to connect to peekaboo from the internet.\n\n"
        "If you just clicked Connect in Claude and typed the code, click Allow. "
        "Otherwise click Don't allow.",
    ).grid(sticky="w", **PAD)
    ttk.Label(frame, wraplength=420, text=f"Name it gave: {clean_client_name(client_name)}").grid(
        sticky="w", **PAD
    )
    left = tk.StringVar(master=win)
    ttk.Label(frame, textvariable=left, foreground="#555555").grid(sticky="w", **PAD)

    def deny(*_):
        close(False)

    buttons = ttk.Frame(frame)
    buttons.grid(sticky="e", **PAD)
    ttk.Button(buttons, text="Allow", command=lambda: close(True)).grid(row=0, column=0, padx=4)
    no = ttk.Button(buttons, text="Don't allow", command=deny)
    no.grid(row=0, column=1, padx=4)
    no.focus_set()  # Enter or Space on the keyboard never allows by accident
    win.bind("<Escape>", deny)
    win.protocol("WM_DELETE_WINDOW", deny)
    win.bell()
    start_countdown(
        win, deadline,
        lambda remaining: left.set(
            f"This window closes by itself in {_clock(remaining)} (that counts as Don't allow)."),
        deny,
    )


def ask_allow(client_name: str, timeout: float = 120) -> bool:
    """Ask on the PC whether Claude may connect from the internet. True only if the person
    clicks Allow. Closing the window, Escape or waiting out the timeout means Don't allow.
    Works while another peekaboo window is open (both live on the one Tk thread)."""
    future = _ui.open(lambda root, finish: _build_allow(root, finish, client_name, timeout))
    try:
        return _wait(future, max(1.0, float(timeout)) + ALLOW_GRACE_SECONDS) is True
    except FutureTimeout:
        return False


def _build_pairing_code(root, finish, code: str, minutes: int) -> None:
    win = _window(root, "peekaboo: pairing code")
    close = _closer(win, finish)
    deadline = time.monotonic() + max(1, int(minutes)) * 60

    frame = ttk.Frame(win, padding=14)
    frame.grid()
    ttk.Label(
        frame,
        wraplength=380,
        font=("Segoe UI", 11),
        text=f"Type this code into the Claude sign-in page. It works once, for {minutes} minutes.",
    ).grid(sticky="w", **PAD)
    shown = tk.StringVar(master=win, value=str(code))
    ttk.Label(frame, textvariable=shown, font=("Consolas", 40, "bold")).grid(**PAD)
    left = tk.StringVar(master=win)
    ttk.Label(frame, textvariable=left, wraplength=380, foreground="#555555").grid(sticky="w", **PAD)

    def ran_out():
        shown.set("------")
        left.set("This code has run out. For a new one, click Connect Claude… again (under Remote options).")

    ttk.Button(frame, text="Close", command=lambda: close(None)).grid(sticky="e", **PAD)
    win.bind("<Escape>", lambda *_: close(None))
    win.protocol("WM_DELETE_WINDOW", lambda: close(None))
    start_countdown(win, deadline, lambda remaining: left.set(f"Time left: {_clock(remaining)}"),
                    ran_out)


def show_pairing_code(code: str, minutes: int = 5) -> None:
    """Show the pairing code in big digits with a countdown, until closed."""
    _wait(_ui.open(lambda root, finish: _build_pairing_code(root, finish, code, minutes)))


def _look_time(look: dict) -> float:
    try:
        return float(look.get("time", 0))
    except (TypeError, ValueError):
        return 0.0


def format_look(look: dict) -> str:
    """One line for the list, like '18 Dec 2026, 14:05:09   remote   2 pictures'."""
    stamp = _look_time(look)
    try:
        when = datetime.fromtimestamp(stamp).strftime("%d %b %Y, %H:%M:%S") if stamp else "unknown time"
    except (OverflowError, OSError, ValueError):
        when = "unknown time"
    try:
        # Remote looks keep their number of pictures under the older name "monitors".
        count = int(look.get("pictures", look.get("monitors", 0)))
    except (TypeError, ValueError):
        count = 0
    line = f"{when}   {'remote' if 'monitors' in look else 'this PC'}"
    if isinstance(look.get("what"), str):
        line += f"   {clean_client_name(look['what'])}"
    return line + ("   1 picture" if count == 1 else f"   {count} pictures")


def look_lines(looks: list[dict]) -> list[str]:
    """Lines for the list, newest first."""
    good = [look for look in looks or [] if isinstance(look, dict)]
    return [format_look(look) for look in sorted(good, key=_look_time, reverse=True)]


def _build_looks(root, finish, looks: list[dict]) -> None:
    win = _window(root, "peekaboo: recent looks")
    close = _closer(win, finish)
    lines = look_lines(looks)

    frame = ttk.Frame(win, padding=10)
    frame.grid()
    if not lines:
        ttk.Label(frame, text="Claude hasn't looked yet.", font=("Segoe UI", 11)).grid(**PAD)
    else:
        ttk.Label(frame, text="When Claude looked at your screen (newest first). "
                  "The pictures themselves are never saved.").grid(sticky="w", **PAD)
        box = tk.Listbox(frame, width=66, height=min(18, max(3, len(lines))), activestyle="none")
        for line in lines:
            box.insert("end", line)
        box.grid(**PAD)
    ttk.Button(frame, text="Close", command=lambda: close(None)).grid(sticky="e", **PAD)
    win.bind("<Escape>", lambda *_: close(None))
    win.protocol("WM_DELETE_WINDOW", lambda: close(None))


def show_looks(looks: list[dict]) -> None:
    """Show when Claude last looked, newest first, until closed."""
    _wait(_ui.open(lambda root, finish: _build_looks(root, finish, looks)))


# ----- what Claude sees -----

PREVIEW_SIZE = (900, 520)


def preview_pages(parts: list[Any]) -> list[tuple[str, bytes | None]]:
    """Group a look's texts and pictures into pages: (text, PNG picture or None)."""
    from PIL import Image

    pages: list[tuple[str, bytes | None]] = []
    texts: list[str] = []
    for part in parts:
        if isinstance(part, str):
            texts.append(part)
            continue
        with Image.open(io.BytesIO(part.data)) as img:
            img = img.convert("RGB")
            img.thumbnail(PREVIEW_SIZE)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
        pages.append(("\n".join(texts), buf.getvalue()))
        texts = []
    if texts:
        pages.append(("\n".join(texts), None))
    return pages


def _build_preview(root, finish, pages: list[tuple[str, bytes | None]], heading: str) -> None:
    win = _window(root, "peekaboo: what Claude sees")
    close = _closer(win, finish)
    frame = ttk.Frame(win, padding=10)
    frame.grid()
    ttk.Label(frame, text=heading, wraplength=PREVIEW_SIZE[0]).grid(sticky="w", **PAD)
    book = ttk.Notebook(frame)
    book.grid(**PAD)
    win.pictures = []  # Tk drops pictures nobody holds on to
    for number, (text, png) in enumerate(pages, 1):
        page = ttk.Frame(book, padding=6)
        book.add(page, text=f"Picture {number}" if png else "Text")
        if png:
            picture = tk.PhotoImage(master=win, data=base64.b64encode(png))
            win.pictures.append(picture)
            ttk.Label(page, image=picture).grid(pady=(0, 6))
        box = tk.Text(page, width=110, height=5 if png else 26, wrap="word", font=("Segoe UI", 9))
        box.insert("1.0", text)
        box.configure(state="disabled")
        box.grid(sticky="w")
    ttk.Button(frame, text="Close", command=lambda: close(None)).grid(sticky="e", **PAD)
    win.bind("<Escape>", lambda *_: close(None))
    win.protocol("WM_DELETE_WINDOW", lambda: close(None))


def show_preview(parts: list[Any], heading: str) -> None:
    """Show exactly what one look sends to Claude, until closed."""
    pages = preview_pages(parts)
    _wait(_ui.open(lambda root, finish: _build_preview(root, finish, pages, heading)))


# ----- settings -----


def _build_settings(root, finish, current: dict[str, Any], version: str) -> None:
    win = _window(root, f"peekaboo {version}: settings")
    close = _closer(win, finish)
    frame = ttk.Frame(win, padding=14)
    frame.grid()

    def tick(key: str, text: str):
        value = tk.BooleanVar(master=win, value=current[key])
        ttk.Checkbutton(frame, text=text, variable=value).grid(sticky="w", **PAD)
        return value

    def heading(text: str):
        ttk.Label(frame, text=text, font=("Segoe UI", 10, "bold")).grid(sticky="w", padx=12, pady=(12, 2))

    def row(*buttons):
        line = ttk.Frame(frame)
        line.grid(sticky="w", **PAD)
        for column, (text, then) in enumerate(buttons):
            ttk.Button(line, text=text, command=lambda then=then: done(then)).grid(
                row=0, column=column, padx=(0, 8))

    heading("Privacy")
    count = len(current["hidden_apps"])
    row((f"Hidden apps ({count})…", "hidden_apps"),
        (f"Pause shortcut: {hotkeys.pretty(current['hotkey'])}…", "shortcut"))
    ticks = {"read_text": tick(
        "read_text", "Also send the text that's selected or in view, so Claude reads it exactly")}

    heading("Remote access")
    ticks["remote_notify_looks"] = tick("remote_notify_looks", "Notify me when Claude looks remotely")
    ticks["remote_when_away"] = tick(
        "remote_when_away", "Let Claude look while I'm away (never while the PC is locked)")
    line = ttk.Frame(frame)
    line.grid(sticky="w", **PAD)
    minutes = tk.StringVar(master=win, value=str(current["remote_idle_minutes"]))
    ttk.Label(line, text="Otherwise, I'm away after this many minutes without mouse or keyboard:").grid(row=0, column=0)
    ttk.Spinbox(line, from_=1, to=1440, width=6, textvariable=minutes).grid(row=0, column=1, padx=6)

    heading("Troubleshooting")
    row(("Connect to Claude again", "reconnect"), ("Open peekaboo folder", "folder"))

    def done(then: str | None = None):
        changes: dict[str, Any] = {key: bool(value.get()) for key, value in ticks.items()}
        try:
            changes["remote_idle_minutes"] = max(1, min(1440, int(minutes.get())))
        except ValueError:
            pass  # not a number: keep the old one
        close((changes, then))

    buttons = ttk.Frame(frame)
    buttons.grid(sticky="e", **PAD)
    ttk.Button(buttons, text="Save", command=done).grid(row=0, column=0, padx=4)
    ttk.Button(buttons, text="Cancel", command=lambda: close(None)).grid(row=0, column=1, padx=4)
    win.bind("<Escape>", lambda *_: close(None))
    win.protocol("WM_DELETE_WINDOW", lambda: close(None))


def edit_settings(current: dict[str, Any], version: str) -> tuple[dict[str, Any], str | None] | None:
    """(changed settings, the button clicked: "hidden_apps", "shortcut", "reconnect",
    "folder" or None for Save), or None if cancelled."""
    return _wait(_ui.open(lambda root, finish: _build_settings(root, finish, current, version)))
