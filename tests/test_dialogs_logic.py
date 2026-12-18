"""The one-Tk-thread plumbing in dialogs.py, tested with a stand-in for the Tk root
(tkinter isn't usable here). Real windows aren't created: only the queue, the futures,
the single thread and the countdown are checked."""

import heapq
import itertools
import threading
import time
from concurrent.futures import Future

import pytest

from peekaboo import dialogs


class FakeRoot:
    """Just enough of tk.Tk: after() and a mainloop that runs what's due, on one thread."""

    def __init__(self):
        self._timers: list = []
        self._seq = itertools.count()
        self.thread = None
        self.quit_now = False
        self.clipboard = None

    def after(self, ms, fn):
        heapq.heappush(self._timers, (time.monotonic() + ms / 1000, next(self._seq), fn))

    def mainloop(self):
        self.thread = threading.current_thread()
        while not self.quit_now:
            now = time.monotonic()
            while self._timers and self._timers[0][0] <= now:
                _, _, fn = heapq.heappop(self._timers)
                fn()
            time.sleep(0.002)
        raise RuntimeError("Tcl went away")

    def clipboard_clear(self):
        self.clipboard = ""

    def clipboard_append(self, text):
        self.clipboard += text

    def update_idletasks(self):
        pass


@pytest.fixture
def ui():
    roots: list[FakeRoot] = []

    def make_root():
        root = FakeRoot()
        roots.append(root)
        return root

    thread = dialogs.UiThread(make_root=make_root, poll_ms=5)
    thread.roots = roots
    yield thread
    for root in roots:
        root.quit_now = True


def test_every_window_is_made_on_one_thread(ui):
    seen = []

    def build(root, finish):
        seen.append(threading.current_thread())
        finish(len(seen))

    futures = []
    callers = [threading.Thread(target=lambda: futures.append(ui.open(build))) for _ in range(8)]
    for t in callers:
        t.start()
    for t in callers:
        t.join(5)
    assert sorted(f.result(timeout=5) for f in futures) == list(range(1, 9))
    assert len(set(seen)) == 1
    assert seen[0] is ui.roots[0].thread
    assert seen[0] is not threading.current_thread()
    assert len(ui.roots) == 1  # one hidden root for all of them


def test_windows_can_be_open_together(ui):
    pairing_finish = []
    first = ui.open(lambda root, finish: pairing_finish.append(finish))  # stays open
    allow = ui.open(lambda root, finish: root.after(10, lambda: finish(True)))
    assert allow.result(timeout=5) is True  # answered while the first is still open
    assert not first.done()
    ui.call(lambda root: pairing_finish[0](None)).result(timeout=5)
    assert first.result(timeout=5) is None


def test_finish_only_counts_once(ui):
    def build(root, finish):
        finish(False)
        finish(True)

    assert ui.open(build).result(timeout=5) is False


def test_a_broken_window_reports_its_error_and_the_thread_goes_on(ui):
    def broken(root, finish):
        raise ValueError("bad layout")

    with pytest.raises(ValueError):
        ui.open(broken).result(timeout=5)
    assert ui.call(lambda root: 42).result(timeout=5) == 42
    assert len(ui.roots) == 1


def test_tk_that_cant_start_fails_the_call_and_is_tried_again():
    attempts = []

    def make_root():
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("no display")
        return FakeRoot()

    ui = dialogs.UiThread(make_root=make_root, poll_ms=5)
    with pytest.raises(RuntimeError, match="no display"):
        ui.call(lambda root: 1).result(timeout=5)
    for _ in range(200):
        if ui.thread is None:
            break
        time.sleep(0.005)
    assert ui.call(lambda root: 2).result(timeout=5) == 2
    assert len(attempts) == 2


def test_open_windows_fail_if_the_tk_thread_dies(ui):
    waiting = ui.open(lambda root, finish: None)  # never answers by itself
    ui.call(lambda root: None).result(timeout=5)
    ui.roots[0].quit_now = True
    with pytest.raises(RuntimeError, match="Tcl went away"):
        waiting.result(timeout=5)


def test_waiting_from_the_tk_thread_itself_is_refused(ui):
    def inner(root):
        with pytest.raises(RuntimeError):
            ui.call(lambda r: None)
        return "ok"

    assert ui.call(inner).result(timeout=5) == "ok"


def test_copy_text_uses_the_tk_thread(ui, monkeypatch):
    monkeypatch.setattr(dialogs, "_ui", ui)
    assert dialogs.copy_text("https://pc.example/mcp") is True
    assert ui.roots[0].clipboard == "https://pc.example/mcp"


def test_countdown_denies_when_time_runs_out(ui):
    clock = {"now": 100.0}
    shown, ended = [], []

    def build(root, finish):
        def end():
            ended.append(clock["now"])
            finish(False)

        def show(remaining):
            shown.append(remaining)
            clock["now"] += 30  # each tick moves the fake clock on by 30 s

        dialogs.start_countdown(root, 100.0 + 120, show, end, clock=lambda: clock["now"], every_ms=1)

    assert ui.open(build).result(timeout=5) is False
    assert shown == [120.0, 90.0, 60.0, 30.0]
    assert ended == [220.0]


def test_ask_allow_waits_with_a_limit(monkeypatch):
    class NeverAnswers:
        def open(self, build):
            return Future()

    monkeypatch.setattr(dialogs, "_ui", NeverAnswers())
    monkeypatch.setattr(dialogs, "ALLOW_GRACE_SECONDS", 0.05)
    started = time.monotonic()
    assert dialogs.ask_allow("Claude", timeout=0.01) is False
    assert time.monotonic() - started < 3


def test_ask_allow_is_true_only_for_true(monkeypatch):
    class Answers:
        def __init__(self, value):
            self.value = value

        def open(self, build):
            f = Future()
            f.set_result(self.value)
            return f

    for value, expected in ((True, True), (False, False), (None, False), ("yes", False)):
        monkeypatch.setattr(dialogs, "_ui", Answers(value))
        assert dialogs.ask_allow("Claude") is expected


def test_clock_text():
    assert dialogs._clock(120) == "2:00"
    assert dialogs._clock(0.2) == "0:01"
    assert dialogs._clock(-5) == "0:00"
