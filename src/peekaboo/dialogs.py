"""The small peekaboo windows: the pause shortcut, hidden apps, and remote access
(the Allow question, the pairing code and the list of remote looks).

Each function opens its own window, waits until it's closed and returns the result.
Run them on their own thread (the tray app does this).
"""

from __future__ import annotations

import time
import tkinter as tk
from datetime import datetime
from tkinter import ttk

from . import hotkeys, winapi

PAD = {"padx": 12, "pady": 6}


def _window(title: str) -> tk.Tk:
    root = tk.Tk()
    root.title(title)
    root.resizable(False, False)
    root.attributes("-topmost", True)
    root.after(50, root.focus_force)
    return root


def ask_shortcut(current: str) -> str | None:
    """Let the person press a new key combination. Returns it, or None if cancelled."""
    root = _window("peekaboo: pause shortcut")
    result: dict[str, str | None] = {"value": None}
    value = tk.StringVar(value=hotkeys.pretty(current))
    message = tk.StringVar(value="Click in the box, then press the keys you want to use together.")

    frame = ttk.Frame(root, padding=10)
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
            result["value"] = hotkeys.normalize(value.get())
        except hotkeys.HotkeyError as exc:
            message.set(str(exc))
            return
        root.destroy()

    buttons = ttk.Frame(frame)
    buttons.grid(sticky="e", **PAD)
    ttk.Button(buttons, text="Save", command=save).grid(row=0, column=0, padx=4)
    ttk.Button(buttons, text="Cancel", command=root.destroy).grid(row=0, column=1, padx=4)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()
    return result["value"]


def edit_hidden_apps(current: list[str], open_apps: list[tuple[str, str]]) -> list[str] | None:
    """Pick apps whose windows get blacked out. Returns the new list, or None if cancelled."""
    root = _window("peekaboo: hidden apps")
    hidden = list(current)
    result: dict[str, list[str] | None] = {"value": None}

    frame = ttk.Frame(root, padding=10)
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

    typed = tk.StringVar()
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

    def done():
        result["value"] = list(hidden)
        root.destroy()

    buttons = ttk.Frame(frame)
    buttons.grid(row=4, column=0, columnspan=3, sticky="e", **PAD)
    ttk.Button(buttons, text="Save", command=done).grid(row=0, column=0, padx=4)
    ttk.Button(buttons, text="Cancel", command=root.destroy).grid(row=0, column=1, padx=4)
    refresh_right()
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()
    return result["value"]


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


def ask_allow(client_name: str, timeout: float = 120) -> bool:
    """Ask on the PC whether Claude may connect from the internet. True only if the person
    clicks Allow. Closing the window, Escape or waiting out the timeout means Don't allow."""
    root = _window("peekaboo: allow Claude to connect?")
    result = {"allowed": False}
    deadline = time.monotonic() + max(1.0, float(timeout))

    frame = ttk.Frame(root, padding=14)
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
    left = tk.StringVar()
    ttk.Label(frame, textvariable=left, foreground="#555555").grid(sticky="w", **PAD)

    def allow():
        result["allowed"] = True
        root.destroy()

    def deny(*_):
        result["allowed"] = False
        root.destroy()

    def tick():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            deny()
            return
        left.set(f"This window closes by itself in {_clock(remaining)} (that counts as Don't allow).")
        root.after(500, tick)

    buttons = ttk.Frame(frame)
    buttons.grid(sticky="e", **PAD)
    ttk.Button(buttons, text="Allow", command=allow).grid(row=0, column=0, padx=4)
    no = ttk.Button(buttons, text="Don't allow", command=deny)
    no.grid(row=0, column=1, padx=4)
    no.focus_set()  # Enter or Space on the keyboard never allows by accident
    root.bind("<Escape>", deny)
    root.protocol("WM_DELETE_WINDOW", deny)
    root.bell()
    tick()
    root.mainloop()
    return result["allowed"]


def show_pairing_code(code: str, minutes: int = 5) -> None:
    """Show the pairing code in big digits with a countdown, until closed."""
    root = _window("peekaboo: pairing code")
    deadline = time.monotonic() + max(1, int(minutes)) * 60

    frame = ttk.Frame(root, padding=14)
    frame.grid()
    ttk.Label(
        frame,
        wraplength=380,
        font=("Segoe UI", 11),
        text=f"Type this code into the Claude sign-in page. It works once, for {minutes} minutes.",
    ).grid(sticky="w", **PAD)
    shown = tk.StringVar(value=str(code))
    ttk.Label(frame, textvariable=shown, font=("Consolas", 40, "bold")).grid(**PAD)
    left = tk.StringVar()
    ttk.Label(frame, textvariable=left, wraplength=380, foreground="#555555").grid(sticky="w", **PAD)

    def tick():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            shown.set("------")
            left.set("This code has run out. For a new one, click Connect Claude… in the peekaboo menu.")
            return
        left.set(f"Time left: {_clock(remaining)}")
        root.after(500, tick)

    ttk.Button(frame, text="Close", command=root.destroy).grid(sticky="e", **PAD)
    root.bind("<Escape>", lambda *_: root.destroy())
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    tick()
    root.mainloop()


def _look_time(look: dict) -> float:
    try:
        return float(look.get("time", 0))
    except (TypeError, ValueError):
        return 0.0


def format_remote_look(look: dict) -> str:
    """One line for the remote looks list, in local time, like '18 Dec 2026, 14:05:09   2 monitors'."""
    stamp = _look_time(look)
    try:
        when = datetime.fromtimestamp(stamp).strftime("%d %b %Y, %H:%M:%S") if stamp else "unknown time"
    except (OverflowError, OSError, ValueError):
        when = "unknown time"
    try:
        count = int(look.get("monitors", 0))
    except (TypeError, ValueError):
        count = 0
    monitors = "1 monitor" if count == 1 else f"{count} monitors"
    return f"{when}   {monitors}"


def remote_look_lines(looks: list[dict]) -> list[str]:
    """Lines for the list, newest first."""
    good = [look for look in looks or [] if isinstance(look, dict)]
    return [format_remote_look(look) for look in sorted(good, key=_look_time, reverse=True)]


def show_remote_looks(looks: list[dict]) -> None:
    """Show when Claude last looked remotely, newest first."""
    root = _window("peekaboo: remote looks")
    lines = remote_look_lines(looks)

    frame = ttk.Frame(root, padding=10)
    frame.grid()
    if not lines:
        ttk.Label(frame, text="Claude hasn't looked remotely yet.", font=("Segoe UI", 11)).grid(**PAD)
    else:
        ttk.Label(
            frame, text="When Claude looked at your screen from the cloud (newest first):"
        ).grid(sticky="w", **PAD)
        box = tk.Listbox(frame, width=44, height=min(15, max(3, len(lines))), activestyle="none")
        for line in lines:
            box.insert("end", line)
        box.grid(**PAD)
    ttk.Button(frame, text="Close", command=root.destroy).grid(sticky="e", **PAD)
    root.bind("<Escape>", lambda *_: root.destroy())
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()
