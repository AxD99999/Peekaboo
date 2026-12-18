import json

import pytest

from peekaboo import claude_setup


@pytest.fixture
def fake_windows(tmp_path, monkeypatch):
    appdata = tmp_path / "Roaming"
    local = tmp_path / "Local"
    home = tmp_path / "home"
    for p in (appdata, local, home):
        p.mkdir()
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(claude_setup.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(claude_setup, "find_claude_cli", lambda: None)
    monkeypatch.setattr(claude_setup, "server_command", lambda: (r"C:\peekaboo\mcp\peekaboo-mcp.exe", []))
    return appdata, local, home


def test_register_creates_desktop_config(fake_windows):
    appdata, _, _ = fake_windows
    notes = claude_setup.register()
    cfg = json.loads((appdata / "Claude" / "claude_desktop_config.json").read_text())
    assert cfg["mcpServers"]["peekaboo"]["command"].endswith("peekaboo-mcp.exe")
    assert any("Claude Code: not found" in n for n in notes)


def test_register_keeps_other_servers_and_backs_up(fake_windows):
    appdata, _, _ = fake_windows
    path = appdata / "Claude" / "claude_desktop_config.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "theme": "dark"}))
    claude_setup.register()
    cfg = json.loads(path.read_text())
    assert set(cfg["mcpServers"]) == {"other", "peekaboo"}
    assert cfg["theme"] == "dark"
    assert path.with_name(path.name + ".before-peekaboo").exists()
    claude_setup.unregister()
    cfg = json.loads(path.read_text())
    assert set(cfg["mcpServers"]) == {"other"}


def test_broken_config_left_alone(fake_windows):
    appdata, _, _ = fake_windows
    path = appdata / "Claude" / "claude_desktop_config.json"
    path.parent.mkdir()
    path.write_text("{oops")
    notes = claude_setup.register()
    assert path.read_text() == "{oops"
    assert any("isn't valid JSON" in n for n in notes)


def test_store_version_config_found(fake_windows):
    _, local, _ = fake_windows
    folder = local / "Packages" / "Claude_abc123" / "LocalCache" / "Roaming" / "Claude"
    folder.mkdir(parents=True)
    claude_setup.register()
    cfg = json.loads((folder / "claude_desktop_config.json").read_text())
    assert "peekaboo" in cfg["mcpServers"]


def test_claude_code_settings_file_used_without_cli(fake_windows):
    _, _, home = fake_windows
    (home / ".claude.json").write_text(json.dumps({"projects": {}}))
    notes = claude_setup.register()
    cfg = json.loads((home / ".claude.json").read_text())
    assert cfg["mcpServers"]["peekaboo"]["args"] == []
    assert "projects" in cfg
    assert "Claude Code: connected (settings file)." in notes
    claude_setup.unregister()
    assert "peekaboo" not in json.loads((home / ".claude.json").read_text())["mcpServers"]


def test_server_command_dev_mode():
    command, args = claude_setup.server_command()
    assert args == ["-m", "peekaboo.mcp_server"]
