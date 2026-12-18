import pytest

from peekaboo import hotkeys


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Ctrl+Alt+P", "Ctrl+Alt+P"),
        ("ctrl + alt + p", "Ctrl+Alt+P"),
        ("alt+ctrl+p", "Ctrl+Alt+P"),
        ("Control+Shift+F9", "Ctrl+Shift+F9"),
        ("win+alt+1", "Alt+Win+1"),
        ("Ctrl+Alt+PageUp", "Ctrl+Alt+PageUp"),
    ],
)
def test_normalize(text, expected):
    assert hotkeys.normalize(text) == expected


@pytest.mark.parametrize("bad", ["", "P", "Shift+P", "Ctrl+Alt", "Ctrl+P+Q", "Ctrl+Alt+é", "Ctrl+Banana"])
def test_rejects(bad):
    with pytest.raises(hotkeys.HotkeyError):
        hotkeys.normalize(bad)


def test_to_pynput():
    assert hotkeys.to_pynput("Ctrl+Alt+P") == "<ctrl>+<alt>+p"
    assert hotkeys.to_pynput("Ctrl+Shift+F9") == "<ctrl>+<shift>+<f9>"
    assert hotkeys.to_pynput("Win+Space") == "<cmd>+<space>"


def test_pretty():
    assert hotkeys.pretty("ctrl+alt+p") == "Ctrl + Alt + P"


def test_from_vk():
    assert hotkeys.from_vk(0x50) == "P"
    assert hotkeys.from_vk(0x31) == "1"
    assert hotkeys.from_vk(0x70) == "F1"
    assert hotkeys.from_vk(0x7B) == "F12"
    assert hotkeys.from_vk(0x11) is None  # Ctrl alone
