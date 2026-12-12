from collections.abc import Collection

from altdock.layout import Rect
from altdock.window_manager import WindowManager

SCREEN = Rect(0, 0, 1920, 1040)


class FakeApi:
    def __init__(self, windows: dict[int, int], min_size: tuple[int, int] | None = None) -> None:
        self.windows = windows  # pid -> hwnd
        self.min_size = min_size  # like Roblox: a window will not shrink below this
        self.rects: dict[int, Rect] = {}
        self.raised: list[int] = []
        self.areas: dict[int, Rect] = {}  # hwnd -> the work area of the monitor it is on
        self.cursor_area = SCREEN  # the monitor the mouse pointer is on
        self.minimized: set[int] = set()
        self.maximized: set[int] = set()
        self.moves: list[tuple[int, Rect]] = []
        self.calls: list[tuple[str, int]] = []
        self.asked_for: list[list[int]] = []
        self.front_works = True

    def windows_for_pids(self, pids: Collection[int]) -> dict[int, int]:
        self.asked_for.append(sorted(pids))
        return {pid: hwnd for pid, hwnd in self.windows.items() if pid in pids}

    def work_area(self) -> Rect:
        return SCREEN

    def work_area_of(self, hwnd: int) -> Rect:
        return self.areas.get(hwnd, SCREEN)

    def work_area_at_cursor(self) -> Rect:
        return self.cursor_area

    def is_minimized(self, hwnd: int) -> bool:
        return hwnd in self.minimized

    def is_maximized(self, hwnd: int) -> bool:
        return hwnd in self.maximized

    def minimize(self, hwnd: int) -> None:
        self.calls.append(("minimize", hwnd))
        self.minimized.add(hwnd)

    def restore(self, hwnd: int) -> None:
        self.calls.append(("restore", hwnd))
        self.minimized.discard(hwnd)
        self.maximized.discard(hwnd)

    def move(self, hwnd: int, rect: Rect) -> bool:
        self.moves.append((hwnd, rect))
        width, height = rect.width, rect.height
        if self.min_size is not None:
            width, height = max(width, self.min_size[0]), max(height, self.min_size[1])
        self.rects[hwnd] = Rect(rect.left, rect.top, rect.left + width, rect.top + height)
        return True

    def get_rect(self, hwnd: int) -> Rect:
        return self.rects[hwnd]

    def raise_window(self, hwnd: int) -> None:
        self.raised.append(hwnd)

    def bring_to_front(self, hwnd: int) -> bool:
        self.calls.append(("front", hwnd))
        return self.front_works


def manager(api: FakeApi, pids: list[int]) -> WindowManager:
    return WindowManager(api, lambda: pids, label=lambda pid: f"Alt{pid}")


def test_tile_arranges_windows_in_account_order() -> None:
    api = FakeApi({10: 100, 20: 200, 30: 300, 40: 400})
    result = manager(api, [30, 10, 40, 20]).tile()  # account order, not pid order
    assert result.ok and result.count == 4 and result.message == "Tiled 4 of 4 window(s)."
    assert [hwnd for hwnd, _ in api.moves] == [300, 100, 400, 200]
    cells = [rect for _, rect in api.moves]
    assert cells[0].left < cells[1].left and cells[0].top == cells[1].top < cells[2].top


def test_tile_restores_minimized_and_maximized_windows_first() -> None:
    api = FakeApi({10: 100, 20: 200})
    api.minimized.add(100)
    api.maximized.add(200)
    manager(api, [10, 20]).tile()
    assert ("restore", 100) in api.calls and ("restore", 200) in api.calls
    assert len(api.moves) == 2


def test_only_the_managed_pids_are_ever_looked_up_or_touched() -> None:
    api = FakeApi({10: 100, 20: 200, 999: 9999})  # 999 is some other program's window
    manager(api, [10, 20]).minimize_all()
    assert api.asked_for == [[10, 20]]
    assert sorted(h for _, h in api.calls) == [100, 200]
    assert all(h != 9999 for _, h in api.calls)


def test_clients_without_a_window_are_skipped() -> None:
    api = FakeApi({10: 100})  # pid 20 has no window yet
    result = manager(api, [10, 20]).tile()
    assert result.count == 1 and result.message == "Tiled 1 of 1 window(s)."


def test_nothing_to_do_is_reported_not_an_error_crash() -> None:
    for action in ("tile", "minimize_all", "restore_all", "focus_next"):
        result = getattr(manager(FakeApi({}), []), action)()
        assert not result.ok and "No altdock clients" in result.message
    assert FakeApi({}).asked_for == []


def test_minimize_all_and_restore_all() -> None:
    api = FakeApi({10: 100, 20: 200})
    mgr = manager(api, [10, 20])
    assert mgr.minimize_all().message == "Minimised 2 window(s)."
    assert api.minimized == {100, 200}
    result = mgr.restore_all()
    assert api.minimized == set() and len(api.moves) == 2  # brought back and arranged
    assert result.ok and result.message.startswith("Restored 2 window(s). Tiled 2")


def test_focus_next_cycles_through_clients_and_wraps() -> None:
    api = FakeApi({10: 100, 20: 200, 30: 300})
    mgr = manager(api, [10, 20, 30])
    messages = [mgr.focus_next().message for _ in range(4)]
    assert messages == [
        "Alt10 is in front.",
        "Alt20 is in front.",
        "Alt30 is in front.",
        "Alt10 is in front.",
    ]
    assert [h for kind, h in api.calls if kind == "front"] == [100, 200, 300, 100]


def test_focus_next_restores_a_minimized_client_and_reports_a_failure() -> None:
    api = FakeApi({10: 100})
    api.minimized.add(100)
    api.front_works = False
    result = manager(api, [10]).focus_next()
    assert ("restore", 100) in api.calls
    assert not result.ok and result.message == "Could not bring Alt10 forward."


def test_a_client_that_disappears_does_not_break_the_cycle() -> None:
    api = FakeApi({10: 100, 20: 200})
    mgr = manager(api, [10, 20])
    mgr.focus_next()
    mgr.focus_next()  # now on 20
    del api.windows[20]
    assert mgr.focus_next().message == "Alt10 is in front."


# ---- windows that refuse to shrink (Roblox has a minimum window size) --------------------------


def test_windows_that_cannot_shrink_are_kept_off_the_taskbar() -> None:
    """The reported bug: 4 windows, each at least 954x640, cannot make 2 rows on 1040 px."""
    api = FakeApi({10: 100, 20: 200, 30: 300, 40: 400}, min_size=(954, 640))
    result = manager(api, [10, 20, 30, 40]).tile()
    assert result.ok and "larger than their cells, so they overlap" in result.message
    for hwnd in (100, 200, 300, 400):
        rect = api.rects[hwnd]
        assert SCREEN.left <= rect.left and rect.right <= SCREEN.right  # fully on screen
        assert SCREEN.top <= rect.top and rect.bottom <= SCREEN.bottom  # not behind the taskbar
        assert (rect.width, rect.height) == (954, 640)  # and not squashed below the minimum
    assert api.rects[300].bottom == SCREEN.bottom and api.rects[400].bottom == SCREEN.bottom
    assert api.raised == [100, 200, 300, 400]  # the bottom row is raised last, so it is in front


def test_a_single_window_larger_than_its_cell_is_pulled_back_on_screen() -> None:
    api = FakeApi({10: 100}, min_size=(3000, 2000))  # bigger than the whole screen
    manager(api, [10]).tile()
    assert api.rects[100].left == SCREEN.left and api.rects[100].top == SCREEN.top


def test_windows_that_fit_are_not_adjusted_or_reordered() -> None:
    api = FakeApi({10: 100, 20: 200})
    result = manager(api, [10, 20]).tile()
    assert result.message == "Tiled 2 of 2 window(s)." and api.raised == [] and len(api.moves) == 2


def test_six_clients_on_a_1080p_screen_end_up_in_a_tidy_staggered_grid() -> None:
    """The reported screenshot: six windows with a minimum size of 800x630."""
    api = FakeApi({10: 100, 20: 200, 30: 300, 40: 400, 50: 500, 60: 600}, min_size=(800, 630))
    result = manager(api, [10, 20, 30, 40, 50, 60]).tile()
    assert result.ok and "evenly staggered" in result.message
    rects = [api.rects[h] for h in (100, 200, 300, 400, 500, 600)]
    assert [r.left for r in rects] == [0, 560, 1120, 0, 560, 1120]  # even columns, in account order
    assert [r.top for r in rects] == [0, 0, 0, 410, 410, 410]  # even rows: the screen is 1040 tall
    assert all((r.width, r.height) == (800, 630) for r in rects)
    assert api.raised == [100, 200, 300, 400, 500, 600]  # raised in order: the last row is in front


# ---- cascade, gather (to the mouse's monitor) and the columns setting ---------------------------

SECOND = Rect(1920, 0, 3840, 1032)  # a second monitor to the right of the first


def test_cascade_stacks_the_windows_diagonally_with_the_last_in_front() -> None:
    api = FakeApi({n: n * 10 for n in range(1, 9)}, min_size=(800, 630))
    result = manager(api, list(range(1, 9))).cascade()
    assert result.ok and result.message == "Cascaded 8 window(s)."
    rects = [api.rects[n * 10] for n in range(1, 9)]
    steps = {(b.left - a.left, b.top - a.top) for a, b in zip(rects, rects[1:], strict=False)}
    assert steps == {(32, 32)}  # the same diagonal step each time
    assert all(r.left >= 0 and r.right <= 1920 and r.top >= 0 and r.bottom <= 1040 for r in rects)
    assert api.raised == [n * 10 for n in range(1, 9)]  # raised in order: last is in front


def test_the_number_of_tile_columns_can_be_forced() -> None:
    api = FakeApi({n: n * 10 for n in range(1, 9)}, min_size=(800, 630))
    WindowManager(api, lambda: list(range(1, 9)), columns=lambda: 3).tile()
    rects = [api.rects[n * 10] for n in range(1, 9)]
    columns, rows = {r.left for r in rects}, {r.top for r in rects}
    assert (len(columns), len(rows)) == (3, 3)  # the 3x3 that was asked for
    auto = FakeApi({n: n * 10 for n in range(1, 9)}, min_size=(800, 630))
    manager(auto, list(range(1, 9))).tile()
    assert len({auto.rects[n * 10].left for n in range(1, 9)}) == 4  # automatic: 4 columns x 2 rows


def test_tiling_and_cascading_stay_on_the_monitor_the_windows_are_on() -> None:
    api = FakeApi({10: 100, 20: 200})
    api.areas = {100: SECOND, 200: SECOND}  # both windows live on the second monitor
    manager(api, [10, 20]).tile()
    assert all(
        SECOND.left <= api.rects[h].left and api.rects[h].right <= SECOND.right for h in (100, 200)
    )


def test_gather_moves_every_window_to_the_monitor_under_the_mouse() -> None:
    api = FakeApi({10: 100, 20: 200, 30: 300, 40: 400}, min_size=(800, 630))
    api.minimized.add(300)  # a minimised one comes along too
    api.cursor_area = SECOND
    result = manager(api, [10, 20, 30, 40]).gather()
    assert result.ok and result.message.startswith("Moved 4 window(s) to this screen.")
    for hwnd in (100, 200, 300, 400):
        rect = api.rects[hwnd]
        assert SECOND.left <= rect.left and rect.right <= SECOND.right
        assert SECOND.top <= rect.top and rect.bottom <= SECOND.bottom
    assert ("restore", 300) in api.calls


def test_gather_arranges_the_way_you_last_did() -> None:
    api = FakeApi({10: 100, 20: 200, 30: 300}, min_size=(800, 630))
    mgr = manager(api, [10, 20, 30])
    mgr.cascade()
    api.cursor_area = SECOND
    assert "Cascaded 3 window(s)." in mgr.gather().message  # it was a cascade, so it stays one
    mgr.tile()
    assert "Tiled" in mgr.gather().message  # and after a tile, it tiles


def test_the_new_actions_report_nothing_to_do_when_no_client_has_a_window() -> None:
    for action in ("cascade", "gather"):
        result = getattr(manager(FakeApi({}), []), action)()
        assert not result.ok and "No altdock clients" in result.message
