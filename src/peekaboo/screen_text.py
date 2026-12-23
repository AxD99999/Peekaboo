"""The exact text in the window in use: what's selected, or else what's in view.

Uses UI Automation, the part of Windows that screen readers use. Not every app supports
it, and some answer slowly, so this is always a bonus: any failure or delay means None and
Claude works from the picture alone. Password boxes are never read.
"""

from __future__ import annotations

import sys
import threading
from dataclasses import dataclass

from . import settings as st
from . import winapi

MAX_CHARS = 6000
TIMEOUT_SECONDS = 2.5
MAX_ELEMENTS = 12

_TEXT_PATTERN = 10014
_CONTROL_TYPE = 30003
_IS_PASSWORD = 30019
_IS_OFFSCREEN = 30022
_HAS_TEXT_PATTERN = 30040
_EDIT, _DOCUMENT, _TEXT = 50004, 50030, 50020
_DESCENDANTS = 4

_busy = threading.Lock()  # held while a read runs, so stuck apps can't pile up threads


@dataclass(frozen=True)
class ScreenText:
    text: str
    selected: bool


def tidy(text: str, limit: int = MAX_CHARS) -> str:
    """Normal line ends, no control or placeholder characters, at most ``limit`` long."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\ufffc", "")
    text = "".join(c for c in text if c in "\n\t" or c.isprintable())
    lines = [line.rstrip() for line in text.split("\n")]
    kept: list[str] = []
    for line in lines:
        if line or (kept and kept[-1]):
            kept.append(line)
    text = "\n".join(kept).strip("\n")
    return text if len(text) <= limit else text[:limit] + "\n[cut off here]"


def read(hwnd: int, timeout: float = TIMEOUT_SECONDS) -> ScreenText | None:
    """Text from the window, or None if there's none, it fails, or it takes too long."""
    # Waiting here covers a first look that comes while warm_up is still loading.
    if sys.platform != "win32":
        return None
    if not _busy.acquire(timeout=timeout):
        st.log("reading text skipped: still busy with an earlier read")
        return None
    result: list[ScreenText | None] = []

    def work():
        try:
            result.append(_read(hwnd))
        except Exception as exc:
            st.log(f"reading text failed: {type(exc).__name__}")
        finally:
            _busy.release()

    thread = threading.Thread(target=work, name="peekaboo-text", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        st.log("reading text took too long, skipped")
    return result[0] if result else None


def warm_up() -> None:
    """Load UI Automation in the background: the first use in a process takes a while."""
    if sys.platform != "win32" or not _busy.acquire(blocking=False):
        return

    def work():
        try:
            _automation()
        except Exception as exc:
            st.log(f"reading text isn't available: {exc!r}")
        finally:
            _busy.release()

    threading.Thread(target=work, name="peekaboo-text", daemon=True).start()


def _automation():
    # Multi-threaded COM; must be set before the first import of comtypes.
    if "comtypes" not in sys.modules:
        sys.coinit_flags = 0  # type: ignore[attr-defined]
    import comtypes
    import comtypes.client

    comtypes.CoInitializeEx(0)
    uia = comtypes.client.GetModule("UIAutomationCore.dll")
    return uia, comtypes.client.CreateObject(uia.CUIAutomation, interface=uia.IUIAutomation)


def _read(hwnd: int) -> ScreenText | None:
    uia, auto = _automation()
    window = auto.ElementFromHandle(hwnd)
    kinds = auto.CreatePropertyCondition(_CONTROL_TYPE, _EDIT)
    for kind in (_DOCUMENT, _TEXT):  # Text: that's what Windows Terminal uses
        kinds = auto.CreateOrCondition(kinds, auto.CreatePropertyCondition(_CONTROL_TYPE, kind))
    readable = auto.CreateAndCondition(
        auto.CreatePropertyCondition(_IS_PASSWORD, False),
        auto.CreatePropertyCondition(_IS_OFFSCREEN, False),
    )

    def find(kind, has_text: bool):
        wanted = auto.CreateAndCondition(auto.CreateAndCondition(kind, readable),
                                         auto.CreatePropertyCondition(_HAS_TEXT_PATTERN, has_text))
        found = window.FindAll(_DESCENDANTS, wanted)
        elements = [found.GetElement(i) for i in range(min(found.Length, MAX_ELEMENTS))]
        # The one with the keyboard first; the rest in the window's own order.
        elements.sort(key=lambda e: not e.CurrentHasKeyboardFocus)
        return elements

    elements = find(kinds, True)
    patterns = [
        e.GetCurrentPattern(_TEXT_PATTERN).QueryInterface(uia.IUIAutomationTextPattern)
        for e in elements
    ]
    for pattern in patterns:
        text = _joined(pattern, "GetSelection")
        if text.strip():
            return ScreenText(text, True)
    # Older text boxes don't offer their text that way, but can be asked for the selection.
    for box in find(auto.CreatePropertyCondition(_CONTROL_TYPE, _EDIT), False):
        name = (box.CurrentClassName or "").upper()
        if box.CurrentNativeWindowHandle and "EDIT" in name and "RICH" not in name:
            text = tidy(winapi.edit_box_selection(box.CurrentNativeWindowHandle))
            if text.strip():
                return ScreenText(text, True)
    texts = [_joined(p, "GetVisibleRanges") for p in patterns]
    if elements and elements[0].CurrentHasKeyboardFocus and texts[0].strip():
        return ScreenText(texts[0], False)
    longest = max(texts, key=len, default="")
    if not longest.strip():
        st.log(f"no text found ({len(elements)} text element(s) in the window)")
    return ScreenText(longest, False) if longest.strip() else None


def _joined(pattern, method: str) -> str:
    try:
        ranges = getattr(pattern, method)()
        if not ranges:
            return ""
        parts = [ranges.GetElement(i).GetText(MAX_CHARS + 1) or "" for i in range(ranges.Length)]
    except Exception as exc:  # many apps support only part of this
        st.log(f"{method} not supported there: {type(exc).__name__}")
        return ""
    return tidy("\n".join(parts))
