"""Taking the screenshots: the window in use, the monitors, or one area up close.

Hidden apps are blacked out before anything leaves this module. The rules:

- Every monitor is grabbed first, and only then are the pictures shrunk and compressed, so
  a window can't move out from under its black box in between.
- The hidden windows' positions are read before and after the grab. If they changed, the
  grab is thrown away and tried again; if they never hold still, there is no screenshot.
- Only the parts of a hidden window that can be seen are blacked out. A window counts as
  covering what's behind it only if it's known to be solid (see ``winapi.Window.solid``);
  when in doubt, the hidden app's whole area is blacked out.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from PIL import Image

from . import imaging, winapi
from .imaging import Rect

TRIES = 6
SETTLE_SECONDS = 0.3  # long enough for a closing or minimizing window's animation to end
OVERVIEW_SIDE = 1100  # longest side of the small monitor overviews
FOCUS_SHARE = 0.65  # part of the size budget that goes to the window in use
FILLS_MONITOR = 0.8  # a window this big doesn't need an overview of its own monitor too
MIN_WINDOW_SIDE = 60
MAX_LISTED_WINDOWS = 15

# The app the person is typing the question in. "This" means whatever is behind it.
CLAUDE_EXES = {"claude.exe"}


@dataclass(frozen=True)
class Want:
    """What Claude asked for. The default is the window in use plus small overviews."""

    monitor: int = 0  # 1-based; 0 = not a particular one
    area: tuple[float, float, float, float] | None = None  # left, top, right, bottom in %
    window: str = ""  # part of a window's title


@dataclass
class Shot:
    label: str
    screen_size: tuple[int, int]  # real size of what the picture shows, in pixels
    image_size: tuple[int, int]  # size of the picture sent to Claude
    hidden_areas: int
    data: bytes
    fmt: str  # "png" or "jpeg"


@dataclass
class Look:
    shots: list[Shot]
    notes: list[str] = field(default_factory=list)
    focus: winapi.Window | None = None  # the window the sharp picture shows


class LookError(ValueError):
    """No screenshot. The message is written for Claude."""


# ----- hidden apps -----


def is_hidden(window: winapi.Window, hidden: set[str]) -> bool:
    if window.exe:
        return window.exe in hidden
    # Windows won't say which app this is. If the person hides apps, play safe.
    return bool(hidden and window.title)


def visible_parts(index: int, windows: list[winapi.Window]) -> list[Rect]:
    """The parts of windows[index] not covered by solid windows in front of it.
    ``windows`` is ordered front to back."""
    parts = [windows[index].rect]
    for above in windows[:index]:
        if above.solid:
            parts = imaging.subtract(parts, above.solid_rect)
            if not parts:
                break
    return parts


def hidden_rects(windows: list[winapi.Window], hidden: set[str]) -> list[Rect]:
    rects: list[Rect] = []
    for index, window in enumerate(windows):
        if is_hidden(window, hidden):
            rects += visible_parts(index, windows)
    return rects


def _grab_all(sct, monitors, hidden: set[str]) -> tuple[list[Image.Image], list[winapi.Window], list[Rect]]:
    """Every monitor's pixels, with the windows and hidden areas that match them."""

    def grab() -> list[Image.Image]:
        raws = [sct.grab(mon) for mon in monitors]
        return [Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX") for raw in raws]

    if not hidden:
        return grab(), winapi.list_windows(), []
    before = hidden_rects(winapi.list_windows(), hidden)
    for _ in range(TRIES):
        time.sleep(SETTLE_SECONDS)
        now = hidden_rects(winapi.list_windows(), hidden)
        if now != before:
            before = now
            continue
        winapi.wait_for_screen_update()
        images = grab()
        windows = winapi.list_windows()
        after = hidden_rects(windows, hidden)
        if after == before:
            return images, windows, after
        before = after
    raise LookError(
        "No screenshot was taken: a window the user hides from you kept moving, so peekaboo "
        "couldn't be sure to cover it. Try again in a moment."
    )


# ----- choosing what to show -----


def _monitor_rect(mon) -> Rect:
    return mon["left"], mon["top"], mon["left"] + mon["width"], mon["top"] + mon["height"]


def _home_monitor(rect: Rect, monitors) -> tuple[int, Rect] | None:
    """(monitor index, the part of rect on it) for the monitor showing most of rect."""
    best = None
    for index, mon in enumerate(monitors):
        part = imaging.intersect(rect, _monitor_rect(mon))
        if part and (best is None or imaging.area(part) > imaging.area(best[1])):
            best = (index, part)
    return best


def _showable(window: winapi.Window, monitors) -> bool:
    if not window.title or window.exe in winapi.OWN_EXES or window.is_desktop:
        return False
    home = _home_monitor(window.rect, monitors)
    if home is None:
        return False
    l, t, r, b = home[1]
    return r - l >= MIN_WINDOW_SIDE and b - t >= MIN_WINDOW_SIDE


def on_screen(windows: list[winapi.Window], hidden: set[str], monitors) -> list[winapi.Window]:
    """Titled windows at least partly in view, front to back, hidden apps left out."""
    return [
        w for i, w in enumerate(windows)
        if not is_hidden(w, hidden) and _showable(w, monitors) and visible_parts(i, windows)
    ]


def pick_focus(candidates: list[winapi.Window], front: int) -> winapi.Window | None:
    """The window the person most likely means: the active one, or if that's the Claude app
    itself, the next one behind it. Always-on-top windows only count when active."""
    for window in candidates:
        if window.hwnd == front and window.exe not in CLAUDE_EXES:
            return window
    rest = [w for w in candidates if w.exe not in CLAUDE_EXES]
    return next((w for w in rest if not w.topmost), rest[0] if rest else None)


def find_window(candidates: list[winapi.Window], text: str) -> winapi.Window:
    wanted = text.strip().casefold()
    for window in candidates:
        if wanted in window.title.casefold():
            return window
    names = ", ".join(f'"{clean_title(w.title)}"' for w in candidates[:MAX_LISTED_WINDOWS])
    raise LookError(
        f'No window on screen has "{clean_title(text)}" in its title. '
        + (f"On screen now: {names}." if names else "No windows are on screen.")
    )


def clean_title(title: str, limit: int = 100) -> str:
    text = " ".join("".join(c if c.isprintable() else " " for c in title).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _percent(rect: Rect, mon) -> str:
    l, t, r, b = rect
    w, h = mon["width"], mon["height"]
    return "[{:.0f}, {:.0f}, {:.0f}, {:.0f}]".format(
        100 * (l - mon["left"]) / w, 100 * (t - mon["top"]) / h,
        100 * (r - mon["left"]) / w, 100 * (b - mon["top"]) / h,
    )


def _area_rect(area: tuple[float, float, float, float], mon) -> Rect:
    l, t, r, b = (min(100.0, max(0.0, float(v))) for v in area)
    if l >= r or t >= b:
        raise LookError(
            "area must be [left, top, right, bottom] in percent of the monitor, with left "
            "less than right and top less than bottom, for example [0, 50, 50, 100] for the "
            "bottom left quarter."
        )
    w, h = mon["width"], mon["height"]
    left, top = int(w * l / 100), int(h * t / 100)
    right, bottom = max(left + 16, round(w * r / 100)), max(top + 16, round(h * b / 100))
    left, top = min(left, w - 16), min(top, h - 16)
    return (mon["left"] + left, mon["top"] + top,
            mon["left"] + min(w, right), mon["top"] + min(h, bottom))


# ----- the look -----


def take(want: Want, settings: dict[str, Any]) -> Look:
    import mss  # imported here so tests can run without a screen

    winapi.set_dpi_aware()
    hidden = {a.lower() for a in settings.get("hidden_apps", [])}
    with mss.mss() as sct:
        monitors = sct.monitors[1:]  # [0] is the whole desktop combined
        if not monitors:
            raise RuntimeError("Windows didn't report any monitors.")
        _check_want(want, len(monitors))
        images, windows, black = _grab_all(sct, monitors, hidden)
    blacked = []
    for img, mon in zip(images, monitors):
        rects = imaging.rects_for_monitor(black, mon)
        imaging.black_out(img, rects)
        blacked.append(rects)

    side = settings.get("max_image_side", 2576)
    budget = settings.get("max_total_kb", 700) * 1024

    def shot(index: int, rect: Rect, label: str, max_side: int, max_bytes: int) -> Shot:
        mon = monitors[index]
        left, top = mon["left"], mon["top"]
        local = (rect[0] - left, rect[1] - top, rect[2] - left, rect[3] - top)
        small = imaging.shrink(images[index].crop(local), max_side)
        data, fmt, size = imaging.encode(small, max(50_000, int(max_bytes)))
        return Shot(
            label=label,
            screen_size=(local[2] - local[0], local[3] - local[1]),
            image_size=size,
            hidden_areas=sum(1 for r in blacked[index] if imaging.intersect(r, local)),
            data=data,
            fmt=fmt,
        )

    def name(index: int) -> str:
        mon = monitors[index]
        main = " (main screen)" if mon["left"] == 0 and mon["top"] == 0 else ""
        return f"Monitor {index + 1}{main}"

    candidates = on_screen(windows, hidden, monitors)
    front = winapi.foreground_window()
    look = Look(shots=[])

    if want.area is not None or (want.monitor and not want.window):
        index = max(1, want.monitor) - 1
        mon = monitors[index]
        rect = _area_rect(want.area, mon) if want.area is not None else _monitor_rect(mon)
        label = name(index)
        if want.area is not None:
            label += f", close-up of area {_percent(rect, mon)}"
        look.shots.append(shot(index, rect, label, side, budget))
        return look

    if want.window:
        look.focus = find_window(candidates, want.window)
    else:
        look.focus = pick_focus(candidates, front)

    if look.focus is not None:
        index, part = _home_monitor(look.focus.rect, monitors)
        label = (f'Window "{clean_title(look.focus.title)}" ({look.focus.exe or "unknown app"}), '
                 f"at area {_percent(part, monitors[index])} of monitor {index + 1}")
        share = 1.0 if want.window else FOCUS_SHARE
        filled = imaging.area(part) >= FILLS_MONITOR * imaging.area(_monitor_rect(monitors[index]))
        others = [] if want.window else [
            i for i in range(len(monitors)) if not (filled and i == index)
        ]
        look.shots.append(shot(index, part, label, side, budget * (share if others else 1.0)))
        left_over = budget * (1 - share)
        for i in others:
            look.shots.append(shot(i, _monitor_rect(monitors[i]), f"{name(i)}, small overview",
                                   min(side, OVERVIEW_SIDE), left_over / len(others)))
    else:
        for i in range(len(monitors)):
            look.shots.append(shot(i, _monitor_rect(monitors[i]), name(i), side, budget / len(monitors)))

    look.notes = _notes(windows, candidates, front, look.focus, hidden, monitors)
    return look


def _check_want(want: Want, count: int) -> None:
    if want.monitor < 0 or want.monitor > count:
        raise LookError(
            f"There is no monitor {want.monitor}. This PC has {count} monitor(s); "
            "use 0 for the usual view."
        )
    if want.area is not None and want.window:
        raise LookError("Use either window or area, not both.")
    if want.area is not None and not want.monitor and count > 1:
        raise LookError(f"Say which monitor (1 to {count}) the area is on.")


def _notes(windows, candidates, front, focus, hidden, monitors) -> list[str]:
    notes = [f"The user has {len(monitors)} monitor(s)."]
    active = next((w for w in windows if w.hwnd == front), None)
    if active is not None and is_hidden(active, hidden):
        notes.append("The user is in an app they hide from you.")
    elif active is not None and focus is not None and active.hwnd == focus.hwnd:
        notes.append("The first picture is the window the user is in.")
    mouse = winapi.cursor_position()
    if mouse is not None:
        for index, mon in enumerate(monitors):
            l, t, r, b = _monitor_rect(mon)
            if l <= mouse[0] < r and t <= mouse[1] < b:
                notes.append(
                    f"The mouse is on monitor {index + 1}, {100 * (mouse[0] - l) / (r - l):.0f}% "
                    f"from the left and {100 * (mouse[1] - t) / (b - t):.0f}% from the top."
                )
    if len(candidates) > 1:
        titles = "; ".join(clean_title(w.title) for w in candidates[:MAX_LISTED_WINDOWS])
        notes.append(f"Windows in view, front to back: {titles}.")
    return notes
