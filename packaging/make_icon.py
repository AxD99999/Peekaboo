"""Writes packaging/peekaboo.ico for the .exe files and the installer."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from peekaboo.icons import save_ico  # noqa: E402

save_ico(str(Path(__file__).with_name("peekaboo.ico")))
