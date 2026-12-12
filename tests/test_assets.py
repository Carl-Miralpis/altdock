import struct
from pathlib import Path

from altdock.webui import _read_static

ROOT = Path(__file__).resolve().parent.parent
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def test_the_ico_contains_every_size_as_valid_png_images() -> None:
    data = (ROOT / "assets" / "altdock.ico").read_bytes()
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind, count) == (0, 1, 7)
    sizes = []
    for i in range(count):
        width, height, _c, _r, _planes, bits, length, offset = struct.unpack(
            "<BBBBHHII", data[6 + 16 * i : 22 + 16 * i]
        )
        sizes.append(width or 256)
        assert data[offset : offset + 8] == PNG_SIGNATURE and length > 50 and bits == 32
    assert sizes == [16, 24, 32, 48, 64, 128, 256]


def test_the_web_icon_is_a_square_png_served_by_the_ui() -> None:
    png = _read_static("icon.png")
    assert png[:8] == PNG_SIGNATURE
    width, height = struct.unpack(">II", png[16:24])
    assert width == height == 128


def test_the_page_links_the_icon() -> None:
    assert 'href="/static/icon.png"' in _read_static("index.html").decode()
