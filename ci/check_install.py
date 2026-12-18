"""After a silent install: check files and the Claude desktop connection. After uninstall: check it's gone.

Usage: python ci/check_install.py installed C:\\pbtest
       python ci/check_install.py removed  C:\\pbtest
"""

import json
import os
import sys
from pathlib import Path

mode, folder = sys.argv[1], Path(sys.argv[2])
config_path = Path(os.environ["APPDATA"]) / "Claude" / "claude_desktop_config.json"
config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
servers = config.get("mcpServers", {})

if mode == "installed":
    assert (folder / "peekaboo.exe").exists(), "tray exe missing"
    mcp_exe = folder / "mcp" / "peekaboo-mcp.exe"
    assert mcp_exe.exists(), "plug-in exe missing"
    entry = servers.get("peekaboo")
    assert entry, f"not connected to Claude desktop: {config}"
    assert Path(entry["command"]).resolve() == mcp_exe.resolve(), entry
    print("ok: installed and connected to the Claude desktop app:", entry)
else:
    assert "peekaboo" not in servers, f"still connected after uninstall: {config}"
    assert not (folder / "peekaboo.exe").exists(), "files left after uninstall"
    print("ok: uninstalled and disconnected")
