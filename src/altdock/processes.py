"""Read the list of running processes (to find Roblox clients) using only the standard library."""

from __future__ import annotations

import os
import subprocess  # noqa: S404
import sys
import time
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from pathlib import Path

from altdock.errors import ProcessError, UnsupportedPlatformError

ROBLOX_PLAYER_EXE = "robloxplayerbeta.exe"
ROBLOX_INSTALLER_EXES = frozenset({"robloxplayerinstaller.exe", "robloxplayerlauncher.exe"})
# Without this flag, a console program started by an altdock that has no console of its own (the
# shortcut or the .exe) gets a console window that flashes on screen. 0 on other platforms.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True, slots=True)
class ProcessInfo:
    pid: int
    name: str
    parent_pid: int


def roblox_player_pids(processes: Iterable[ProcessInfo]) -> set[int]:
    """PIDs of running Roblox game clients."""
    return {p.pid for p in processes if p.name.casefold() == ROBLOX_PLAYER_EXE}


if sys.platform == "win32":
    import ctypes

    _TH32CS_SNAPPROCESS = 0x2

    class _ProcessEntry(ctypes.Structure):
        """The Win32 PROCESSENTRY32W structure."""

        _fields_ = [
            ("dwSize", ctypes.c_uint32),
            ("cntUsage", ctypes.c_uint32),
            ("th32ProcessID", ctypes.c_uint32),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", ctypes.c_uint32),
            ("cntThreads", ctypes.c_uint32),
            ("th32ParentProcessID", ctypes.c_uint32),
            ("pcPriClassBase", ctypes.c_int32),
            ("dwFlags", ctypes.c_uint32),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    def list_processes() -> list[ProcessInfo]:
        """Snapshot all running processes (name and PID only; no process is opened)."""
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        entry_ptr = ctypes.POINTER(_ProcessEntry)
        k.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        k.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        k.Process32FirstW.argtypes = [ctypes.c_void_p, entry_ptr]
        k.Process32FirstW.restype = ctypes.c_int
        k.Process32NextW.argtypes = [ctypes.c_void_p, entry_ptr]
        k.Process32NextW.restype = ctypes.c_int
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.CloseHandle.restype = ctypes.c_int

        snapshot = k.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            raise ProcessError(f"Could not list processes (error {ctypes.get_last_error()}).")
        try:
            entry = _ProcessEntry()
            entry.dwSize = ctypes.sizeof(_ProcessEntry)
            found: list[ProcessInfo] = []
            ok = k.Process32FirstW(snapshot, ctypes.byref(entry))
            while ok:
                found.append(
                    ProcessInfo(
                        pid=int(entry.th32ProcessID),
                        name=str(entry.szExeFile),
                        parent_pid=int(entry.th32ParentProcessID),
                    )
                )
                ok = k.Process32NextW(snapshot, ctypes.byref(entry))
            return found
        finally:
            k.CloseHandle(snapshot)

else:

    def list_processes() -> list[ProcessInfo]:
        raise UnsupportedPlatformError("Listing processes is only supported on Windows.")


def roblox_installer_running(processes: Iterable[ProcessInfo]) -> bool:
    """Whether Roblox's installer/updater (the blue "Roblox" window) is running."""
    return any(p.name.casefold() in ROBLOX_INSTALLER_EXES for p in processes)


def installer_running() -> bool:
    try:
        return roblox_installer_running(list_processes())
    except (ProcessError, UnsupportedPlatformError):
        return False  # if we cannot tell, do not hold launches back


def list_roblox_pids() -> set[int]:
    """PIDs of the Roblox game clients running right now."""
    return roblox_player_pids(list_processes())


def wait_for_new_pid(
    before: Collection[int],
    *,
    list_pids: Callable[[], set[int]],
    timeout: float = 60.0,
    poll_interval: float = 0.5,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int | None:
    """Wait for a Roblox client that wasn't running in ``before``; return its PID or ``None``.

    Polls twice a second, which is negligible CPU while Roblox starts up.
    """
    known = set(before)
    deadline = clock() + timeout
    while True:
        new = list_pids() - known
        if new:
            return min(new)
        if clock() >= deadline:
            return None
        sleep(poll_interval)


def terminate_process(pid: int, force: bool = False) -> None:
    """Ask Windows to close a process (politely), or force it with ``force=True``.

    Uses the system ``taskkill`` tool with a numeric PID only; there is no shell and no
    user-supplied text. A polite request closes the program's windows like clicking the X.
    """
    if sys.platform != "win32":
        raise UnsupportedPlatformError("Closing Roblox is only supported on Windows.")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError("pid must be a positive integer")
    taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"
    command = [str(taskkill), "/PID", str(pid)]
    if force:
        command.append("/F")
    subprocess.run(  # noqa: S603
        command, capture_output=True, check=False, timeout=15, creationflags=NO_WINDOW
    )


@dataclass(frozen=True, slots=True)
class CloseResult:
    requested: frozenset[int]  # clients that were asked to close
    forced: frozenset[int]  # clients that ignored the polite request and were force-closed
    still_running: frozenset[int]  # clients that could not be closed at all


def close_clients(
    pids: Collection[int],
    *,
    list_pids: Callable[[], set[int]],
    terminate: Callable[[int, bool], None] = terminate_process,
    grace: float = 4.0,
    poll_interval: float = 0.5,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> CloseResult:
    """Close the given Roblox clients: politely first, forcing only the ones that don't leave.

    Only PIDs that are Roblox game clients *right now* are touched, so a PID that has since
    been reused by another program is never closed.
    """
    targets = set(pids) & list_pids()
    for pid in sorted(targets):
        terminate(pid, False)

    deadline = clock() + grace
    while targets & list_pids() and clock() < deadline:
        sleep(poll_interval)

    stubborn = targets & list_pids()
    for pid in sorted(stubborn):
        terminate(pid, True)
    if stubborn:
        deadline = clock() + 3.0
        while stubborn & list_pids() and clock() < deadline:
            sleep(poll_interval)
    return CloseResult(
        requested=frozenset(targets),
        forced=frozenset(stubborn),
        still_running=frozenset(targets & list_pids()),
    )


def close_installers(
    *,
    list_procs: Callable[[], Iterable[ProcessInfo]] = list_processes,
    kill: Callable[..., None] = terminate_process,
) -> list[int]:
    """Force-close Roblox's installer processes and say which. A stuck installer (often waiting
    behind an error window) holds Roblox's one-installer-at-a-time lock, so every later launch
    fails with "another RobloxPlayerInstaller is running". People fix it by hand in Task Manager.
    """
    try:
        pids = sorted(p.pid for p in list_procs() if p.name.casefold() in ROBLOX_INSTALLER_EXES)
    except (ProcessError, UnsupportedPlatformError):
        return []
    for pid in pids:
        kill(pid, force=True)
    return pids
