"""Find a Roblox client's window and send it a tiny input (the keep-alive "nudge").

Roblox kicks a player after about 20 minutes without input, and it only counts input that
reaches the *focused* window. So a nudge briefly brings the client to the front, sends a
harmless one-pixel mouse wiggle (or a space tap), and then puts your previous window back.
This uses the standard ``SendInput`` call; it never reads or writes Roblox's memory.
"""

from __future__ import annotations

import contextlib
import ctypes
import sys
import time
from collections.abc import Collection
from typing import Protocol

from altdock.errors import UnsupportedPlatformError
from altdock.layout import Rect

ROBLOX_WINDOW_CLASS = "WINDOWSCLIENT"
BROWSER_WINDOW_CLASS = "Chrome_WidgetWin_1"  # Edge and Chrome
UI_WINDOW_TITLE = "altdock"  # must match <title> in web/index.html
UI_WINDOW_TITLES = (
    UI_WINDOW_TITLE,
    f"{UI_WINDOW_TITLE} - Microsoft Edge",
    f"{UI_WINDOW_TITLE} - Google Chrome",
)
# The keep-alive nudge taps one key in the focused Roblox window. Space (a tiny jump) is the
# default; any single letter or digit also works. Keys are sent as hardware scan codes (US-layout
# positions), exactly as pydirectinput does.
DEFAULT_KEY = "space"
KEY_SCANCODES: dict[str, int] = {
    "space": 0x39,
    **{c: 0x02 + i for i, c in enumerate("1234567890")},
    **{c: 0x10 + i for i, c in enumerate("qwertyuiop")},
    **{c: 0x1E + i for i, c in enumerate("asdfghjkl")},
    **{c: 0x2C + i for i, c in enumerate("zxcvbnm")},
}


def normalize_key(text: object) -> str:
    """``"Space"`` or a single letter/digit, lower-cased. Anything else raises ``ValueError``."""
    if isinstance(text, str):
        key = text.strip().casefold()
        if key in KEY_SCANCODES:
            return key
    raise ValueError("Use Space, or a single letter or digit (for example 1, 2, 3, 4, 5 or x).")


_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
# Keys are sent as hardware *scan codes* with no virtual-key code, exactly as pydirectinput does
# (the library the Astro Account Manager uses). Games that read the keyboard directly, as Roblox
# does, can ignore keys that arrive as virtual-key codes only.
_KEYEVENTF_SCANCODE = 0x0008
_SW_RESTORE = 9
_SW_SHOWMINNOACTIVE = 7
_SW_MINIMIZE = 6
_SW_SHOWNOACTIVATE = 4
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SPI_GETWORKAREA = 0x0030
_MONITOR_DEFAULTTONEAREST = 2


class _MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_int32),
        ("dy", ctypes.c_int32),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KeybdInput(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16),
        ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _InputUnion(ctypes.Union):
    _fields_ = [("mi", _MouseInput), ("ki", _KeybdInput)]


class _Input(ctypes.Structure):
    """The Win32 INPUT structure (40 bytes on 64-bit Windows)."""

    _fields_ = [("type", ctypes.c_uint32), ("u", _InputUnion)]


class _Rect(ctypes.Structure):
    _fields_ = [(n, ctypes.c_int32) for n in ("left", "top", "right", "bottom")]


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("rcMonitor", _Rect),
        ("rcWork", _Rect),  # the monitor minus the taskbar
        ("dwFlags", ctypes.c_uint32),
    ]


class _LastInputInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("dwTime", ctypes.c_uint32)]


def _key(scan: int, up: bool) -> _Input:
    item = _Input(type=_INPUT_KEYBOARD)
    flags = _KEYEVENTF_SCANCODE | (_KEYEVENTF_KEYUP if up else 0)
    item.u.ki = _KeybdInput(wVk=0, wScan=scan, dwFlags=flags)
    return item


def step_pause(key: str) -> float:
    """Seconds to wait after each step (the key press, then its release)."""
    return 0.05


def build_steps(key: str) -> list[list[_Input]]:
    """Press then release one key, as two steps sent a moment apart."""
    scan = KEY_SCANCODES[normalize_key(key)]
    return [[_key(scan, up=False)], [_key(scan, up=True)]]


class InputBackend(Protocol):
    """What the keep-alive needs from Windows (a protocol so tests can fake it)."""

    def find_window(self, pid: int) -> int | None: ...

    def nudge(self, hwnd: int, key: str) -> str | None:
        """Tap ``key``. Returns ``None`` on success or a short reason on failure."""
        ...

    def idle_seconds(self) -> float:
        """Seconds since the user last touched the keyboard or mouse."""
        ...


class WindowFocus(Protocol):
    def find_window_titled(self, titles: tuple[str, ...]) -> int | None: ...

    def bring_to_front(self, hwnd: int) -> bool: ...


if sys.platform == "win32":

    class WindowsInput:
        """InputBackend using user32 (EnumWindows, SetForegroundWindow, SendInput)."""

        def __init__(self) -> None:
            u = ctypes.WinDLL("user32", use_last_error=True)
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            vp, i32, u32 = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32
            self._enum_proc = ctypes.WINFUNCTYPE(i32, vp, vp)
            u.EnumWindows.argtypes = [self._enum_proc, vp]
            u.EnumWindows.restype = i32
            u.GetWindowThreadProcessId.argtypes = [vp, ctypes.POINTER(u32)]
            u.GetWindowThreadProcessId.restype = u32
            for name in ("IsWindowVisible", "IsIconic", "SetForegroundWindow", "BringWindowToTop"):
                getattr(u, name).argtypes = [vp]
                getattr(u, name).restype = i32
            u.GetClassNameW.argtypes = [vp, ctypes.c_wchar_p, i32]
            u.GetClassNameW.restype = i32
            u.GetWindowTextW.argtypes = [vp, ctypes.c_wchar_p, i32]
            u.GetWindowTextW.restype = i32
            u.GetWindowRect.argtypes = [vp, ctypes.POINTER(_Rect)]
            u.GetWindowRect.restype = i32
            u.ShowWindow.argtypes = [vp, i32]
            u.ShowWindow.restype = i32
            u.GetForegroundWindow.argtypes = []
            u.GetForegroundWindow.restype = vp
            u.AttachThreadInput.argtypes = [u32, u32, i32]
            u.AttachThreadInput.restype = i32
            u.SendInput.argtypes = [u32, ctypes.POINTER(_Input), i32]
            u.SendInput.restype = u32
            u.MonitorFromWindow.argtypes = [vp, u32]
            u.MonitorFromWindow.restype = vp
            u.MonitorFromPoint.argtypes = [_Point, u32]
            u.MonitorFromPoint.restype = vp
            u.GetMonitorInfoW.argtypes = [vp, ctypes.POINTER(_MonitorInfo)]
            u.GetMonitorInfoW.restype = i32
            u.GetCursorPos.argtypes = [ctypes.POINTER(_Point)]
            u.GetCursorPos.restype = i32
            u.IsZoomed.argtypes = [vp]
            u.IsZoomed.restype = i32
            u.ShowWindowAsync.argtypes = [vp, i32]
            u.ShowWindowAsync.restype = i32
            u.SetWindowPos.argtypes = [vp, vp, i32, i32, i32, i32, u32]
            u.SetWindowPos.restype = i32
            u.SystemParametersInfoW.argtypes = [u32, u32, vp, u32]
            u.SystemParametersInfoW.restype = i32
            with contextlib.suppress(AttributeError, OSError):
                u.SetProcessDPIAware()  # real pixels, so positions are right on scaled displays
            u.GetLastInputInfo.argtypes = [ctypes.POINTER(_LastInputInfo)]
            u.GetLastInputInfo.restype = i32
            k.GetCurrentThreadId.restype = u32
            k.GetTickCount.restype = u32
            self._u, self._k = u, k

        def windows_for_pids(self, pids: Collection[int]) -> dict[int, int]:
            """The main window of each process: the Roblox-class window, else the largest."""
            wanted = set(pids)
            found: dict[int, tuple[bool, int, int]] = {}  # pid -> (is Roblox class, area, hwnd)

            def callback(hwnd: int | None, _lparam: int | None) -> int:
                if not hwnd:
                    return 1
                owner = ctypes.c_uint32(0)
                self._u.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
                if owner.value not in wanted or not self._u.IsWindowVisible(hwnd):
                    return 1
                name = ctypes.create_unicode_buffer(256)
                self._u.GetClassNameW(hwnd, name, 256)
                rect = _Rect()
                self._u.GetWindowRect(hwnd, ctypes.byref(rect))
                area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
                candidate = (name.value == ROBLOX_WINDOW_CLASS, area, int(hwnd))
                if owner.value not in found or candidate > found[owner.value]:
                    found[owner.value] = candidate
                return 1

            if wanted:
                self._u.EnumWindows(self._enum_proc(callback), 0)
            return {pid: best[2] for pid, best in found.items()}

        def find_window(self, pid: int) -> int | None:
            return self.windows_for_pids([pid]).get(pid)

        def work_area(self) -> Rect:
            rect = _Rect()
            if not self._u.SystemParametersInfoW(_SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
                rect = _Rect(0, 0, 1920, 1040)
            return Rect(rect.left, rect.top, rect.right, rect.bottom)

        def _monitor_work_area(self, monitor: int) -> Rect:
            info = _MonitorInfo()
            info.cbSize = ctypes.sizeof(_MonitorInfo)
            if not self._u.GetMonitorInfoW(monitor, ctypes.byref(info)):
                return self.work_area()
            work = info.rcWork
            return Rect(work.left, work.top, work.right, work.bottom)

        def work_area_of(self, hwnd: int) -> Rect:
            monitor = self._u.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
            return self._monitor_work_area(monitor)

        def work_area_at_cursor(self) -> Rect:
            point = _Point()
            if not self._u.GetCursorPos(ctypes.byref(point)):
                return self.work_area()
            return self._monitor_work_area(
                self._u.MonitorFromPoint(point, _MONITOR_DEFAULTTONEAREST)
            )

        def is_minimized(self, hwnd: int) -> bool:
            return bool(self._u.IsIconic(hwnd))

        def is_maximized(self, hwnd: int) -> bool:
            return bool(self._u.IsZoomed(hwnd))

        def minimize(self, hwnd: int) -> None:
            self._u.ShowWindowAsync(hwnd, _SW_MINIMIZE)  # async: never hangs on a stuck window

        def restore(self, hwnd: int) -> None:
            minimized = self._u.IsIconic(hwnd)
            self._u.ShowWindowAsync(hwnd, _SW_SHOWNOACTIVATE if minimized else _SW_RESTORE)
            time.sleep(0.12)  # the call is asynchronous; let the window settle before moving it

        def move(self, hwnd: int, rect: Rect) -> bool:
            done = bool(
                self._u.SetWindowPos(
                    hwnd,
                    None,
                    rect.left,
                    rect.top,
                    rect.width,
                    rect.height,
                    _SWP_NOZORDER | _SWP_NOACTIVATE,
                )
            )
            time.sleep(0.05)  # let the window apply its own minimum size before it is read back
            return done

        def get_rect(self, hwnd: int) -> Rect:
            rect = _Rect()
            self._u.GetWindowRect(hwnd, ctypes.byref(rect))
            return Rect(rect.left, rect.top, rect.right, rect.bottom)

        def raise_window(self, hwnd: int) -> None:
            self._u.SetWindowPos(
                hwnd, None, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE
            )  # a NULL insert-after means HWND_TOP: above the others, without taking focus

        def find_window_titled(self, titles: tuple[str, ...]) -> int | None:
            """A visible Edge/Chrome window whose title is exactly one of ``titles``."""
            found: list[int] = []

            def callback(hwnd: int | None, _lparam: int | None) -> int:
                if not hwnd or not self._u.IsWindowVisible(hwnd):
                    return 1
                name = ctypes.create_unicode_buffer(256)
                self._u.GetClassNameW(hwnd, name, 256)
                if name.value != BROWSER_WINDOW_CLASS:
                    return 1
                title = ctypes.create_unicode_buffer(256)
                self._u.GetWindowTextW(hwnd, title, 256)
                if title.value in titles:
                    found.append(int(hwnd))
                return 1

            self._u.EnumWindows(self._enum_proc(callback), 0)
            return found[0] if found else None

        def bring_to_front(self, hwnd: int) -> bool:
            if self._u.IsIconic(hwnd):
                self._u.ShowWindow(hwnd, _SW_RESTORE)
            return self._focus(hwnd)

        def idle_seconds(self) -> float:
            info = _LastInputInfo(cbSize=ctypes.sizeof(_LastInputInfo))
            if not self._u.GetLastInputInfo(ctypes.byref(info)):
                return 1e9  # unknown: assume the user is away
            elapsed_ms = (int(self._k.GetTickCount()) - int(info.dwTime)) & 0xFFFFFFFF
            return elapsed_ms / 1000.0

        def nudge(self, hwnd: int, key: str) -> str | None:
            steps = build_steps(key)
            previous = self._u.GetForegroundWindow()
            minimized = bool(self._u.IsIconic(hwnd))
            try:
                if minimized:
                    self._u.ShowWindow(hwnd, _SW_RESTORE)
                if not self._focus(hwnd):
                    return "could not bring the Roblox window to the front"
                time.sleep(0.15)  # let the game notice it has focus
                for step in steps:
                    array = (_Input * len(step))(*step)
                    sent = self._u.SendInput(len(step), array, ctypes.sizeof(_Input))
                    if sent != len(step):
                        return f"SendInput delivered {sent} of {len(step)} events"
                    time.sleep(step_pause(key))
                return None
            finally:
                if minimized:
                    self._u.ShowWindow(hwnd, _SW_SHOWMINNOACTIVE)
                if previous and previous != hwnd:
                    self._focus(previous)

        def _focus(self, hwnd: int) -> bool:
            u = self._u
            if u.GetForegroundWindow() == hwnd:
                return True
            current = self._k.GetCurrentThreadId()
            foreground = u.GetForegroundWindow()
            threads = {u.GetWindowThreadProcessId(w, None) for w in (foreground, hwnd) if w}
            attached = [
                t for t in threads if t and t != current and u.AttachThreadInput(current, t, 1)
            ]
            try:
                u.BringWindowToTop(hwnd)
                u.SetForegroundWindow(hwnd)
            finally:
                for thread in attached:
                    u.AttachThreadInput(current, thread, 0)
            for _ in range(10):
                if u.GetForegroundWindow() == hwnd:
                    return True
                time.sleep(0.05)
            return False

else:

    class WindowsInput:
        """Placeholder so imports work off Windows; it cannot be instantiated."""

        def __init__(self) -> None:
            raise UnsupportedPlatformError("Keep-alive input needs Windows.")

        def find_window(self, pid: int) -> int | None:
            raise UnsupportedPlatformError("Keep-alive input needs Windows.")

        def nudge(self, hwnd: int, key: str) -> str | None:
            raise UnsupportedPlatformError("Keep-alive input needs Windows.")

        def idle_seconds(self) -> float:
            raise UnsupportedPlatformError("Keep-alive input needs Windows.")

        def windows_for_pids(self, pids: Collection[int]) -> dict[int, int]:
            raise UnsupportedPlatformError("Window management needs Windows.")

        def work_area(self) -> Rect:
            raise UnsupportedPlatformError("Window management needs Windows.")

        def work_area_of(self, hwnd: int) -> Rect:
            raise UnsupportedPlatformError("Window management needs Windows.")

        def work_area_at_cursor(self) -> Rect:
            raise UnsupportedPlatformError("Window management needs Windows.")

        def is_minimized(self, hwnd: int) -> bool:
            raise UnsupportedPlatformError("Window management needs Windows.")

        def is_maximized(self, hwnd: int) -> bool:
            raise UnsupportedPlatformError("Window management needs Windows.")

        def minimize(self, hwnd: int) -> None:
            raise UnsupportedPlatformError("Window management needs Windows.")

        def restore(self, hwnd: int) -> None:
            raise UnsupportedPlatformError("Window management needs Windows.")

        def move(self, hwnd: int, rect: Rect) -> bool:
            raise UnsupportedPlatformError("Window management needs Windows.")

        def get_rect(self, hwnd: int) -> Rect:
            raise UnsupportedPlatformError("Window management needs Windows.")

        def raise_window(self, hwnd: int) -> None:
            raise UnsupportedPlatformError("Window management needs Windows.")

        def find_window_titled(self, titles: tuple[str, ...]) -> int | None:
            raise UnsupportedPlatformError("Window focus needs Windows.")

        def bring_to_front(self, hwnd: int) -> bool:
            raise UnsupportedPlatformError("Window focus needs Windows.")


def focus_ui_window(backend: WindowFocus | None = None) -> bool:
    """Bring the already-open altdock window to the front. ``False`` if there isn't one."""
    try:
        focus = backend or WindowsInput()
        hwnd = focus.find_window_titled(UI_WINDOW_TITLES)
        return hwnd is not None and focus.bring_to_front(hwnd)
    except UnsupportedPlatformError:
        return False


def show_error_popup(title: str, message: str) -> None:
    """Show a message box. Used when altdock has no console (the windowed exe) to report errors."""
    if sys.platform != "win32":
        return
    ctypes.windll.user32.MessageBoxW(0, message[:1500], title, 0x10)  # MB_ICONERROR
