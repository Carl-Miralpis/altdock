"""Global hotkeys (work from any window) using the standard Windows ``RegisterHotKey`` call.

A hotkey belongs to the thread that registered it and arrives as a message on that thread, so one
dedicated thread registers them all and runs a message loop. Changing the bindings wakes that
thread; it never polls. The Windows calls sit behind :class:`HotkeyApi` so the logic is tested
with a fake.
"""

from __future__ import annotations

import contextlib
import ctypes
import re
import sys
import threading
from collections.abc import Callable, Mapping
from typing import Protocol

from altdock.errors import UnsupportedPlatformError, ValidationError

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
_MODIFIERS = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
}
_KEY_RE = re.compile(r"[a-z0-9]|f([1-9]|1[0-2])")

ACTION_TILE = "tile"
ACTION_MINIMIZE = "minimize"
ACTION_CASCADE = "cascade"
ACTION_GATHER = "gather"
ACTION_RESTORE = "restore"
ACTION_NEXT = "next"
ACTIONS = (ACTION_TILE, ACTION_CASCADE, ACTION_MINIMIZE, ACTION_RESTORE, ACTION_NEXT, ACTION_GATHER)
DEFAULT_BINDINGS = {
    ACTION_TILE: "Ctrl+Alt+T",
    ACTION_MINIMIZE: "Ctrl+Alt+M",
    ACTION_RESTORE: "Ctrl+Alt+R",
    ACTION_NEXT: "Ctrl+Alt+N",
    ACTION_CASCADE: "Ctrl+Alt+C",
    ACTION_GATHER: "Ctrl+Alt+G",  # move every window to the monitor the mouse is on
}


def parse_hotkey(text: str) -> tuple[int, int]:
    """``"Ctrl+Alt+T"`` -> (modifier flags, virtual-key code). At least one modifier is required."""
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("A hotkey cannot be empty. Example: Ctrl+Alt+T")
    parts = [p.strip().casefold() for p in text.split("+")]
    key = parts[-1]
    mods = 0
    for name in parts[:-1]:
        flag = _MODIFIERS.get(name)
        if flag is None or mods & flag:
            raise ValidationError(f"{text!r}: unknown or repeated modifier {name!r}.")
        mods |= flag
    if not mods:
        raise ValidationError(f"{text!r}: use at least one of Ctrl, Alt, Shift or Win.")
    if not _KEY_RE.fullmatch(key):
        raise ValidationError(f"{text!r}: the last part must be a letter, a digit or F1-F12.")
    if key.startswith("f") and len(key) > 1:
        return mods, 0x70 + int(key[1:]) - 1
    return mods, ord(key.upper())


def normalize_hotkey(text: str) -> str:
    """The canonical spelling, e.g. ``"alt+ctrl+t"`` -> ``"Ctrl+Alt+T"``."""
    mods, vk = parse_hotkey(text)
    order = (("Ctrl", MOD_CONTROL), ("Alt", MOD_ALT), ("Shift", MOD_SHIFT), ("Win", MOD_WIN))
    names = [name for name, flag in order if mods & flag]
    key = f"F{vk - 0x70 + 1}" if 0x70 <= vk <= 0x7B else chr(vk)
    return "+".join([*names, key])


class HotkeyApi(Protocol):
    def prepare(self) -> None:
        """Called on the hotkey thread before anything else (creates its message queue)."""
        ...

    def register(self, hotkey_id: int, modifiers: int, vk: int) -> bool: ...

    def unregister(self, hotkey_id: int) -> None: ...

    def wait(self) -> int | None:
        """Block for the next event: a hotkey id (> 0), ``0`` for a wake-up, ``None`` to quit."""
        ...

    def wake(self) -> None: ...

    def quit(self) -> None: ...


if sys.platform == "win32":

    class _Msg(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p),
            ("message", ctypes.c_uint32),
            ("wParam", ctypes.c_size_t),
            ("lParam", ctypes.c_ssize_t),
            ("time", ctypes.c_uint32),
            ("x", ctypes.c_int32),
            ("y", ctypes.c_int32),
        ]

    class Win32HotkeyApi:
        _WM_HOTKEY, _WM_APP, _WM_QUIT, _WM_USER, _PM_NOREMOVE = 0x0312, 0x8000, 0x0012, 0x0400, 0

        def __init__(self) -> None:
            u = ctypes.WinDLL("user32", use_last_error=True)
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            vp, i32, u32 = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32
            u.RegisterHotKey.argtypes = [vp, i32, u32, u32]
            u.RegisterHotKey.restype = i32
            u.UnregisterHotKey.argtypes = [vp, i32]
            u.UnregisterHotKey.restype = i32
            u.GetMessageW.argtypes = [ctypes.POINTER(_Msg), vp, u32, u32]
            u.GetMessageW.restype = i32
            u.PeekMessageW.argtypes = [ctypes.POINTER(_Msg), vp, u32, u32, u32]
            u.PeekMessageW.restype = i32
            u.PostThreadMessageW.argtypes = [u32, u32, ctypes.c_size_t, ctypes.c_ssize_t]
            u.PostThreadMessageW.restype = i32
            k.GetCurrentThreadId.restype = u32
            self._u, self._k = u, k
            self._thread_id = 0

        def prepare(self) -> None:
            self._thread_id = int(self._k.GetCurrentThreadId())
            message = _Msg()  # touching the queue creates it, so PostThreadMessage can reach us
            self._u.PeekMessageW(
                ctypes.byref(message), None, self._WM_USER, self._WM_USER, self._PM_NOREMOVE
            )

        def register(self, hotkey_id: int, modifiers: int, vk: int) -> bool:
            return bool(self._u.RegisterHotKey(None, hotkey_id, modifiers | MOD_NOREPEAT, vk))

        def unregister(self, hotkey_id: int) -> None:
            self._u.UnregisterHotKey(None, hotkey_id)

        def wait(self) -> int | None:
            message = _Msg()
            if self._u.GetMessageW(ctypes.byref(message), None, 0, 0) in (0, -1):
                return None
            return int(message.wParam) if message.message == self._WM_HOTKEY else 0

        def wake(self) -> None:
            self._u.PostThreadMessageW(self._thread_id, self._WM_APP, 0, 0)

        def quit(self) -> None:
            self._u.PostThreadMessageW(self._thread_id, self._WM_QUIT, 0, 0)

else:

    class Win32HotkeyApi:
        """Placeholder so imports work off Windows; it cannot be instantiated."""

        def __init__(self) -> None:
            raise UnsupportedPlatformError("Global hotkeys need Windows.")

        def prepare(self) -> None:
            raise UnsupportedPlatformError("Global hotkeys need Windows.")

        def register(self, hotkey_id: int, modifiers: int, vk: int) -> bool:
            raise UnsupportedPlatformError("Global hotkeys need Windows.")

        def unregister(self, hotkey_id: int) -> None:
            raise UnsupportedPlatformError("Global hotkeys need Windows.")

        def wait(self) -> int | None:
            raise UnsupportedPlatformError("Global hotkeys need Windows.")

        def wake(self) -> None:
            raise UnsupportedPlatformError("Global hotkeys need Windows.")

        def quit(self) -> None:
            raise UnsupportedPlatformError("Global hotkeys need Windows.")


class HotkeyManager:
    """Registers hotkeys on one thread and calls ``on_action(name)`` when one is pressed."""

    def __init__(self, api: HotkeyApi, on_action: Callable[[str], None]) -> None:
        self._api = api
        self._on_action = on_action
        self._lock = threading.Lock()
        self._desired: dict[str, str] = {}
        self._results: dict[str, str | None] = {}
        self._by_id: dict[int, str] = {}
        self._dirty = threading.Event()
        self._applied = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._prepare_error: str | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="altdock-hotkeys", daemon=True)
        self._thread.start()
        self._ready.wait(5.0)
        if self._prepare_error:
            raise UnsupportedPlatformError(self._prepare_error)

    def apply(self, bindings: Mapping[str, str], timeout: float = 3.0) -> dict[str, str | None]:
        """Use exactly these bindings. Returns, per action, ``None`` or why it couldn't be set."""
        with self._lock:
            self._desired = dict(bindings)
        self._applied.clear()
        self._dirty.set()
        self._api.wake()
        self._applied.wait(timeout)
        with self._lock:
            return dict(self._results)

    def stop(self) -> None:
        thread = self._thread
        if thread is None:
            return
        self._api.quit()
        thread.join(3.0)
        self._thread = None

    # -- hotkey thread -------------------------------------------------------

    def _run(self) -> None:
        try:
            self._api.prepare()
        except Exception as exc:  # noqa: BLE001 - reported to start(), which raises
            self._prepare_error = str(exc) or exc.__class__.__name__
            self._ready.set()
            return
        self._ready.set()
        try:
            while True:
                if self._dirty.is_set():
                    self._dirty.clear()
                    self._register_all()
                    self._applied.set()
                event = self._api.wait()
                if event is None:
                    break
                action = self._by_id.get(event) if event > 0 else None
                if action is not None:
                    with contextlib.suppress(Exception):  # one bad action must not kill the hotkeys
                        self._on_action(action)
        finally:
            for hotkey_id in list(self._by_id):
                self._api.unregister(hotkey_id)
            self._by_id.clear()

    def _register_all(self) -> None:
        for hotkey_id in list(self._by_id):
            self._api.unregister(hotkey_id)
        self._by_id.clear()
        with self._lock:
            desired = dict(self._desired)
        results: dict[str, str | None] = {}
        seen: dict[tuple[int, int], str] = {}
        for index, (action, text) in enumerate(desired.items(), start=1):
            try:
                key = parse_hotkey(text)
            except ValidationError as exc:
                results[action] = str(exc)
                continue
            if key in seen:
                results[action] = f"{normalize_hotkey(text)} is already used for {seen[key]}."
                continue
            if not self._api.register(index, *key):
                results[action] = f"{normalize_hotkey(text)} is already used by another program."
                continue
            seen[key] = action
            self._by_id[index] = action
            results[action] = None
        with self._lock:
            self._results = results
