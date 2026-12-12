import pytest

from altdock.layout import Rect, arrange_overlapping, cascade, clamp_into, grid_layout

SCREEN = Rect(0, 0, 1920, 1040)


def overlaps(a: Rect, b: Rect) -> bool:
    return a.left < b.right and b.left < a.right and a.top < b.bottom and b.top < a.bottom


def test_one_window_fills_the_area_minus_the_gap() -> None:
    (cell,) = grid_layout(1, SCREEN, gap=6)
    assert (cell.left, cell.top, cell.right, cell.bottom) == (6, 6, 1914, 1034)


def test_two_windows_sit_side_by_side_and_four_make_a_2x2() -> None:
    left, right = grid_layout(2, SCREEN)
    assert left.top == right.top and left.right <= right.left
    cells = grid_layout(4, SCREEN)
    assert len({c.left for c in cells}) == 2 and len({c.top for c in cells}) == 2


@pytest.mark.parametrize("count", range(1, 13))
def test_every_layout_fits_inside_the_area_with_equal_non_overlapping_cells(count: int) -> None:
    cells = grid_layout(count, SCREEN)
    assert len(cells) == count
    assert all(SCREEN.left <= c.left < c.right <= SCREEN.right for c in cells)
    assert all(SCREEN.top <= c.top < c.bottom <= SCREEN.bottom for c in cells)
    widths, heights = [c.width for c in cells], [c.height for c in cells]
    assert max(widths) - min(widths) <= 1 and max(heights) - min(heights) <= 1  # rounding only
    assert not any(overlaps(a, b) for i, a in enumerate(cells) for b in cells[i + 1 :])


def test_cells_fill_left_to_right_then_top_to_bottom() -> None:
    cells = grid_layout(4, SCREEN)
    order = [(c.top, c.left) for c in cells]
    assert order == sorted(order)


def test_a_tall_area_gets_stacked_cells_and_the_origin_is_respected() -> None:
    tall = Rect(100, 50, 1100, 2050)  # 1000 x 2000
    cells = grid_layout(2, tall)
    assert cells[0].left == cells[1].left and cells[0].bottom <= cells[1].top
    assert min(c.left for c in cells) >= 100 and min(c.top for c in cells) >= 50


def test_edge_cases() -> None:
    assert grid_layout(0, SCREEN) == [] and grid_layout(-3, SCREEN) == []
    tiny = Rect(0, 0, 10, 10)
    assert len(grid_layout(5, tiny)) == 5  # too small to divide: still returns something usable


def test_clamp_into_slides_a_rect_back_inside_without_resizing_it() -> None:
    area = Rect(0, 0, 1920, 1032)
    inside = Rect(10, 20, 110, 220)
    assert clamp_into(inside, area) == inside  # already inside: untouched
    assert clamp_into(Rect(6, 519, 960, 1159), area) == Rect(6, 392, 960, 1032)  # past the bottom
    assert clamp_into(Rect(1500, 6, 2454, 646), area) == Rect(966, 6, 1920, 646)  # past the right
    assert clamp_into(Rect(-50, -20, 50, 80), area) == Rect(0, 0, 100, 100)  # off the top-left
    too_big = clamp_into(Rect(5, 5, 4005, 3005), area)
    assert too_big == Rect(0, 0, 4000, 3000)  # too big to fit: aligned top-left


# ---- windows that cannot be made smaller: an even, staggered arrangement -----------------------


def test_six_windows_of_800_by_630_are_spread_evenly_across_a_1080p_screen() -> None:
    """The reported mess: uneven gaps (the first two columns 640 px apart, the third 460)."""
    area = Rect(0, 0, 1920, 1032)
    result = arrange_overlapping(6, area, (800, 630))
    assert result.overlapped
    assert {r.left for r in result.rects} == {0, 560, 1120}  # three even columns, edge to edge
    assert {r.top for r in result.rects} == {0, 402}  # two evenly spaced rows
    assert (
        max(r.right for r in result.rects) == 1920 and max(r.bottom for r in result.rects) == 1032
    )
    assert {(r.width, r.height) for r in result.rects} == {(800, 630)}  # all the same size
    order = [(r.top, r.left) for r in result.rects]
    assert order == sorted(order)  # row by row, left to right: the last windows end up in front


def test_four_windows_of_954_by_640_keep_two_clean_columns_and_overlap_only_vertically() -> None:
    area = Rect(0, 0, 1920, 1040)
    result = arrange_overlapping(4, area, (954, 640))
    columns, rows = sorted({r.left for r in result.rects}), sorted({r.top for r in result.rects})
    assert len(columns) == 2 and columns[0] + 954 <= columns[1]  # side by side, no overlap
    assert rows == [0, 400] and result.rects[-1].bottom == 1040  # bottom row above the taskbar


def test_windows_that_fit_are_not_overlapped_and_the_free_space_is_shared_evenly() -> None:
    area = Rect(0, 0, 1920, 1032)
    result = arrange_overlapping(2, area, (800, 630))
    left, right = result.rects
    assert not result.overlapped and left.right <= right.left
    assert abs(left.left - (area.right - right.right)) <= 1  # the same margin at both ends
    assert abs((right.left - left.right) - left.left) <= 1  # and the same gap between them


def test_every_arrangement_stays_inside_the_area_with_equal_spacing() -> None:
    area = Rect(100, 50, 2020, 1082)  # not at the origin
    for count in range(1, 13):
        rects = arrange_overlapping(count, area, (800, 630)).rects
        assert len(rects) == count
        assert all(area.left <= r.left and r.right <= area.right for r in rects)
        assert all(area.top <= r.top and r.bottom <= area.bottom for r in rects)
        lefts = sorted({r.left for r in rects})
        steps = {b - a for a, b in zip(lefts, lefts[1:], strict=False)}
        assert max(steps, default=0) - min(steps, default=0) <= 1  # even spacing (up to rounding)


def test_a_single_or_no_window_is_handled() -> None:
    assert arrange_overlapping(0, Rect(0, 0, 100, 100), (10, 10)).rects == []
    (only,) = arrange_overlapping(1, Rect(0, 0, 1920, 1032), (800, 630)).rects
    assert (only.left, only.top) == (560, 201)  # centred


# ---- choosing the arrangement: least overlap, balanced, or forced -----------------------------

AREA = Rect(0, 0, 1920, 1032)


def shape(count: int, **kwargs) -> tuple[int, int]:  # type: ignore[no-untyped-def]
    rects = arrange_overlapping(count, AREA, (800, 630), **kwargs).rects
    return len({r.left for r in rects}), len({r.top for r in rects})  # (columns, rows)


def test_eight_windows_use_the_arrangement_that_covers_each_window_least() -> None:
    """The reported screenshot was 2 columns x 4 rows, each window showing only its top 21%."""
    assert shape(8) == (4, 2)  # every window keeps at least ~30% visible (3x3 would be ~22%)
    assert shape(9) == (3, 3)  # a tie on overlap: the balanced grid wins
    assert shape(6) == (3, 2) and shape(4) == (2, 2) and shape(3) == (3, 1)


def test_the_number_of_columns_can_be_forced() -> None:
    assert shape(8, columns=3) == (3, 3)  # the 3x3 that was asked for
    assert shape(8, columns=2) == (2, 4)
    assert shape(3, columns=99) == (3, 1)  # more columns than windows is capped
    assert shape(5, columns=1) == (1, 5)
    forced = arrange_overlapping(8, AREA, (800, 630), columns=3).rects
    assert all(r.left >= 0 and r.right <= 1920 and r.top >= 0 and r.bottom <= 1032 for r in forced)


def test_the_grid_cells_can_also_be_forced_to_a_column_count() -> None:
    cells = grid_layout(6, Rect(0, 0, 1920, 1080), columns=2)
    assert len({c.left for c in cells}) == 2 and len({c.top for c in cells}) == 3
    automatic = grid_layout(6, Rect(0, 0, 1920, 1080))
    assert len({c.left for c in automatic}) == 3  # automatic is unchanged


# ---- cascade ----------------------------------------------------------------------------------


def test_a_cascade_steps_diagonally_and_is_centred() -> None:
    rects = cascade(5, AREA, (800, 630), step=32).rects
    steps = {(b.left - a.left, b.top - a.top) for a, b in zip(rects, rects[1:], strict=False)}
    assert steps == {(32, 32)}  # the same offset every time
    extent = 800 + 4 * 32
    assert rects[0].left == (1920 - extent) // 2 and rects[0].top == (1032 - (630 + 4 * 32)) // 2


def test_a_long_cascade_shrinks_its_step_to_stay_on_screen() -> None:
    result = cascade(20, AREA, (800, 630), step=32)
    assert all(
        r.left >= 0 and r.right <= 1920 and r.top >= 0 and r.bottom <= 1032 for r in result.rects
    )
    d = result.rects[1].top - result.rects[0].top
    assert 0 < d < 32 and result.overlapped  # (1032 - 630) / 19 is about 21 px


def test_cascade_edge_cases() -> None:
    assert cascade(0, AREA, (800, 630)).rects == []
    (only,) = cascade(1, AREA, (800, 630)).rects
    assert (only.left, only.top) == (560, 201)  # one window: centred, no stack
    tight = cascade(3, Rect(0, 0, 800, 630), (800, 630)).rects  # no room to step at all
    assert len({(r.left, r.top) for r in tight}) == 1
