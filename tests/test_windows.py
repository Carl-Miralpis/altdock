import ctypes
import struct
import sys

import pytest

from altdock.errors import UnsupportedPlatformError
from altdock.keepalive import KeepAlivePolicy
from altdock.windows import (
    DEFAULT_KEY,
    KEY_SCANCODES,
    UI_WINDOW_TITLE,
    UI_WINDOW_TITLES,
    WindowsInput,
    _Input,
    build_steps,
    focus_ui_window,
    normalize_key,
    show_error_popup,
    step_pause,
)


@pytest.mark.skipif(struct.calcsize("P") != 8, reason="64-bit layout check")
def test_input_structure_matches_the_64_bit_win32_layout() -> None:
    assert ctypes.sizeof(_Input) == 40


def test_space_is_a_scan_coded_tap() -> None:
    down, up = (s[0] for s in build_steps("space"))
    assert down.type == up.type == 1  # keyboard events
    assert down.u.ki.wScan == up.u.ki.wScan == 0x39 and down.u.ki.wVk == up.u.ki.wVk == 0
    assert down.u.ki.dwFlags == 0x0008 and up.u.ki.dwFlags == 0x000A  # SCANCODE, SCANCODE|KEYUP
    assert step_pause("space") == 0.05  # the timing that was proven to work


def test_every_supported_key_is_sent_by_scan_code_and_released() -> None:
    for key in KEY_SCANCODES:
        steps = build_steps(key)
        assert len(steps) == 2
        down, up = steps[0][0].u.ki, steps[1][0].u.ki
        assert down.wVk == up.wVk == 0 and down.wScan == up.wScan == KEY_SCANCODES[key]
        assert down.dwFlags & 0x0008 and not down.dwFlags & 0x0002  # pressed
        assert up.dwFlags & 0x0008 and up.dwFlags & 0x0002  # released: never left held down


def test_the_scan_codes_are_the_us_keyboard_positions() -> None:
    expected = {
        "space": 0x39,
        "1": 0x02,
        "2": 0x03,
        "5": 0x06,
        "9": 0x0A,
        "0": 0x0B,
        "q": 0x10,
        "p": 0x19,
        "a": 0x1E,
        "l": 0x26,
        "z": 0x2C,
        "m": 0x32,
    }
    assert {k: KEY_SCANCODES[k] for k in expected} == expected
    assert (
        len(set(KEY_SCANCODES.values())) == len(KEY_SCANCODES) == 37
    )  # space + 10 digits + 26 letters


def test_key_names_are_normalised_and_unsuitable_ones_rejected() -> None:
    assert [normalize_key(k) for k in ("Space", " SPACE ", "3", " x ", "Q")] == [
        "space",
        "space",
        "3",
        "x",
        "q",
    ]
    assert DEFAULT_KEY == "space"
    for bad in ("", "  ", "ab", "11", "!", "esc", "f15", "enter", "space bar", None, 5, ["a"]):
        with pytest.raises(ValueError, match="single letter or digit"):
            normalize_key(bad)
    with pytest.raises(ValueError):
        build_steps("esc")


def test_the_default_keep_alive_policy_is_space_every_eight_minutes() -> None:
    policy = KeepAlivePolicy()
    assert policy.action == "space" and policy.interval == 480.0  # two chances inside 20 minutes


@pytest.mark.skipif(sys.platform == "win32", reason="only meaningful off Windows")
def test_input_is_unavailable_off_windows() -> None:
    with pytest.raises(UnsupportedPlatformError):
        WindowsInput()


class FakeFocus:
    def __init__(self, hwnd: int | None, *, can_focus: bool = True) -> None:
        self.hwnd, self.can_focus = hwnd, can_focus
        self.focused: list[int] = []
        self.searched: tuple[str, ...] = ()

    def find_window_titled(self, titles: tuple[str, ...]) -> int | None:
        self.searched = titles
        return self.hwnd

    def bring_to_front(self, hwnd: int) -> bool:
        self.focused.append(hwnd)
        return self.can_focus


def test_an_open_ui_window_is_brought_to_the_front() -> None:
    fake = FakeFocus(4242)
    assert focus_ui_window(fake) is True
    assert fake.focused == [4242] and fake.searched == UI_WINDOW_TITLES


def test_no_window_or_a_window_that_will_not_focus_reports_false() -> None:
    assert focus_ui_window(FakeFocus(None)) is False
    assert focus_ui_window(FakeFocus(7, can_focus=False)) is False


def test_the_window_title_matches_the_page_title_and_is_exact() -> None:
    from altdock.webui import _read_static

    assert f"<title>{UI_WINDOW_TITLE}</title>" in _read_static("index.html").decode()
    assert UI_WINDOW_TITLE in UI_WINDOW_TITLES
    assert "altdock - Visual Studio Code" not in UI_WINDOW_TITLES  # exact titles, not prefixes


@pytest.mark.skipif(sys.platform == "win32", reason="only meaningful off Windows")
def test_focusing_is_a_quiet_no_op_off_windows() -> None:
    assert focus_ui_window() is False


def test_error_popups_are_a_quiet_no_op_off_windows() -> None:
    if sys.platform != "win32":
        show_error_popup("altdock", "boom")  # must not raise
