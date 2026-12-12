"""Arrange, minimise and raise the Roblox windows that altdock manages.

Like Astro, this only ever touches windows of processes it is told about, and the caller only
passes PIDs of Roblox clients that altdock started and that are still Roblox game clients. It
moves and shows/hides windows with the ordinary Windows calls; it never touches Roblox's
memory.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Protocol

from altdock.layout import Rect, arrange_overlapping, cascade, clamp_into, grid_layout


class WindowApi(Protocol):
    def windows_for_pids(self, pids: Collection[int]) -> dict[int, int]:
        """The main window of each given process (processes without one are omitted)."""
        ...

    def work_area_of(self, hwnd: int) -> Rect:
        """The usable area (screen minus taskbar) of the monitor this window is on."""
        ...

    def work_area_at_cursor(self) -> Rect:
        """The usable area of the monitor the mouse pointer is on."""
        ...

    def is_minimized(self, hwnd: int) -> bool: ...

    def is_maximized(self, hwnd: int) -> bool: ...

    def minimize(self, hwnd: int) -> None: ...

    def restore(self, hwnd: int) -> None:
        """Un-minimise / un-maximise without taking focus."""
        ...

    def move(self, hwnd: int, rect: Rect) -> bool: ...

    def get_rect(self, hwnd: int) -> Rect:
        """The window's real position and size (a window may refuse to be made smaller)."""
        ...

    def raise_window(self, hwnd: int) -> None:
        """Put the window above the others without taking focus."""
        ...

    def bring_to_front(self, hwnd: int) -> bool: ...


@dataclass(frozen=True, slots=True)
class ActionResult:
    ok: bool
    message: str
    count: int = 0


_NONE = ActionResult(False, "No altdock clients with a window are running.")


class WindowManager:
    def __init__(
        self,
        api: WindowApi,
        managed_pids: Callable[[], Sequence[int]],
        *,
        label: Callable[[int], str] = lambda pid: f"pid {pid}",
        gap: int = 6,
        columns: Callable[[], int] = lambda: 0,
    ) -> None:
        self._columns = columns  # 0 = choose the number of columns automatically
        self._layout = "tile"  # what "gather" and "restore all" re-apply
        self._api = api
        self._managed = managed_pids
        self._label = label
        self._gap = gap
        self._focused: int | None = None

    def _targets(self) -> list[tuple[int, int]]:
        pids = list(dict.fromkeys(self._managed()))  # keep the order, drop duplicates
        windows = self._api.windows_for_pids(pids) if pids else {}
        return [(pid, windows[pid]) for pid in pids if pid in windows]

    def _restore_if_needed(self, hwnd: int) -> None:
        if self._api.is_minimized(hwnd) or self._api.is_maximized(hwnd):
            self._api.restore(hwnd)

    def tile(self) -> ActionResult:
        """Arrange every managed window in a tidy grid, on the monitor the windows are on."""
        targets = self._targets()
        if not targets:
            return _NONE
        self._layout = "tile"
        for _, hwnd in targets:
            self._restore_if_needed(hwnd)
        return self._tile(targets, self._api.work_area_of(targets[0][1]))

    def cascade(self) -> ActionResult:
        """Stack the windows diagonally, each a little right and down from the last."""
        targets = self._targets()
        if not targets:
            return _NONE
        self._layout = "cascade"
        for _, hwnd in targets:
            self._restore_if_needed(hwnd)
        return self._cascade(targets, self._api.work_area_of(targets[0][1]))

    def gather(self) -> ActionResult:
        """Move every window to the monitor the mouse pointer is on, arranged as last used."""
        targets = self._targets()
        if not targets:
            return _NONE
        for _, hwnd in targets:
            self._restore_if_needed(hwnd)
        area = self._api.work_area_at_cursor()
        if self._layout == "cascade":
            arranged = self._cascade(targets, area)
        else:
            arranged = self._tile(targets, area)
        message = f"Moved {len(targets)} window(s) to this screen. {arranged.message}"
        return ActionResult(arranged.ok, message, arranged.count)

    def _tile(self, targets: list[tuple[int, int]], area: Rect) -> ActionResult:
        forced = self._columns() or None
        cells = grid_layout(len(targets), area, gap=self._gap, columns=forced)
        moved = 0
        for (_, hwnd), cell in zip(targets, cells, strict=True):
            moved += bool(self._api.move(hwnd, cell))
        # Roblox will not shrink a window below its minimum size, so read back the real sizes. If
        # the grid cells were too small, lay the windows out again at their real size with the least
        # overlap, spaced evenly (the last row and column in front), instead of leaving a pile.
        actuals = [self._api.get_rect(hwnd) for _, hwnd in targets]
        too_big = any(
            a.width > c.width + 1 or a.height > c.height + 1
            for a, c in zip(actuals, cells, strict=True)
        )
        overlapped = False
        if too_big:
            size = (max(a.width for a in actuals), max(a.height for a in actuals))
            arrangement = arrange_overlapping(len(targets), area, size, columns=forced)
            for (_, hwnd), rect in zip(targets, arrangement.rects, strict=True):
                self._api.move(hwnd, rect)
            overlapped = arrangement.overlapped
        self._keep_inside(targets, area)
        if overlapped:
            for _, hwnd in targets:  # in grid order, so the bottom row ends up in front
                self._api.raise_window(hwnd)
        note = ""
        if overlapped:
            note = " They are larger than their cells, so they overlap (evenly staggered)."
        return ActionResult(moved > 0, f"Tiled {moved} of {len(targets)} window(s).{note}", moved)

    def _cascade(self, targets: list[tuple[int, int]], area: Rect) -> ActionResult:
        for _, hwnd in targets:  # squeeze each window to find the smallest size it allows
            self._api.move(hwnd, Rect(area.left, area.top, area.left + 100, area.top + 100))
        smallest = [self._api.get_rect(hwnd) for _, hwnd in targets]
        width = min(area.width, max(max(r.width for r in smallest), area.width // 2))
        height = min(area.height, max(max(r.height for r in smallest), area.height * 3 // 5))
        arrangement = cascade(len(targets), area, (width, height))
        for (_, hwnd), rect in zip(targets, arrangement.rects, strict=True):
            self._api.move(hwnd, rect)
        self._keep_inside(targets, area)
        for _, hwnd in targets:  # in order, so the last window is in front
            self._api.raise_window(hwnd)
        return ActionResult(True, f"Cascaded {len(targets)} window(s).", len(targets))

    def _keep_inside(self, targets: list[tuple[int, int]], area: Rect) -> None:
        """A last safety net: nothing may stick out of the visible area (behind the taskbar)."""
        for _, hwnd in targets:
            actual = self._api.get_rect(hwnd)
            fitted = clamp_into(actual, area)
            if fitted != actual:
                self._api.move(hwnd, fitted)

    def minimize_all(self) -> ActionResult:
        targets = self._targets()
        if not targets:
            return _NONE
        for _, hwnd in targets:
            self._api.minimize(hwnd)
        return ActionResult(True, f"Minimised {len(targets)} window(s).", len(targets))

    def restore_all(self) -> ActionResult:
        """Bring every minimised window back and arrange them all."""
        targets = self._targets()
        if not targets:
            return _NONE
        for _, hwnd in targets:
            self._restore_if_needed(hwnd)
        tiled = self.cascade() if self._layout == "cascade" else self.tile()
        message = f"Restored {len(targets)} window(s). {tiled.message}"
        return ActionResult(tiled.ok, message, len(targets))

    def focus_next(self) -> ActionResult:
        """Bring the next managed client to the front, cycling through them in account order."""
        targets = self._targets()
        if not targets:
            return _NONE
        pids = [pid for pid, _ in targets]
        index = (pids.index(self._focused) + 1) % len(pids) if self._focused in pids else 0
        pid, hwnd = targets[index]
        self._restore_if_needed(hwnd)
        ok = self._api.bring_to_front(hwnd)
        self._focused = pid
        name = self._label(pid)
        message = f"{name} is in front." if ok else f"Could not bring {name} forward."
        return ActionResult(ok, message, 1)
