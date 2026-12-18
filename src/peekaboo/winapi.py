"""Small bits of the Windows API, through ctypes. Everything is a harmless no-op elsewhere."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        _dwmapi = ctypes.WinDLL("dwmapi")
    except OSError:  # pragma: no cover
        _dwmapi = None

    _EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.EnumWindows.argtypes = [_EnumWindowsProc, wintypes.LPARAM]
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = ctypes.c_short
    _user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
    _user32.MessageBoxW.restype = ctypes.c_int
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    ]
    _kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    _kernel32.CreateMutexW.restype = wintypes.HANDLE

    class _LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    _user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
    _user32.GetLastInputInfo.restype = wintypes.BOOL
    _kernel32.GetTickCount.argtypes = []
    _kernel32.GetTickCount.restype = wintypes.DWORD
    _user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _user32.OpenInputDesktop.restype = wintypes.HANDLE
    _user32.GetUserObjectInformationW.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
    ]
    _user32.GetUserObjectInformationW.restype = wintypes.BOOL
    _user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    _user32.CloseDesktop.restype = wintypes.BOOL

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14
_ERROR_ALREADY_EXISTS = 183
_DESKTOP_SWITCHDESKTOP = 0x0100
_UOI_NAME = 2

_mutex_handle = None  # kept alive for the life of the process


@dataclass
class Window:
    hwnd: int
    exe: str  # lower-case file name, e.g. "telegram.exe"
    title: str
    rect: tuple[int, int, int, int]  # left, top, right, bottom in physical pixels


def set_dpi_aware() -> None:
    """Use real pixels everywhere, so window positions line up with screenshots."""
    if not IS_WINDOWS:
        return
    try:
        if _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # per-monitor v2
            return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
        return
    except (AttributeError, OSError):
        pass
    try:
        _user32.SetProcessDPIAware()
    except (AttributeError, OSError):
        pass


def claim_single_instance(name: str) -> bool:
    """True if this is the only process holding the named mutex."""
    global _mutex_handle
    if not IS_WINDOWS:
        return True
    handle = _kernel32.CreateMutexW(None, False, name)
    if not handle:
        return True
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        _kernel32.CloseHandle(handle)
        return False
    _mutex_handle = handle
    return True


MB_YESNO = 0x4
MB_ICONQUESTION = 0x20
MB_ICONINFORMATION = 0x40
MB_SETFOREGROUND = 0x10000
MB_TOPMOST = 0x40000
_MB_IN_FRONT = MB_TOPMOST | MB_SETFOREGROUND  # a tray app has no window: don't open behind others
IDYES = 6


def message_box(text: str, title: str = "peekaboo") -> None:
    """Show a message in a small window (blocks until it's closed). Ctrl+C copies its text."""
    if IS_WINDOWS:
        _user32.MessageBoxW(None, text, title, MB_ICONINFORMATION | _MB_IN_FRONT)
    else:
        print(f"{title}: {text}", file=sys.stderr)


def ask_yes_no(text: str, title: str = "peekaboo") -> bool:
    """Ask a yes/no question in a small window (blocks). True only for Yes; False off Windows."""
    if not IS_WINDOWS:
        print(f"{title}: {text}", file=sys.stderr)
        return False
    return _user32.MessageBoxW(None, text, title, MB_YESNO | MB_ICONQUESTION | _MB_IN_FRONT) == IDYES


def pressed_modifiers() -> list[str]:
    if not IS_WINDOWS:
        return []
    def down(vk: int) -> bool:
        return bool(_user32.GetAsyncKeyState(vk) & 0x8000)
    mods = []
    if down(0x11):
        mods.append("Ctrl")
    if down(0x12):
        mods.append("Alt")
    if down(0x10):
        mods.append("Shift")
    if down(0x5B) or down(0x5C):
        mods.append("Win")
    return mods


def _process_exe(pid: int, cache: dict[int, str]) -> str:
    if pid in cache:
        return cache[pid]
    name = ""
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if handle:
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                name = os.path.basename(buf.value).lower()
        finally:
            _kernel32.CloseHandle(handle)
    cache[pid] = name
    return name


def _is_cloaked(hwnd: int) -> bool:
    if _dwmapi is None:
        return False
    value = wintypes.DWORD(0)
    res = _dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(hwnd), wintypes.DWORD(_DWMWA_CLOAKED), ctypes.byref(value), ctypes.sizeof(value)
    )
    return res == 0 and value.value != 0


def _frame_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    if _dwmapi is not None:
        res = _dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd), wintypes.DWORD(_DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(rect), ctypes.sizeof(rect),
        )
        if res == 0:
            return rect.left, rect.top, rect.right, rect.bottom
    if _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return rect.left, rect.top, rect.right, rect.bottom
    return 0, 0, 0, 0


def _title(hwnd: int) -> str:
    length = _user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def list_windows() -> list[Window]:
    """Every visible, on-screen top-level window (including untitled pop-ups and menus)."""
    if not IS_WINDOWS:
        return []
    windows: list[Window] = []
    cache: dict[int, str] = {}

    def callback(hwnd, _lparam):
        try:
            if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd) or _is_cloaked(hwnd):
                return True
            rect = _frame_rect(hwnd)
            if rect[2] <= rect[0] or rect[3] <= rect[1]:
                return True
            pid = wintypes.DWORD(0)
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            windows.append(Window(int(hwnd), _process_exe(pid.value, cache), _title(hwnd), rect))
        except Exception:  # never let one odd window break the screenshot
            pass
        return True

    proc = _EnumWindowsProc(callback)
    _user32.EnumWindows(proc, 0)
    return windows


def window_rects_for_apps(apps: list[str]) -> list[tuple[int, int, int, int]]:
    wanted = {a.lower() for a in apps}
    if not wanted:
        return []
    return [w.rect for w in list_windows() if w.exe in wanted]


OWN_EXES = {"peekaboo.exe", "peekaboo-mcp.exe"}


def list_open_apps() -> list[tuple[str, str]]:
    """(exe name, an example window title) for each app with a titled window open, A to Z."""
    found: dict[str, str] = {}
    for w in list_windows():
        if w.title and w.exe and w.exe not in OWN_EXES and w.exe not in found:
            found[w.exe] = w.title
    return sorted(found.items())


def seconds_since_last_input() -> float | None:
    """Seconds since the last keyboard or mouse input in this session. None if unknown."""
    if not IS_WINDOWS:
        return None
    try:
        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not _user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        # Both are 32-bit millisecond tick counts, so subtract modulo 2**32 to survive the
        # wraparound every 49.7 days.
        elapsed_ms = (int(_kernel32.GetTickCount()) - int(info.dwTime)) & 0xFFFFFFFF
        return elapsed_ms / 1000.0
    except Exception:
        return None


def is_workstation_locked() -> bool | None:
    """True if the PC is locked (or another secure desktop is up). None if it can't tell."""
    if not IS_WINDOWS:
        return None
    try:
        desk = _user32.OpenInputDesktop(0, False, _DESKTOP_SWITCHDESKTOP)
        if not desk:
            # The input desktop is the secure (Winlogon) desktop, which we may not open.
            return True
        try:
            needed = wintypes.DWORD(0)
            buf = ctypes.create_unicode_buffer(256)
            if not _user32.GetUserObjectInformationW(
                desk, _UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)
            ):
                return None
            return buf.value.lower() != "default"
        finally:
            _user32.CloseDesktop(desk)
    except Exception:
        return None
