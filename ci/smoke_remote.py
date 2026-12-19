"""Starts the built tray app in its remote check mode and checks the remote web server works.

peekaboo.exe --check-remote <file> starts the remote server on a free local port (never
allowing any sign-in), checks the sign-in endpoints answer and that /mcp refuses calls
without a token, then writes "ok" or the error to <file>. The windowed exe has no console,
so the result comes back through the file.

Usage: python ci/smoke_remote.py path\\to\\peekaboo.exe
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

exe = sys.argv[1]
home = Path(tempfile.mkdtemp(prefix="peekaboo-remote-"))
out = home / "check-remote.txt"
env = dict(os.environ, PEEKABOO_HOME=str(home))
try:
    proc = subprocess.run([exe, "--check-remote", str(out)], env=env, timeout=60)
    code = proc.returncode
except subprocess.TimeoutExpired:
    code = "timeout after 60s"
text = out.read_text(encoding="utf-8") if out.exists() else "(no result file)"
print(text)
log = home / "peekaboo.log"
if log.exists():
    print("--- peekaboo.log ---")
    print(log.read_text(encoding="utf-8", errors="replace"))
if code != 0 or text.splitlines()[:1] != ["ok"]:
    raise SystemExit(f"remote check failed (exit code {code})")
print("ok: remote access server starts and asks for a sign-in")
