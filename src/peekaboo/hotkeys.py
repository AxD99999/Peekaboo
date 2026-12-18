"""Turning shortcut text like "Ctrl+Alt+P" into what the keyboard library needs."""

from __future__ import annotations

MODIFIER_ALIASES = {
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "ctl": "Ctrl",
    "alt": "Alt",
    "shift": "Shift",
    "win": "Win",
    "windows": "Win",
    "cmd": "Win",
    "super": "Win",
}
MODIFIER_ORDER = ["Ctrl", "Alt", "Shift", "Win"]
PYNPUT_MODIFIERS = {"Ctrl": "<ctrl>", "Alt": "<alt>", "Shift": "<shift>", "Win": "<cmd>"}

# Named keys we accept, with their pynput spelling.
NAMED_KEYS = {
    "Space": "<space>",
    "Home": "<home>",
    "End": "<end>",
    "Insert": "<insert>",
    "Delete": "<delete>",
    "PageUp": "<page_up>",
    "PageDown": "<page_down>",
    "Pause": "<pause>",
    "ScrollLock": "<scroll_lock>",
}
_NAMED_LOOKUP = {name.lower(): name for name in NAMED_KEYS}
_NAMED_LOOKUP.update({"pgup": "PageUp", "pgdn": "PageDown", "del": "Delete", "ins": "Insert"})


class HotkeyError(ValueError):
    """The shortcut text isn't something we can use."""


def _key_name(token: str) -> str:
    low = token.lower()
    if len(token) == 1 and token.isascii() and token.isalnum():
        return token.upper()
    if low.startswith("f") and low[1:].isdigit() and 1 <= int(low[1:]) <= 24:
        return f"F{int(low[1:])}"
    if low in _NAMED_LOOKUP:
        return _NAMED_LOOKUP[low]
    raise HotkeyError(f'"{token}" isn\'t a key peekaboo can use. Try a letter, a number or F1 to F12.')


def parse(text: str) -> tuple[list[str], str]:
    """Return (modifiers in standard order, key) or raise HotkeyError."""
    tokens = [t.strip() for t in str(text).replace(" ", "").split("+") if t.strip()]
    if not tokens:
        raise HotkeyError("Press a key combination, for example Ctrl + Alt + P.")
    mods: set[str] = set()
    key: str | None = None
    for token in tokens:
        mod = MODIFIER_ALIASES.get(token.lower())
        if mod:
            mods.add(mod)
            continue
        if key is not None:
            raise HotkeyError("Use just one key together with Ctrl, Alt, Shift or Win.")
        key = _key_name(token)
    if key is None:
        raise HotkeyError("Add a letter, number or F key to go with Ctrl, Alt, Shift or Win.")
    if not mods & {"Ctrl", "Alt", "Win"}:
        raise HotkeyError("Include Ctrl, Alt or Win, so the shortcut doesn't clash with normal typing.")
    return [m for m in MODIFIER_ORDER if m in mods], key


def normalize(text: str) -> str:
    mods, key = parse(text)
    return "+".join(mods + [key])


def pretty(text: str) -> str:
    """Ctrl+Alt+P -> Ctrl + Alt + P, for showing to people."""
    try:
        return " + ".join(normalize(text).split("+"))
    except HotkeyError:
        return text


def to_pynput(text: str) -> str:
    mods, key = parse(text)
    parts = [PYNPUT_MODIFIERS[m] for m in mods]
    if key in NAMED_KEYS:
        parts.append(NAMED_KEYS[key])
    elif len(key) > 1:  # F keys
        parts.append(f"<{key.lower()}>")
    else:
        parts.append(key.lower())
    return "+".join(parts)


def from_vk(vk: int) -> str | None:
    """Windows virtual-key code -> key name, or None for keys we ignore (like Ctrl itself)."""
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        return chr(vk)
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x6F}"
    return {
        0x20: "Space",
        0x24: "Home",
        0x23: "End",
        0x2D: "Insert",
        0x2E: "Delete",
        0x21: "PageUp",
        0x22: "PageDown",
        0x13: "Pause",
        0x91: "ScrollLock",
    }.get(vk)
