"""Starts the built tray app and checks it comes up (heartbeat file appears), then stops it.

Usage: python ci/smoke_tray.py path\\to\\peekaboo.exe
"""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

exe = sys.argv[1]
home = Path(tempfile.mkdtemp(prefix="peekaboo-tray-"))
proc = subprocess.Popen([exe], env=dict(os.environ, PEEKABOO_HOME=str(home)))
try:
    for _ in range(60):
        if (home / "heartbeat.json").exists():
            print("ok: tray app is running and writing its heartbeat")
            break
        if proc.poll() is not None:
            raise SystemExit(f"tray app exited early with code {proc.returncode}")
        time.sleep(0.5)
    else:
        log = home / "peekaboo.log"
        raise SystemExit("no heartbeat after 30s\n" + (log.read_text() if log.exists() else ""))
    # A second copy must notice the first and quit straight away.
    second = subprocess.run([exe], env=dict(os.environ, PEEKABOO_HOME=str(home)), timeout=30)
    print("ok: second copy exits, code", second.returncode)
finally:
    proc.kill()
    print((home / "peekaboo.log").read_text() if (home / "peekaboo.log").exists() else "(no log)")
