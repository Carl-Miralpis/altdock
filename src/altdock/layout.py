"""Pure geometry for arranging windows. No Windows calls here."""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top


def grid_layout(
    count: int, area: Rect, *, gap: int = 6, aspect: float = 16 / 9, columns: int | None = None
) -> list[Rect]:
    """Cells for ``count`` windows, filled left to right then top to bottom.

    The number of columns is chosen so each cell is as close as possible to ``aspect`` (a
    window shape Roblox is happy with), preferring fewer empty cells when that ties.
    """
    if count <= 0:
        return []
    for margin in (gap, 0):
        best: tuple[tuple[float, int, int], int, float, float] | None = None
        for cols in [min(max(columns, 1), count)] if columns else range(1, count + 1):
            rows = math.ceil(count / cols)
            cell_w = (area.width - margin * (cols + 1)) / cols
            cell_h = (area.height - margin * (rows + 1)) / rows
            if cell_w < 1 or cell_h < 1:
                continue
            key = (round(abs(math.log((cell_w / cell_h) / aspect)), 6), cols * rows - count, cols)
            if best is None or key < best[0]:
                best = (key, cols, cell_w, cell_h)
        if best is not None:
            _, cols, cell_w, cell_h = best
            cells = []
            for index in range(count):
                row, col = divmod(index, cols)
                left = area.left + margin + col * (cell_w + margin)
                top = area.top + margin + row * (cell_h + margin)
                right, bottom = left + cell_w, top + cell_h
                cells.append(Rect(round(left), round(top), round(right), round(bottom)))
            return cells
    return [area] * count  # the area is too small to divide: stack them


def clamp_into(rect: Rect, area: Rect) -> Rect:
    """Slide ``rect`` (same size) inside ``area``; if it is too big for it, align it top-left."""
    left = max(area.left, min(rect.left, area.right - rect.width))
    top = max(area.top, min(rect.top, area.bottom - rect.height))
    return Rect(left, top, left + rect.width, top + rect.height)


@dataclass(frozen=True, slots=True)
class Arrangement:
    rects: list[Rect]  # one per window, in order (left to right, then top to bottom)
    overlapped: bool  # whether neighbouring windows had to overlap


def _axis(total: int, size: int, count: int) -> tuple[float, float, float]:
    """Place ``count`` windows of ``size`` along a length ``total``: (first offset, step, overlap).

    If they fit, the free space is shared evenly (also around the edges). If not, they are spread
    evenly from edge to edge so every neighbouring pair overlaps by the same amount.
    """
    if count == 1:
        return (total - size) / 2, 0.0, 0.0
    if count * size <= total:
        gap = (total - count * size) / (count + 1)
        return gap, size + gap, 0.0
    step = (total - size) / (count - 1)
    return 0.0, step, max(0.0, (size - step) / size)


def _visible_areas(
    count: int, cols: int, width: int, height: int, x_step: float, y_step: float
) -> list[float]:
    """How much of each window stays visible when later windows sit in front of earlier ones."""
    cover_x, cover_y = max(0.0, width - x_step), max(0.0, height - y_step)
    visible = []
    for index in range(count):
        right = index % cols < cols - 1 and index + 1 < count  # a window to its right
        below = index + cols < count  # a window below it
        covered = 0.0
        if right:
            covered += cover_x * height
        if below:
            covered += cover_y * width
        if right and below:
            covered -= cover_x * cover_y  # the corner both of them cover
        visible.append(width * height - covered)
    return visible


def arrange_overlapping(
    count: int, area: Rect, size: tuple[int, int], *, columns: int | None = None
) -> Arrangement:
    """Tidy layout for windows that cannot be made smaller than ``size``: the least overlap.

    Tries every number of columns (or just ``columns`` if given) and keeps the one where the
    *most covered* window still shows the most, preferring balanced rows and columns when that
    ties, then spaces columns and rows evenly. Row-major order: the last windows go to the bottom
    right and should be raised last so they are in front.
    """
    if count <= 0:
        return Arrangement([], False)
    width, height = size
    candidates = [min(max(columns, 1), count)] if columns else range(1, count + 1)
    best = None
    for cols in candidates:
        rows = math.ceil(count / cols)
        x_off, x_step, x_overlap = _axis(area.width, width, cols)
        y_off, y_step, y_overlap = _axis(area.height, height, rows)
        visible = _visible_areas(count, cols, width, height, x_step, y_step)
        score = (-round(min(visible) / 1000), abs(cols - rows), -round(sum(visible) / 1000), -cols)
        if best is None or score < best[0]:
            best = (score, cols, (x_off, x_step), (y_off, y_step), x_overlap + y_overlap > 0)
    assert best is not None  # noqa: S101 - count >= 1 guarantees one candidate
    _, cols, (x_off, x_step), (y_off, y_step), overlapped = best
    rects = []
    for index in range(count):
        row, col = divmod(index, cols)
        left = round(area.left + x_off + col * x_step)
        top = round(area.top + y_off + row * y_step)
        rects.append(Rect(left, top, left + width, top + height))
    return Arrangement(rects, overlapped)


def cascade(count: int, area: Rect, size: tuple[int, int], *, step: int = 32) -> Arrangement:
    """Windows stacked diagonally, each ``step`` px right and down from the one before.

    The step shrinks if there are too many windows to fit, and the whole stack is centred in the
    area. Raise the windows in order so the last one is in front.
    """
    if count <= 0:
        return Arrangement([], False)
    width, height = size
    if count == 1:
        return Arrangement([Rect(*_centre(area, width, height))], False)
    room_x, room_y = (area.width - width) / (count - 1), (area.height - height) / (count - 1)
    d = max(0.0, min(float(step), room_x, room_y))
    left0 = area.left + (area.width - (width + (count - 1) * d)) / 2
    top0 = area.top + (area.height - (height + (count - 1) * d)) / 2
    rects = []
    for index in range(count):
        left, top = round(left0 + index * d), round(top0 + index * d)
        rects.append(Rect(left, top, left + width, top + height))
    return Arrangement(rects, True)


def _centre(area: Rect, width: int, height: int) -> tuple[int, int, int, int]:
    left = round(area.left + (area.width - width) / 2)
    top = round(area.top + (area.height - height) / 2)
    return left, top, left + width, top + height
