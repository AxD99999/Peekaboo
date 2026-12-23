import json
import sys

import pytest

from peekaboo import remote_guard as rg
from peekaboo import settings as st
from peekaboo import winapi

ANTHROPIC_IP = "160.79.104.10"


@pytest.fixture(autouse=True)
def no_reservations(monkeypatch):
    """Rate-limit reservations are kept in memory; start each test with none."""
    monkeypatch.setattr(rg, "_reservations", [])


@pytest.fixture
def ready(monkeypatch):
    """Everything allowed: remote on, tray running, PC unlocked and in use."""
    st.save_settings({"remote_enabled": True})
    st.write_heartbeat()
    monkeypatch.setattr(winapi, "is_workstation_locked", lambda: False)
    monkeypatch.setattr(winapi, "seconds_since_last_input", lambda: 5.0)
    monkeypatch.setattr(rg, "_last_unknown_log", 0.0)


def write_looks(data):
    (st.data_dir() / rg.LOOKS_FILE).write_text(
        data if isinstance(data, str) else json.dumps(data), encoding="utf-8"
    )


# --- winapi off Windows ---------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="checks the non-Windows fallback")
def test_winapi_returns_none_off_windows():
    assert winapi.seconds_since_last_input() is None
    assert winapi.is_workstation_locked() is None


# --- each refusal ---------------------------------------------------------------------


def test_allowed(ready):
    assert rg.check_remote_look(ANTHROPIC_IP) is None


def test_remote_off(ready):
    st.save_settings({"remote_enabled": False})
    assert rg.check_remote_look(ANTHROPIC_IP) == rg.REMOTE_OFF_MESSAGE


def test_remote_off_by_default():
    assert rg.check_remote_look(ANTHROPIC_IP) == rg.REMOTE_OFF_MESSAGE


def test_paused(ready):
    st.save_settings({"remote_enabled": True, "paused": True})
    assert rg.check_remote_look(ANTHROPIC_IP) == rg.PAUSED_MESSAGE


def test_tray_not_running(ready):
    st.clear_heartbeat()
    assert rg.check_remote_look(ANTHROPIC_IP) == rg.NOT_RUNNING_MESSAGE


def test_locked(ready, monkeypatch):
    monkeypatch.setattr(winapi, "is_workstation_locked", lambda: True)
    assert rg.check_remote_look(ANTHROPIC_IP) == rg.LOCKED_MESSAGE


def test_lock_unknown_does_not_block(ready, monkeypatch):
    monkeypatch.setattr(winapi, "is_workstation_locked", lambda: None)
    assert rg.check_remote_look(ANTHROPIC_IP) is None


def test_idle(ready, monkeypatch):
    monkeypatch.setattr(winapi, "seconds_since_last_input", lambda: 10 * 60 + 1)
    msg = rg.check_remote_look(ANTHROPIC_IP)
    assert msg == rg.IDLE_MESSAGE.format(minutes="10 minutes")
    assert "last 10 minutes" in msg


def test_idle_uses_setting(ready, monkeypatch):
    st.save_settings({"remote_enabled": True, "remote_idle_minutes": 1})
    monkeypatch.setattr(winapi, "seconds_since_last_input", lambda: 61.0)
    assert "in the last minute," in rg.check_remote_look(ANTHROPIC_IP)
    monkeypatch.setattr(winapi, "seconds_since_last_input", lambda: 59.0)
    assert rg.check_remote_look(ANTHROPIC_IP) is None


def test_idle_unknown_does_not_block(ready, monkeypatch):
    monkeypatch.setattr(winapi, "seconds_since_last_input", lambda: None)
    assert rg.check_remote_look(ANTHROPIC_IP) is None


def test_not_anthropic(ready):
    assert rg.check_remote_look("8.8.8.8") == rg.NOT_ANTHROPIC_MESSAGE
    assert rg.check_remote_look("not an ip") == rg.NOT_ANTHROPIC_MESSAGE


def test_unknown_address_refused_and_logged(ready):
    assert rg.check_remote_look(None) == rg.NOT_ANTHROPIC_MESSAGE
    assert rg.check_remote_look(None) == rg.NOT_ANTHROPIC_MESSAGE
    log = (st.data_dir() / "peekaboo.log").read_text(encoding="utf-8")
    assert log.count("client address unknown") == 1  # once a minute at most


def test_rate_limit(ready):
    st.save_settings({"remote_enabled": True, "remote_max_looks_per_minute": 3})
    for _ in range(2):
        rg.record_remote_look(1)
    assert rg.check_remote_look(ANTHROPIC_IP) is None
    rg.record_remote_look(1)
    assert rg.check_remote_look(ANTHROPIC_IP) == rg.RATE_LIMIT_MESSAGE
    assert len(rg.recent_remote_looks()) == 3  # the reservation was filled in, not doubled


def test_rate_limit_slot_is_claimed_at_check_time(ready):
    """Two looks checked before either is recorded can't both slip under the limit."""
    st.save_settings({"remote_enabled": True, "remote_max_looks_per_minute": 2})
    rg.record_remote_look(1)
    assert rg.check_remote_look(ANTHROPIC_IP) is None
    assert rg.check_remote_look(ANTHROPIC_IP) == rg.RATE_LIMIT_MESSAGE
    rg.record_remote_look(1)  # fills in the reservation
    assert rg.check_remote_look(ANTHROPIC_IP) == rg.RATE_LIMIT_MESSAGE
    data = json.loads((st.data_dir() / rg.LOOKS_FILE).read_text(encoding="utf-8"))
    assert len(data) == 2


def test_rate_limit_reservation_expires(ready):
    """A look that passed the check but was never recorded holds its slot for 60 s only."""
    st.save_settings({"remote_enabled": True, "remote_max_looks_per_minute": 1})
    assert rg.check_remote_look(ANTHROPIC_IP) is None
    assert rg.check_remote_look(ANTHROPIC_IP) == rg.RATE_LIMIT_MESSAGE
    rg._reservations[:] = [t - 61 for t in rg._reservations]  # a minute passes
    assert rg.check_remote_look(ANTHROPIC_IP) is None


def test_rate_limit_concurrent_checks(ready):
    import threading

    st.save_settings({"remote_enabled": True, "remote_max_looks_per_minute": 3})
    results = []
    barrier = threading.Barrier(8)

    def ask():
        barrier.wait()
        results.append(rg.check_remote_look(ANTHROPIC_IP))

    threads = [threading.Thread(target=ask) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(None) == 3


def test_rate_limit_only_counts_last_minute(ready):
    st.save_settings({"remote_enabled": True, "remote_max_looks_per_minute": 2})
    now = 1_000_000.0
    write_looks([{"time": now - 120, "monitors": 1, "client": "Claude"}] * 5
                + [{"time": now - 30, "monitors": 1, "client": "Claude"}])
    assert rg.check_remote_look(ANTHROPIC_IP, now=now) is None
    write_looks([{"time": now - 30, "monitors": 1}, {"time": now - 1, "monitors": 1}])
    assert rg.check_remote_look(ANTHROPIC_IP, now=now) == rg.RATE_LIMIT_MESSAGE
    assert rg.check_remote_look(ANTHROPIC_IP, now=now + 61) is None


# --- order of checks ------------------------------------------------------------------


def test_order_of_checks(monkeypatch):
    """Make every check fail, then fix them one by one; each fix reveals the next message."""
    monkeypatch.setattr(rg, "_last_unknown_log", 0.0)
    state = {"locked": True, "idle": 3600.0}
    monkeypatch.setattr(winapi, "is_workstation_locked", lambda: state["locked"])
    monkeypatch.setattr(winapi, "seconds_since_last_input", lambda: state["idle"])
    st.save_settings({"remote_enabled": False, "paused": True, "remote_max_looks_per_minute": 1})
    rg.record_remote_look(1)
    ip = "8.8.8.8"

    assert rg.check_remote_look(ip) == rg.REMOTE_OFF_MESSAGE
    st.save_settings({"remote_enabled": True, "paused": True, "remote_max_looks_per_minute": 1})
    assert rg.check_remote_look(ip) == rg.PAUSED_MESSAGE
    st.save_settings({"remote_enabled": True, "remote_max_looks_per_minute": 1})
    assert rg.check_remote_look(ip) == rg.NOT_RUNNING_MESSAGE
    st.write_heartbeat()
    assert rg.check_remote_look(ip) == rg.LOCKED_MESSAGE
    state["locked"] = False
    assert rg.check_remote_look(ip).startswith("Nobody has used")
    state["idle"] = 1.0
    assert rg.check_remote_look(ip) == rg.NOT_ANTHROPIC_MESSAGE
    ip = ANTHROPIC_IP
    assert rg.check_remote_look(ip) == rg.RATE_LIMIT_MESSAGE
    st.save_settings({"remote_enabled": True, "remote_max_looks_per_minute": 2})
    assert rg.check_remote_look(ip) is None


# --- addresses ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers, expected",
    [
        ({"X-Forwarded-For": "160.79.104.5"}, "160.79.104.5"),
        ({"x-forwarded-for": " 160.79.104.5 "}, "160.79.104.5"),
        ({"X-FORWARDED-FOR": "160.79.104.5, 10.0.0.1, 1.2.3.4"}, "1.2.3.4"),  # last one counts
        ({"X-Forwarded-For": "1.2.3.4, 160.79.104.5"}, "160.79.104.5"),  # appended by a proxy
        ({"X-Forwarded-For": "::ffff:160.79.104.5"}, "160.79.104.5"),
        ({"X-Forwarded-For": "2001:db8::1"}, "2001:db8::1"),
        ({"X-Forwarded-For": "[2001:db8::1]:443"}, "2001:db8::1"),
        ({"X-Forwarded-For": "160.79.104.5:5555"}, "160.79.104.5"),
        ({"X-Forwarded-For": "garbage"}, None),
        ({"X-Forwarded-For": ""}, None),
        ({"X-Forwarded-For": "160.79.104.5, "}, None),
        ({"Host": "example.com"}, None),
        ({}, None),
    ],
)
def test_client_ip_from_headers(headers, expected):
    assert rg.client_ip_from_headers(headers) == expected


def test_client_ip_from_starlette_headers():
    starlette = pytest.importorskip("starlette.datastructures")
    headers = starlette.Headers(raw=[(b"x-forwarded-for", b"160.79.104.7, 9.9.9.9")])
    assert rg.client_ip_from_headers(headers) == "9.9.9.9"


def test_is_funnel_request():
    assert rg.is_funnel_request({"Tailscale-Funnel-Request": "?1"})
    assert not rg.is_funnel_request({})


@pytest.mark.parametrize(
    "ip, allowed",
    [
        ("160.79.104.0", True),
        ("160.79.111.255", True),
        ("160.79.112.0", False),
        ("160.79.103.255", False),
        ("::ffff:160.79.104.1", True),
        ("::ffff:8.8.8.8", False),
        ("2001:db8::1", False),
        ("127.0.0.1", False),
        ("nonsense", False),
        ("", False),
        (None, False),  # address unknown: refused
    ],
)
def test_ip_allowed(ip, allowed, monkeypatch):
    monkeypatch.setattr(rg, "_last_unknown_log", 0.0)
    assert rg.ip_allowed(ip) is allowed


# --- look log -------------------------------------------------------------------------


def test_no_looks():
    assert rg.recent_remote_looks() == []
    assert rg.last_remote_look_time() == 0.0


def test_record_and_read_looks():
    rg.record_remote_look(2)
    rg.record_remote_look(1, client="Claude web")
    looks = rg.recent_remote_looks()
    assert [look["monitors"] for look in looks] == [1, 2]  # newest first
    assert looks[0]["client"] == "Claude web"
    assert looks[1]["client"] == "Claude"
    assert rg.last_remote_look_time() == looks[0]["time"] > 0
    log = (st.data_dir() / "peekaboo.log").read_text(encoding="utf-8")
    assert "remote look: 2 picture(s)" in log


def test_look_log_trimmed():
    write_looks([{"time": float(i), "monitors": 1, "client": "Claude"} for i in range(60)])
    rg.record_remote_look(3)
    data = json.loads((st.data_dir() / rg.LOOKS_FILE).read_text(encoding="utf-8"))
    assert len(data) == rg.LOOKS_KEPT == 50
    assert data[-1]["monitors"] == 3
    assert data[0]["time"] == 11.0
    assert len(rg.recent_remote_looks(limit=5)) == 5


@pytest.mark.parametrize("content", ["{not json", '{"a": 1}', "42", '[1, "x", {"time": "bad"}]'])
def test_bad_look_file_never_crashes(content, ready):
    write_looks(content)
    assert rg.recent_remote_looks() == []
    assert rg.last_remote_look_time() == 0.0
    assert rg.check_remote_look(ANTHROPIC_IP) is None
    rg.record_remote_look(1)
    assert len(rg.recent_remote_looks()) == 1


def test_away_setting_skips_idle_but_never_the_lock(monkeypatch):
    st.write_heartbeat()
    st.save_settings({"remote_enabled": True, "remote_when_away": True})
    monkeypatch.setattr(winapi, "seconds_since_last_input", lambda: 99999.0)
    monkeypatch.setattr(winapi, "is_workstation_locked", lambda: False)
    assert rg.check_remote_look(ANTHROPIC_IP) is None
    for locked in (True, None):
        monkeypatch.setattr(winapi, "is_workstation_locked", lambda locked=locked: locked)
        assert rg.check_remote_look(ANTHROPIC_IP) == rg.LOCKED_MESSAGE
