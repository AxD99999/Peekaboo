"""Entry point for peekaboo.exe (the tray app).

    peekaboo.exe               start the tray app (normal use)
    peekaboo.exe --register    connect peekaboo to the Claude desktop app and Claude Code
    peekaboo.exe --unregister  disconnect it again (used by the uninstaller)
"""

from __future__ import annotations

import sys

from . import __version__


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--version" in args:
        print(__version__)
        return 0
    if "--register" in args:
        from .claude_setup import register

        for note in register():
            print(note)
        return 0
    if "--unregister" in args:
        from .claude_setup import unregister

        for note in unregister():
            print(note)
        return 0
    from .tray import run_tray

    return run_tray()
