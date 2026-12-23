import json
import time

from peekaboo import settings as st


def test_defaults_when_missing():
    s = st.load_settings()
    assert s["paused"] is False
    assert s["hotkey"] == "Ctrl+Alt+P"
    assert s["hidden_apps"] == []


def test_round_trip_and_cleaning():
    st.save_settings({"paused": True, "hidden_apps": ["Telegram.exe", "telegram.exe", "", 5], "junk": 1})
    s = st.load_settings()
    assert s["paused"] is True
    assert s["hidden_apps"] == ["telegram.exe"]
    assert "junk" not in s


def test_broken_file_falls_back(peekaboo_home):
    (st.data_dir() / "settings.json").write_text("{not json", encoding="utf-8")
    assert st.load_settings()["hotkey"] == "Ctrl+Alt+P"


def test_heartbeat():
    assert not st.tray_is_running()
    st.write_heartbeat()
    assert st.tray_is_running()
    assert not st.tray_is_running(now=time.time() + st.HEARTBEAT_STALE_SECONDS + 1)
    st.clear_heartbeat()
    assert not st.tray_is_running()


def test_capture_record():
    assert st.last_capture_time() == 0
    st.record_capture()
    assert st.last_capture_time() > 0


def test_limits_clamped():
    st.save_settings({"max_image_side": 10, "max_total_kb": "lots"})
    s = st.load_settings()
    assert s["max_image_side"] == 400
    assert s["max_total_kb"] == 700
    raw = json.loads((st.data_dir() / "settings.json").read_text())
    assert raw["max_image_side"] == 400


def test_remote_off_by_default_and_remembered():
    s = st.load_settings()
    assert s["remote_enabled"] is False
    assert s["remote_port"] == 8765
    assert s["remote_idle_minutes"] == 10
    s["remote_enabled"] = True
    s["remote_public_url"] = " https://pc.example.ts.net/ "
    st.save_settings(s)
    s2 = st.load_settings()
    assert s2["remote_enabled"] is True
    assert s2["remote_public_url"] == "https://pc.example.ts.net"


def test_look_notifications_on_by_default_and_remembered():
    s = st.load_settings()
    assert s["remote_notify_looks"] is True
    s["remote_notify_looks"] = False
    st.save_settings(s)
    assert st.load_settings()["remote_notify_looks"] is False


def test_old_default_picture_size_is_raised(peekaboo_home):
    path = st.data_dir() / "settings.json"
    path.write_text(json.dumps({"max_image_side": 1568}), encoding="utf-8")
    assert st.load_settings()["max_image_side"] == 2576
    path.write_text(json.dumps({"max_image_side": 1200}), encoding="utf-8")
    assert st.load_settings()["max_image_side"] == 1200
    st.save_settings({**st.load_settings(), "max_image_side": 1568})  # chosen on purpose now
    assert st.load_settings()["max_image_side"] == 1568
