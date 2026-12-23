"""Choosing, hiding and cropping, with a pretend screen."""

import io
import sys
import types

import pytest
from PIL import Image

from peekaboo import capture, imaging, winapi
from peekaboo.capture import LookError, Want
from peekaboo.winapi import Window

RED = (255, 0, 0)
MONITORS = [
    {"left": 0, "top": 0, "width": 1920, "height": 1080},
    {"left": 1920, "top": 0, "width": 1920, "height": 1080},
]


class Screen:
    """Windows front to back; hidden-app windows ("bank.exe") are painted red."""

    def __init__(self, monkeypatch, windows, front=0, monitors=MONITORS):
        self.windows, self.front, self.monitors = windows, front, monitors
        self.after_grab = lambda n: None
        self.grabs = 0
        screen = self

        class Mss:
            monitors = [{}, *screen.monitors]

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def grab(self, mon):
                img = Image.new("RGB", (mon["width"], mon["height"]), "white")
                for w in reversed(screen.windows):
                    l, t, r, b = w.rect
                    img.paste(RED if w.exe == "bank.exe" else (0, 0, 255),
                              (l - mon["left"], t - mon["top"], r - mon["left"], b - mon["top"]))
                screen.grabs += 1
                screen.after_grab(screen.grabs)
                return types.SimpleNamespace(size=img.size, bgra=img.convert("RGBA").tobytes("raw", "BGRA"))

        monkeypatch.setitem(sys.modules, "mss", types.SimpleNamespace(mss=Mss))
        monkeypatch.setattr(winapi, "list_windows", lambda: list(self.windows))
        monkeypatch.setattr(winapi, "foreground_window", lambda: self.front)
        monkeypatch.setattr(winapi, "cursor_position", lambda: (2880, 540))
        monkeypatch.setattr(capture, "SETTLE_SECONDS", 0)


def picture(shot):
    return Image.open(io.BytesIO(shot.data)).convert("RGB")


def red(look):
    return sum(count for s in look.shots
               for count, (r, g, b) in picture(s).getcolors(1 << 24) if r > 150 and g < 90 and b < 90)


def bank(rect, hwnd=9):
    return Window(hwnd, "bank.exe", "My secret balance", rect)


HIDE = {"hidden_apps": ["Bank.exe"]}


def test_hidden_window_moving_between_monitors_never_shows(monkeypatch):
    screen = Screen(monkeypatch, [bank((1920, 0, 2320, 400))])

    def drag(grabs):
        if grabs == 1:
            screen.windows = [bank((2720, 0, 3120, 400))]

    screen.after_grab = drag
    look = capture.take(Want(), HIDE)
    assert red(look) == 0
    assert screen.grabs == 4  # the first try was thrown away
    assert "balance" not in " ".join(look.notes)


def test_hidden_window_that_never_holds_still_means_no_picture(monkeypatch):
    screen = Screen(monkeypatch, [bank((0, 0, 400, 400))])

    def shake(grabs):
        screen.windows = [bank((grabs, 0, grabs + 400, 400))]

    screen.after_grab = shake
    with pytest.raises(LookError, match="No screenshot"):
        capture.take(Want(), HIDE)


def test_window_in_front_of_a_hidden_app_stays_readable(monkeypatch):
    chrome = Window(1, "chrome.exe", "Docs", (0, 0, 1920, 1080), maximized=True)
    Screen(monkeypatch, [chrome, bank((0, 0, 1920, 1080))], front=1)
    look = capture.take(Want(), HIDE)
    assert picture(look.shots[0]).getpixel((500, 500))[2] > 240
    assert look.shots[0].hidden_areas == 0


@pytest.mark.parametrize("front", [
    Window(1, "alacritty.exe", "shell", (0, 0, 1920, 1080), maximized=True),  # not known solid
    Window(1, "chrome.exe", "Docs", (0, 0, 1920, 1080), maximized=True, see_through=True),
])
def test_maybe_see_through_window_doesnt_uncover(monkeypatch, front):
    Screen(monkeypatch, [front, bank((0, 0, 1920, 1080))], front=1)
    look = capture.take(Want(), HIDE)
    assert picture(look.shots[0]).getpixel((500, 500)) == (0, 0, 0)


def test_unknown_app_is_hidden_when_hiding_apps():
    unknown = Window(1, "", "Something", (0, 0, 9, 9))
    assert capture.is_hidden(unknown, {"bank.exe"}) and not capture.is_hidden(unknown, set())


def test_default_is_the_active_window_sharp_plus_overviews(monkeypatch):
    note = Window(1, "notepad.exe", "Letter", (100, 100, 900, 700))
    Screen(monkeypatch, [note, Window(2, "x.exe", "Other", (1920, 0, 3840, 1080))], front=1)
    look = capture.take(Want(), {})
    assert [s.image_size for s in look.shots] == [(800, 600), (1100, 619), (1100, 619)]
    assert look.focus is note and '"Letter"' in look.shots[0].label
    notes = " ".join(look.notes)
    assert "monitor 2, 50% from the left" in notes and "Letter; Other" in notes


def test_claude_itself_is_skipped(monkeypatch):
    claude = Window(1, "claude.exe", "Claude", (0, 0, 800, 800))
    pinned = Window(2, "timer.exe", "Timer", (1000, 0, 1200, 200), topmost=True)
    word = Window(3, "winword.exe", "Essay", (500, 100, 1900, 1000))
    Screen(monkeypatch, [pinned, claude, word], front=1)
    assert capture.take(Want(), {}).focus is word


def test_covered_windows_arent_mentioned(monkeypatch):
    chrome = Window(1, "chrome.exe", "Docs", (0, 0, 1920, 1080), maximized=True)
    under = Window(2, "mail.exe", "Private mail", (100, 100, 800, 800))
    Screen(monkeypatch, [chrome, under], front=1)
    assert "Private" not in " ".join(capture.take(Want(), {}).notes)
    with pytest.raises(LookError, match="No window on screen"):
        capture.take(Want(window="private"), {})


def test_hidden_window_cant_be_asked_for(monkeypatch):
    Screen(monkeypatch, [bank((0, 0, 800, 800))])
    with pytest.raises(LookError) as err:
        capture.take(Want(window="secret"), HIDE)
    assert "balance" not in str(err.value)


def test_close_up_is_full_resolution(monkeypatch):
    big = [{"left": 0, "top": 0, "width": 3840, "height": 2160}]
    Screen(monkeypatch, [], monitors=big)
    look = capture.take(Want(area=(50, 50, 100, 100)), {})
    assert look.shots[0].image_size == look.shots[0].screen_size == (1920, 1080)


@pytest.mark.parametrize("want", [
    Want(monitor=3), Want(area=(0, 0, 50, 50)), Want(monitor=1, area=(50, 0, 50, 10)),
    Want(monitor=1, area=(0, 0, 9, 9), window="x"),
])
def test_requests_that_make_no_sense(monkeypatch, want):
    Screen(monkeypatch, [])
    with pytest.raises(LookError):
        capture.take(want, {})


def test_tiny_area_at_the_very_edge(monkeypatch):
    Screen(monkeypatch, [])
    look = capture.take(Want(monitor=2, area=(99.99, 99.99, 100, 100)), {})
    assert min(look.shots[0].screen_size) >= 16


def test_subtract():
    left = imaging.subtract([(0, 0, 10, 10)], (2, 2, 5, 5))
    assert sum(map(imaging.area, left)) == 91
    assert imaging.subtract([(0, 0, 10, 10)], (0, 0, 10, 10)) == []
    assert imaging.subtract([(0, 0, 10, 10)], (6, 6, 4, 4)) == [(0, 0, 10, 10)]  # turned inside out
