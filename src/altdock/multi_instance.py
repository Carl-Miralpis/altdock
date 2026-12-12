"""Let several Roblox clients run at once by owning Roblox's singleton mutex.

Roblox starts only one client because every client checks a named Windows mutex
(``ROBLOX_singletonMutex``). While altdock owns that mutex, additional clients can start.
altdock only creates and holds *its own handle* to a named kernel object; it never opens,
inspects, or modifies any Roblox process.

A Windows mutex belongs to the thread that acquired it, so one dedicated thread acquires,
holds and releases it. While holding, that thread sleeps in a blocking wait and uses no CPU.
"""

from __future__ import annotations

import dataclasses
import sys
import threading
from collections.abc import Collection
from dataclasses import dataclass
from typing import Protocol

from altdock.errors import UnsupportedPlatformError

MUTEX_NAME = "ROBLOX_singletonMutex"
EVENT_NAME = "ROBLOX_singletonEvent"

WAIT_OBJECT_0 = 0x0
WAIT_ABANDONED_0 = 0x80
WAIT_TIMEOUT = 0x102
WAIT_FAILED = 0xFFFFFFFF
ERROR_ALREADY_EXISTS = 183
_OWNED = (WAIT_OBJECT_0, WAIT_ABANDONED_0)

LOCK_MUTEX = "mutex"
LOCK_EVENT = "event"
ALL_LOCKS = (LOCK_MUTEX, LOCK_EVENT)


class MutexApi(Protocol):
    """The few kernel32 calls needed (a protocol so tests can fake Windows)."""

    def create_mutex(self, name: str) -> tuple[int, bool] | None:
        """Create or open a named mutex (not owned). Returns ``(handle, already_existed)``."""
        ...

    def create_event(self, name: str) -> tuple[int, bool] | None: ...

    def wait(self, handle: int, timeout_ms: int) -> int: ...

    def release_mutex(self, handle: int) -> bool: ...

    def close(self, handle: int) -> bool: ...

    def last_error(self) -> int: ...


if sys.platform == "win32":
    import ctypes

    class Kernel32Api:
        """MutexApi backed by the real kernel32."""

        def __init__(self) -> None:
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
            k.CreateMutexW.restype = ctypes.c_void_p
            k.CreateEventW.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_wchar_p,
            ]
            k.CreateEventW.restype = ctypes.c_void_p
            k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            k.WaitForSingleObject.restype = ctypes.c_uint32
            k.ReleaseMutex.argtypes = [ctypes.c_void_p]
            k.ReleaseMutex.restype = ctypes.c_int
            k.CloseHandle.argtypes = [ctypes.c_void_p]
            k.CloseHandle.restype = ctypes.c_int
            self._k = k

        def create_mutex(self, name: str) -> tuple[int, bool] | None:
            ctypes.set_last_error(0)
            handle = self._k.CreateMutexW(None, 0, name)  # bInitialOwner = FALSE
            if not handle:
                return None
            return int(handle), ctypes.get_last_error() == ERROR_ALREADY_EXISTS

        def create_event(self, name: str) -> tuple[int, bool] | None:
            ctypes.set_last_error(0)
            handle = self._k.CreateEventW(None, 1, 0, name)  # manual-reset, not signalled
            if not handle:
                return None
            return int(handle), ctypes.get_last_error() == ERROR_ALREADY_EXISTS

        def wait(self, handle: int, timeout_ms: int) -> int:
            return int(self._k.WaitForSingleObject(handle, timeout_ms))

        def release_mutex(self, handle: int) -> bool:
            return bool(self._k.ReleaseMutex(handle))

        def close(self, handle: int) -> bool:
            return bool(self._k.CloseHandle(handle))

        def last_error(self) -> int:
            return int(ctypes.get_last_error())

else:

    class Kernel32Api:
        """Placeholder so imports work off Windows; it cannot be instantiated."""

        def __init__(self) -> None:
            raise UnsupportedPlatformError("Multi-instance needs Windows.")

        def create_mutex(self, name: str) -> tuple[int, bool] | None:
            raise UnsupportedPlatformError("Multi-instance needs Windows.")

        def create_event(self, name: str) -> tuple[int, bool] | None:
            raise UnsupportedPlatformError("Multi-instance needs Windows.")

        def wait(self, handle: int, timeout_ms: int) -> int:
            raise UnsupportedPlatformError("Multi-instance needs Windows.")

        def release_mutex(self, handle: int) -> bool:
            raise UnsupportedPlatformError("Multi-instance needs Windows.")

        def close(self, handle: int) -> bool:
            raise UnsupportedPlatformError("Multi-instance needs Windows.")

        def last_error(self) -> int:
            raise UnsupportedPlatformError("Multi-instance needs Windows.")


@dataclass(frozen=True, slots=True)
class MultiInstanceStatus:
    running: bool = False  # the holder thread is alive
    owned: bool = False  # altdock owns the mutex: extra Roblox clients may start
    waiting: bool = False  # another Roblox client owns it; waiting for that client to exit
    adopted_existing: bool = False  # the named objects already existed when we opened them
    held: tuple[str, ...] = ()  # which objects we hold: "mutex" and/or "event"
    error: str | None = None


class MultiInstanceController(Protocol):
    def enable(self, timeout: float = 5.0) -> MultiInstanceStatus: ...

    def disable(self) -> None: ...


class MultiInstance:
    """Owns Roblox's singleton mutex on a dedicated thread while enabled."""

    def __init__(
        self,
        api: MutexApi | None = None,
        *,
        poll_ms: int = 500,
        objects: Collection[str] = ALL_LOCKS,
    ) -> None:
        chosen = tuple(o for o in ALL_LOCKS if o in objects)
        if not chosen or set(objects) - set(ALL_LOCKS):
            raise ValueError(f"objects must be a non-empty subset of {ALL_LOCKS}")
        self._api = api
        self._poll_ms = poll_ms
        self._objects = chosen
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._status = MultiInstanceStatus()

    @property
    def status(self) -> MultiInstanceStatus:
        with self._lock:
            return self._status

    def enable(self, timeout: float = 5.0) -> MultiInstanceStatus:
        """Start holding the mutex. Returns once the first acquire attempt has finished."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self._status
            api = self._api or Kernel32Api()  # raises UnsupportedPlatformError off Windows
            self._stop.clear()
            self._ready.clear()
            self._status = MultiInstanceStatus(running=True)
            self._thread = threading.Thread(
                target=self._run, args=(api,), name="altdock-roblox-singleton", daemon=True
            )
            self._thread.start()
        if not self._ready.wait(timeout):
            self._update(error="The singleton holder thread did not start in time.")
        return self.status

    def disable(self) -> None:
        """Release the mutex (on its owning thread) and stop the holder thread."""
        with self._lock:
            thread = self._thread
        self._stop.set()
        if thread is not None:
            thread.join(timeout=5.0)
        with self._lock:
            if thread is not None and thread is self._thread and not thread.is_alive():
                self._thread = None

    def __enter__(self) -> MultiInstance:
        self.enable()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.disable()

    # -- holder thread -----------------------------------------------------

    def _update(self, **changes: object) -> None:
        with self._lock:
            self._status = dataclasses.replace(self._status, **changes)  # type: ignore[arg-type]

    def _run(self, api: MutexApi) -> None:
        handles: list[int] = []
        mutex_handle: int | None = None
        owned = False
        try:
            existed = False
            held: list[str] = []
            if LOCK_MUTEX in self._objects:
                mutex = api.create_mutex(MUTEX_NAME)
                if mutex is None:
                    self._update(error="Windows refused to create the Roblox singleton mutex.")
                    return
                mutex_handle = mutex[0]
                handles.append(mutex_handle)
                held.append(LOCK_MUTEX)
                existed = mutex[1]
            if LOCK_EVENT in self._objects:
                event = api.create_event(EVENT_NAME)
                if event is not None:
                    handles.append(event[0])
                    held.append(LOCK_EVENT)
                    existed = existed or event[1]
                elif mutex_handle is None:
                    self._update(error="Windows refused to create the Roblox singleton event.")
                    return
                # with the mutex held, a missing event is not fatal
            self._update(adopted_existing=existed, held=tuple(held))

            if mutex_handle is None:
                owned = True  # event-only mode: holding the event object is all there is to do
                self._update(owned=True)
            else:
                result = api.wait(mutex_handle, 0)  # try to own it right now
                if result in _OWNED:
                    owned = True
                    self._update(owned=True)
                elif result == WAIT_TIMEOUT:
                    # A running Roblox client owns it. Tell the caller, then keep waiting in
                    # case that client exits (a blocking wait, so no busy loop).
                    self._update(waiting=True)
                    self._ready.set()
                    while not self._stop.is_set():
                        result = api.wait(mutex_handle, self._poll_ms)
                        if result in _OWNED:
                            owned = True
                            self._update(owned=True, waiting=False)
                            break
                        if result != WAIT_TIMEOUT:
                            self._update(
                                waiting=False,
                                error="Windows stopped waiting for the Roblox mutex "
                                f"(error {api.last_error()}).",
                            )
                            return
                else:
                    self._update(
                        error="Windows could not wait for the Roblox mutex "
                        f"(error {api.last_error()})."
                    )
                    return

            self._ready.set()
            self._stop.wait()  # hold until disable(); sleeps with no CPU use
        finally:
            try:
                if owned and mutex_handle is not None:
                    api.release_mutex(mutex_handle)
            finally:
                for handle in handles:
                    api.close(handle)
                self._update(owned=False, waiting=False, running=False)
                self._ready.set()
