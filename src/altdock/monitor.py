"""Watch the Roblox clients altdock launched and note when one stops running."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping


class ClientMonitor:
    """Tracks launched clients by PID and reports each one that disappears, once."""

    def __init__(
        self,
        list_pids: Callable[[], set[int]],
        *,
        emit: Callable[[str], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._list_pids = list_pids
        self._emit = emit
        self._clock = clock
        self._start = clock()
        self._names: dict[int, str] = {}
        self.exited: dict[int, float] = {}  # pid -> seconds since monitoring began
        self.closed: set[int] = set()  # clients altdock closed on purpose (not "exits")

    @property
    def tracked(self) -> dict[int, str]:
        return dict(self._names)

    def track(self, pid: int, name: str) -> None:
        self._names[pid] = name

    def mark_closed(self, pids: Iterable[int]) -> None:
        """Record clients that altdock closed deliberately so they aren't reported as exits."""
        self.closed.update(pids)

    def check(self) -> None:
        """Compare the tracked PIDs with what is running now and report new exits."""
        if not self._names:
            return
        alive = self._list_pids()
        for pid, name in self._names.items():
            if pid not in alive and pid not in self.exited and pid not in self.closed:
                elapsed = self._clock() - self._start
                self.exited[pid] = elapsed
                self._emit(f"[+{elapsed:.0f}s] {name} (pid {pid}) is no longer running.")

    def all_gone(self) -> bool:
        """True when nothing is left to watch (no clients tracked, or all have exited)."""
        return all(pid in self.exited or pid in self.closed for pid in self._names)


def watch_after_release(
    tracked: Mapping[int, str],
    *,
    list_pids: Callable[[], set[int]],
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    seconds: float = 6.0,
) -> list[str]:
    """Watch ``tracked`` clients for a few seconds and return the names of any that closed.

    Used right after multi-instance is released: Roblox closes extra clients once nothing
    holds its singleton lock any more, and this makes that visible instead of mysterious.
    """
    monitor = ClientMonitor(list_pids, emit=lambda _line: None, clock=clock)
    for pid, name in tracked.items():
        monitor.track(pid, name)
    remaining = seconds
    while remaining > 0:
        step = min(1.0, remaining)
        sleep(step)
        remaining -= step
        monitor.check()
    return [tracked[pid] for pid in monitor.exited]
