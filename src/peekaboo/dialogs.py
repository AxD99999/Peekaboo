"""The two small windows: changing the pause shortcut, and choosing hidden apps.

Each function opens its own window, waits until it's closed and returns the result.
Run them on their own thread (the tray app does this).
"""

from __future__ import annotations

import tkinter as tk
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
