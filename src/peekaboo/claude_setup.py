"""Connecting peekaboo to the Claude desktop app and Claude Code (and disconnecting it)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .settings import log, write_json_atomic

SERVER_NAME = "peekaboo"
CREATE_NO_WINDOW = 0x08000000


def server_command() -> tuple[str, list[str]]:
    """How Claude should start the plug-in."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        if exe.name.lower() == "peekaboo-mcp.exe":
            return str(exe), []
        return str(exe.parent / "mcp" / "peekaboo-mcp.exe"), []
    return sys.executable, ["-m", "peekaboo.mcp_server"]


# ---------- Claude desktop app ----------

def desktop_config_paths() -> list[Path]:
    """Every place the Claude desktop app may keep its settings file.

    The normal installer uses %APPDATA%\\Claude. The Microsoft Store version keeps a
    private copy under %LOCALAPPDATA%\\Packages\\Claude_...\\LocalCache\\Roaming\\Claude.
    """
    paths: list[Path] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        paths.append(Path(appdata) / "Claude" / "claude_desktop_config.json")
    local = os.environ.get("LOCALAPPDATA")
    if local:
        packages = Path(local) / "Packages"
        if packages.is_dir():
            for pkg in sorted(packages.glob("Claude_*")):
                folder = pkg / "LocalCache" / "Roaming" / "Claude"
                if folder.is_dir():
                    paths.append(folder / "claude_desktop_config.json")
    return paths


def add_server(config: dict[str, Any], command: str, args: list[str]) -> dict[str, Any]:
    servers = config.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
    servers[SERVER_NAME] = {"command": command, "args": list(args)}
    config["mcpServers"] = servers
    return config


def remove_server(config: dict[str, Any]) -> bool:
    servers = config.get("mcpServers")
    if isinstance(servers, dict) and SERVER_NAME in servers:
        del servers[SERVER_NAME]
        return True
    return False


def _load_config(path: Path) -> dict[str, Any] | None:
    """The file's settings, {} if there is no file, or None if it can't be read safely."""
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8-sig")
        data = json.loads(text) if text.strip() else {}
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _backup(path: Path) -> None:
    backup = path.with_name(path.name + ".before-peekaboo")
    if path.exists() and not backup.exists():
        try:
            shutil.copy2(path, backup)
        except OSError:
            pass


def register_desktop(command: str, args: list[str]) -> list[str]:
    notes = []
    for path in desktop_config_paths():
        config = _load_config(path)
        if config is None:
            notes.append(f"Skipped {path}: the file isn't valid JSON, so peekaboo left it alone.")
            continue
        _backup(path)
        write_json_atomic(path, add_server(config, command, args))
        notes.append(f"Claude desktop app: connected ({path}).")
    if not notes:
        notes.append("Claude desktop app: couldn't find where its settings go (APPDATA is not set).")
    return notes


def unregister_desktop() -> list[str]:
    notes = []
    for path in desktop_config_paths():
        config = _load_config(path)
        if config and remove_server(config):
            write_json_atomic(path, config)
            notes.append(f"Claude desktop app: disconnected ({path}).")
    return notes


# ---------- Claude Code ----------

def find_claude_cli() -> str | None:
    found = shutil.which("claude")
    if found:
        return found
    home = Path.home()
    candidates = [home / ".local" / "bin" / "claude.exe"]
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(Path(appdata) / "npm" / "claude.cmd")
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return None


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    kwargs: dict[str, Any] = {"capture_output": True, "text": True, "timeout": 90}
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    return subprocess.run(cmd, **kwargs)


def claude_code_config_path() -> Path:
    return Path.home() / ".claude.json"


def register_claude_code(command: str, args: list[str]) -> list[str]:
    cli = find_claude_cli()
    if cli:
        try:
            _run([cli, "mcp", "remove", "--scope", "user", SERVER_NAME])
            done = _run([cli, "mcp", "add", "--scope", "user", SERVER_NAME, "--", command, *args])
            if done.returncode == 0:
                return ["Claude Code: connected."]
            log(f"claude mcp add failed: {done.stdout} {done.stderr}")
        except (OSError, subprocess.SubprocessError) as exc:
            log(f"claude mcp add failed: {exc!r}")
    # No command-line tool (or it failed): edit Claude Code's settings file if it exists.
    path = claude_code_config_path()
    if path.exists():
        config = _load_config(path)
        if config is None:
            return ["Claude Code: its settings file couldn't be read, so peekaboo left it alone."]
        _backup(path)
        write_json_atomic(path, add_server(config, command, args))
        return ["Claude Code: connected (settings file)."]
    return ["Claude Code: not found on this PC, so it was skipped."]


def unregister_claude_code() -> list[str]:
    cli = find_claude_cli()
    if cli:
        try:
            done = _run([cli, "mcp", "remove", "--scope", "user", SERVER_NAME])
            if done.returncode == 0:
                return ["Claude Code: disconnected."]
        except (OSError, subprocess.SubprocessError):
            pass
    path = claude_code_config_path()
    config = _load_config(path) if path.exists() else None
    if config and remove_server(config):
        write_json_atomic(path, config)
        return ["Claude Code: disconnected (settings file)."]
    return []


# ---------- both ----------

def register() -> list[str]:
    command, args = server_command()
    notes = register_desktop(command, args) + register_claude_code(command, args)
    for note in notes:
        log(note)
    return notes


def unregister() -> list[str]:
    notes = unregister_desktop() + unregister_claude_code()
    for note in notes:
        log(note)
    return notes
