"""Generates the altdock brand mark: assets/altdock-mark.svg, assets/altdock.ico and
src/altdock/web/icon.png (pure Python, no dependencies).

Run once after changing the geometry: python scripts/make_icon.py
The inline logo in src/altdock/web/index.html is a copy of altdock-mark.svg.
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SIZES = (16, 24, 32, 48, 64, 128, 256)
SUPERSAMPLE = 4

# ---- the mark, traced from the brand board (units are arbitrary; the box is below) ----------
BOX_X, BOX_Y, BOX_W, BOX_H = 40.0, 30.0, 960.0, 785.0
A_OUTER = (  # chunky A, with a rounded right tip
    (385, 98),
    (578, 497),
    (570, 535),
    (545, 572),
    (510, 598),
    (480, 612),
    (215, 712),
    (183, 793),
    (62, 793),
)
A_HOLE = ((387, 337), (472, 520), (270, 598))  # triangular counter
GAP = 46.0  # dark gap kept between the A and the slate shapes behind it
# D: a thick arc whose stem leans like the A's right edge.
# Outer and inner shape: (top, bottom, arc centre x, arc rx)
D_OUTER = (237.0, 795.0, 640.0, 255.0)
D_INNER = (325.0, 707.0, 640.0, 167.0)
D_STEM_OUT, D_STEM_IN, D_LEAN = 600.0, 672.0, 0.44  # stem x at the bottom of each edge, dx per dy
# stacked windows: (top y, start x, right x, corner radius, end y, stroke, hook)
BRACKETS = (
    (71.0, 432.0, 959.0, 44.0, 600.0, 42.0, True),
    (161.0, 462.0, 871.0, 36.0, 340.0, 42.0, False),
)
CYAN_A, CYAN_MID, CYAN_B = (63, 145, 137), (63, 145, 137), (63, 145, 137)  # A, left to right
SLATE_TOP, SLATE_BOTTOM = (112, 118, 127), (100, 106, 115)  # D gradient, top to bottom
BRACKET_COLORS = ((82, 88, 96), (92, 98, 107))
NAVY_TOP, NAVY_BOTTOM = (19, 21, 24), (13, 14, 16)  # app icon tile

_HOOK = 40.0  # the outer bracket curls inward at its lower end


def _bracket_path(spec: tuple[float, float, float, float, float, float, bool]) -> str:
    top, start, right, radius, end, _width, hook = spec
    path = (
        f"M{start:g} {top:g}H{right - radius:g}"
        f"A{radius:g} {radius:g} 0 0 1 {right:g} {top + radius:g}"
    )
    if hook:
        return path + f"V{end - _HOOK:g}A{_HOOK:g} {_HOOK:g} 0 0 1 {right - _HOOK:g} {end:g}"
    return path + f"V{end:g}"


def _d_path(box: tuple[float, float, float, float], stem_bottom: float) -> str:
    top, bottom, cx, rx = box
    ry, cy = (bottom - top) / 2, (top + bottom) / 2
    left_top = stem_bottom - D_LEAN * (bottom - top)
    if stem_bottom <= cx:  # the stem line meets the bottom edge left of the arc
        return (
            f"M{left_top:g} {top:g}H{cx:g}A{rx:g} {ry:g} 0 0 1 {cx:g} {bottom:g}H{stem_bottom:g}Z"
        )
    # otherwise the stem line cuts the arc: find where (the arc is below its centre there)
    lo, hi = cy, bottom
    for _ in range(60):
        mid = (lo + hi) / 2
        on_arc = cx + rx * math.sqrt(max(0.0, 1 - ((mid - cy) / ry) ** 2))
        if on_arc > stem_bottom - D_LEAN * (bottom - mid):
            lo = mid
        else:
            hi = mid
    y = (lo + hi) / 2
    x = stem_bottom - D_LEAN * (bottom - y)
    return f"M{left_top:g} {top:g}H{cx:g}A{rx:g} {ry:g} 0 0 1 {x:.1f} {y:.1f}Z"


def _poly(points: tuple[tuple[float, float], ...]) -> str:
    return "M" + "L".join(f"{x:g} {y:g}" for x, y in points) + "Z"


_BOX = f"{BOX_X:g} {BOX_Y:g} {BOX_W:g} {BOX_H:g}"
_BOX_ATTRS = f'x="{BOX_X:g}" y="{BOX_Y:g}" width="{BOX_W:g}" height="{BOX_H:g}"'
_D_PATH = _d_path(D_OUTER, D_STEM_OUT) + _d_path(D_INNER, D_STEM_IN)
_A_PATH = _poly(A_OUTER) + _poly(A_HOLE)

SVG = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="{_BOX}" fill="none">
  <defs>
    <linearGradient id="altdock-a" x1="150" y1="0" x2="580" y2="0" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="rgb{CYAN_A}"/>
      <stop offset="0.55" stop-color="rgb{CYAN_MID}"/>
      <stop offset="1" stop-color="rgb{CYAN_B}"/>
    </linearGradient>
    <linearGradient id="altdock-d" x1="0" y1="{D_OUTER[0]:g}" x2="0" y2="{D_OUTER[1]:g}"
        gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="rgb{SLATE_TOP}"/>
      <stop offset="1" stop-color="rgb{SLATE_BOTTOM}"/>
    </linearGradient>
    <mask id="altdock-gap" maskUnits="userSpaceOnUse" {_BOX_ATTRS}>
      <rect {_BOX_ATTRS} fill="#fff"/>
      <path d="{_poly(A_OUTER)}" fill="#000" stroke="#000" stroke-width="{2 * GAP:g}"
        stroke-linejoin="round"/>
    </mask>
  </defs>
  <g mask="url(#altdock-gap)">
    <path d="{_bracket_path(BRACKETS[0])}" stroke="rgb{BRACKET_COLORS[0]}"
      stroke-width="{BRACKETS[0][5]:g}"/>
    <path d="{_bracket_path(BRACKETS[1])}" stroke="rgb{BRACKET_COLORS[1]}"
      stroke-width="{BRACKETS[1][5]:g}"/>
    <path fill="url(#altdock-d)" fill-rule="evenodd" d="{_D_PATH}"/>
  </g>
  <path fill="url(#altdock-a)" fill-rule="evenodd" d="{_A_PATH}"/>
</svg>
"""


def _in_polygon(x: float, y: float, pts: tuple[tuple[float, float], ...]) -> bool:
    inside = False
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1], strict=True):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


Point = tuple[float, float]
Bracket = tuple[float, float, float, float, float, float, bool]


def _near_polygon(x: float, y: float, pts: tuple[Point, ...], distance: float) -> bool:
    if _in_polygon(x, y, pts):
        return True
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1], strict=True):
        dx, dy = x2 - x1, y2 - y1
        t = min(max(((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy), 0.0), 1.0)
        if math.hypot(x - (x1 + t * dx), y - (y1 + t * dy)) <= distance:
            return True
    return False


def _in_d(x: float, y: float, box: tuple[float, float, float, float], stem_bottom: float) -> bool:
    top, bottom, cx, rx = box
    if not top <= y <= bottom or x < stem_bottom - D_LEAN * (bottom - y):
        return False
    if x <= cx:
        return True
    cy, ry = (top + bottom) / 2, (bottom - top) / 2
    return ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 <= 1


def _in_bracket(x: float, y: float, spec: Bracket) -> bool:
    top, start, right, radius, end, width, hook = spec
    half, corner = width / 2, right - radius
    if start <= x <= corner and abs(y - top) <= half:
        return True
    on_arc = abs(math.hypot(x - corner, y - (top + radius)) - radius) <= half
    if x >= corner and y <= top + radius and on_arc:
        return True
    if top + radius <= y <= (end - _HOOK if hook else end) and abs(x - right) <= half:
        return True
    if hook:
        hx, hy = right - _HOOK, end - _HOOK
        return x >= hx and y >= hy and abs(math.hypot(x - hx, y - hy) - _HOOK) <= half
    return False


def _mix(a: tuple[int, ...], b: tuple[int, ...], t: float) -> tuple[float, float, float]:
    t = min(max(t, 0.0), 1.0)
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


def _mark(x: float, y: float) -> tuple[float, float, float] | None:
    """The colour of the mark at (x, y) in the mark's own units, or None where it is empty."""
    if _in_polygon(x, y, A_OUTER) and not _in_polygon(x, y, A_HOLE):
        t = (x - 150) / 430  # same horizontal axis as the SVG gradient
        if t < 0.55:
            return _mix(CYAN_A, CYAN_MID, t / 0.55)
        return _mix(CYAN_MID, CYAN_B, (t - 0.55) / 0.45)
    slate: tuple[float, float, float] | None = None
    if _in_d(x, y, D_OUTER, D_STEM_OUT) and not _in_d(x, y, D_INNER, D_STEM_IN):
        slate = _mix(SLATE_TOP, SLATE_BOTTOM, (y - D_OUTER[0]) / (D_OUTER[1] - D_OUTER[0]))
    else:
        for spec, colour in zip(BRACKETS, BRACKET_COLORS, strict=True):
            if _in_bracket(x, y, spec):
                slate = (float(colour[0]), float(colour[1]), float(colour[2]))
                break
    if slate is not None and not _near_polygon(x, y, A_OUTER, GAP):
        return slate
    return None


def _round_rect(px: float, py: float, x0: float, y0: float, x1: float, y1: float, r: float) -> bool:
    cx, cy = min(max(px, x0 + r), x1 - r), min(max(py, y0 + r), y1 - r)
    return math.hypot(px - cx, py - cy) <= r


def _sample(u: float, v: float) -> tuple[float, float, float, float]:
    """The app icon at (u, v) in 0..1: a navy rounded tile with the mark centred on it."""
    if not _round_rect(u, v, 0.03, 0.03, 0.97, 0.97, 0.22):
        return (0.0, 0.0, 0.0, 0.0)
    scale = 0.68 / 918.0  # the mark (918 units wide) spans 68% of the tile
    mx = (u - 0.5) / scale + 521.0
    my = (v - 0.5) / scale + 422.5
    colour = _mark(mx, my)
    if colour is not None:
        return (*colour, 1.0)
    return (*_mix(NAVY_TOP, NAVY_BOTTOM, v), 1.0)


def _png(size: int, rgba: bytes) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        crc = struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        return struct.pack(">I", len(data)) + body + crc

    rows = b"".join(b"\x00" + rgba[y * size * 4 : (y + 1) * size * 4] for y in range(size))
    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows, 9))
        + chunk(b"IEND", b"")
    )


def render(size: int) -> bytes:
    out = bytearray()
    n = SUPERSAMPLE
    for y in range(size):
        for x in range(size):
            acc = [0.0, 0.0, 0.0, 0.0]
            for sy in range(n):
                for sx in range(n):
                    r, g, b, a = _sample((x + (sx + 0.5) / n) / size, (y + (sy + 0.5) / n) / size)
                    acc[0] += r * a
                    acc[1] += g * a
                    acc[2] += b * a
                    acc[3] += a
            alpha = acc[3] / (n * n)
            if acc[3] > 0:
                out += bytes(int(acc[i] / acc[3]) for i in range(3)) + bytes([round(alpha * 255)])
            else:
                out += b"\x00\x00\x00\x00"
    return bytes(out)


def build_ico(images: dict[int, bytes]) -> bytes:
    header = struct.pack("<HHH", 0, 1, len(images))
    entries, blobs, offset = b"", b"", 6 + 16 * len(images)
    for size, png in images.items():
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset)
        blobs += png
        offset += len(png)
    return header + entries + blobs


def main() -> None:
    images = {size: _png(size, render(size)) for size in SIZES}
    (ROOT / "assets").mkdir(exist_ok=True)
    (ROOT / "assets" / "altdock.ico").write_bytes(build_ico(images))
    (ROOT / "assets" / "altdock-mark.svg").write_text(SVG, encoding="utf-8")
    (ROOT / "src" / "altdock" / "web" / "icon.png").write_bytes(images[128])
    print("wrote assets/altdock.ico, assets/altdock-mark.svg and src/altdock/web/icon.png")


if __name__ == "__main__":
    main()
