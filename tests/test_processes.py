import sys
from unittest import mock

import pytest

from altdock.errors import UnsupportedPlatformError
from altdock.processes import (
    ProcessInfo,
    close_clients,
    list_processes,
    roblox_player_pids,
    terminate_process,
    wait_for_new_pid,
)


def proc(pid: int, name: str) -> ProcessInfo:
    return ProcessInfo(pid=pid, name=name, parent_pid=0)


def test_only_game_clients_are_counted() -> None:
    processes = [
        proc(1, "RobloxPlayerBeta.exe"),
        proc(2, "robloxplayerbeta.exe"),
        proc(3, "RobloxPlayerLauncher.exe"),
        proc(4, "RobloxCrashHandler.exe"),
        proc(5, "chrome.exe"),
        proc(6, "NotRobloxPlayerBeta.exe"),
    ]
    assert roblox_player_pids(processes) == {1, 2}


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_returns_a_new_pid_immediately() -> None:
    clock = Clock()
    pid = wait_for_new_pid(
        {10}, list_pids=lambda: {10, 11}, sleep=clock.sleep, clock=clock, timeout=5
    )
    assert pid == 11 and clock.sleeps == []


def test_waits_until_a_client_appears() -> None:
    clock = Clock()
    snapshots = iter([{10}, {10}, {10}, {10, 12}])
    pid = wait_for_new_pid(
        {10}, list_pids=lambda: next(snapshots), sleep=clock.sleep, clock=clock, timeout=30
    )
    assert pid == 12 and len(clock.sleeps) == 3


def test_times_out_with_none() -> None:
    clock = Clock()
    pid = wait_for_new_pid(
        {10}, list_pids=lambda: {10}, sleep=clock.sleep, clock=clock, timeout=3, poll_interval=1
    )
    assert pid is None and clock.sleeps == [1, 1, 1]


def test_ignores_clients_that_were_already_running() -> None:
    clock = Clock()
    assert (
        wait_for_new_pid(
            {10, 11}, list_pids=lambda: {10, 11}, sleep=clock.sleep, clock=clock, timeout=1
        )
        is None
    )


@pytest.mark.skipif(sys.platform == "win32", reason="only meaningful off Windows")
def test_listing_processes_is_unavailable_off_windows() -> None:
    with pytest.raises(UnsupportedPlatformError):
        list_processes()


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_listing_processes_finds_this_python_process() -> None:
    import os

    assert any(p.pid == os.getpid() for p in list_processes())


# ---- closing clients ----------------------------------------------------------------------


class Machine:
    """Running Roblox PIDs plus a terminate() with configurable stubbornness."""

    def __init__(self, pids: set[int], *, stubborn: set[int] | None = None) -> None:
        self.pids = set(pids)
        self.stubborn = set(stubborn or set())  # ignore polite requests, die only when forced
        self.calls: list[tuple[int, bool]] = []
        self.clock = Clock()

    def list_pids(self) -> set[int]:
        return set(self.pids)

    def terminate(self, pid: int, force: bool) -> None:
        self.calls.append((pid, force))
        if force or pid not in self.stubborn:
            self.pids.discard(pid)

    def close(self, pids: set[int], **kw: float) -> object:
        return close_clients(
            pids,
            list_pids=self.list_pids,
            terminate=self.terminate,
            sleep=self.clock.sleep,
            clock=self.clock,
            **kw,
        )


def test_clients_that_close_politely_are_not_forced() -> None:
    machine = Machine({10, 11})
    result = machine.close({10, 11})
    assert machine.calls == [(10, False), (11, False)]
    assert result.requested == {10, 11} and not result.forced and not result.still_running  # type: ignore[attr-defined]


def test_a_stubborn_client_is_force_closed_after_the_grace_period() -> None:
    machine = Machine({10, 11}, stubborn={11})
    result = machine.close({10, 11}, grace=4.0)
    assert (11, True) in machine.calls and (10, True) not in machine.calls
    assert result.forced == {11} and not result.still_running  # type: ignore[attr-defined]
    assert machine.clock.now >= 4.0  # it really waited before forcing


def test_a_client_that_cannot_be_closed_is_reported() -> None:
    machine = Machine({10})
    machine.terminate = lambda pid, force: machine.calls.append((pid, force))  # type: ignore[method-assign]
    result = machine.close({10}, grace=1.0)
    assert result.still_running == {10}  # type: ignore[attr-defined]


def test_only_current_roblox_clients_are_ever_touched() -> None:
    machine = Machine({10})
    machine.close({10, 999})  # 999 is not a Roblox client (e.g. its PID was reused)
    assert machine.calls == [(10, False)]


def test_closing_nothing_does_nothing() -> None:
    machine = Machine(set())
    machine.close({5})
    assert machine.calls == []


@pytest.mark.skipif(sys.platform == "win32", reason="only meaningful off Windows")
def test_terminate_is_unavailable_off_windows() -> None:
    with pytest.raises(UnsupportedPlatformError):
        terminate_process(123)


def test_terminate_builds_a_taskkill_command_with_only_a_numeric_pid() -> None:
    with (
        mock.patch.object(sys, "platform", "win32"),
        mock.patch("altdock.processes.subprocess.run") as run,
    ):
        terminate_process(4321)
        terminate_process(4321, force=True)
    polite, forced = (call.args[0] for call in run.call_args_list)
    assert polite[1:] == ["/PID", "4321"] and polite[0].lower().endswith("taskkill.exe")
    assert forced[1:] == ["/PID", "4321", "/F"]


@pytest.mark.parametrize("bad", [0, -1, True, "12 & calc"])
def test_terminate_rejects_anything_but_a_positive_integer_pid(bad: object) -> None:
    with (
        mock.patch.object(sys, "platform", "win32"),
        mock.patch("altdock.processes.subprocess.run"),
        pytest.raises(ValueError),
    ):
        terminate_process(bad)  # type: ignore[arg-type]


def test_roblox_installer_processes_are_recognised() -> None:
    from altdock.processes import ProcessInfo, roblox_installer_running

    def procs(*names: str) -> list[ProcessInfo]:
        return [ProcessInfo(pid=i, name=n, parent_pid=0) for i, n in enumerate(names, 1)]

    assert roblox_installer_running(procs("explorer.exe", "RobloxPlayerInstaller.exe"))
    assert roblox_installer_running(procs("ROBLOXPLAYERLAUNCHER.EXE"))
    assert not roblox_installer_running(procs("RobloxPlayerBeta.exe", "chrome.exe"))
    assert not roblox_installer_running([])


def test_a_stuck_installer_is_force_closed_and_nothing_else_is_touched() -> None:
    from altdock.processes import ProcessInfo, close_installers

    procs = [
        ProcessInfo(pid=10, name="RobloxPlayerInstaller.exe", parent_pid=0),
        ProcessInfo(
            pid=11, name="RobloxPlayerBeta.exe", parent_pid=0
        ),  # a real client: never touched
        ProcessInfo(pid=12, name="chrome.exe", parent_pid=0),
        ProcessInfo(pid=13, name="ROBLOXPLAYERLAUNCHER.EXE", parent_pid=0),
    ]
    killed: list[tuple[int, bool]] = []
    result = close_installers(
        list_procs=lambda: procs, kill=lambda pid, force=False: killed.append((pid, force))
    )
    assert result == [10, 13] and killed == [(10, True), (13, True)]
    assert close_installers(list_procs=lambda: [], kill=lambda *a, **k: None) == []
