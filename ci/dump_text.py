"""When the text check fails: list what UI Automation offers in a window.

Usage: python ci/dump_text.py "part of the title"
"""

import sys

from peekaboo import screen_text, winapi

window = next(w for w in winapi.list_windows() if sys.argv[1] in w.title)
uia, auto = screen_text._automation()
found = auto.ElementFromHandle(window.hwnd).FindAll(7, auto.CreateTrueCondition())
for i in range(min(found.Length, 60)):
    e = found.GetElement(i)
    print(e.CurrentControlType, e.CurrentClassName, "offscreen", e.CurrentIsOffscreen,
          "focus", e.CurrentHasKeyboardFocus, "text", e.GetCurrentPropertyValue(30040),
          "password", e.GetCurrentPropertyValue(30019))
print("read:", screen_text._read(window.hwnd))
