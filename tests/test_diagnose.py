import json
from collections.abc import Mapping
from typing import Any

import pytest

from altdock.auth.diagnose import fingerprint, run_diagnosis
from altdock.auth.roblox_api import FetchResult
from altdock.errors import LoginCancelled

ORIGINAL = "ORIGINAL-COOKIE-VALUE-123"
ROTATED = "ROTATED-COOKIE-VALUE-456"
USER = json.dumps({"id": 7, "name": "Alt_One"}).encode()


class FakeBrowser:
    def __init__(self, cookie_values: list[str]) -> None:
        self.values = cookie_values
        self.calls = 0
        self.alive = True
        self.closed_at_call: int | None = None

    def is_alive(self) -> bool:
        return self.alive

    def cookies(self) -> list[dict[str, Any]]:
        value = self.values[min(self.calls, len(self.values) - 1)]
        self.calls += 1
        return [{"name": ".ROBLOSECURITY", "value": value, "domain": ".roblox.com"}]

    def close(self) -> None:
        self.alive = False
        self.closed_at_call = self.calls


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def run(browser: FakeBrowser, fetch: Any) -> list[str]:
    lines: list[str] = []
    clock = Clock()
    run_diagnosis(browser, fetch=fetch, sleep=clock.sleep, clock=clock, emit=lines.append)
    return lines


def test_output_never_contains_cookie_values() -> None:
    def fetch(_u: str, headers: Mapping[str, str]) -> FetchResult:
        return FetchResult(200, USER, (f".ROBLOSECURITY={ROTATED}; Path=/",))

    text = "\n".join(run(FakeBrowser([ORIGINAL]), fetch))
    assert ORIGINAL not in text and ROTATED not in text
    assert fingerprint(ORIGINAL) in text and fingerprint(ROTATED) in text


def test_timeline_shows_when_roblox_stops_accepting_the_original_cookie() -> None:
    def fetch(_u: str, headers: Mapping[str, str]) -> FetchResult:
        value = headers["Cookie"].split("=", 1)[1]
        if value == ORIGINAL:
            return FetchResult(401, b"")
        return FetchResult(200, USER)

    lines = run(FakeBrowser([ORIGINAL]), fetch)
    assert any("HTTP 401" in line for line in lines)
    assert lines[-1].endswith("done")


def test_reports_a_new_cookie_sent_via_set_cookie() -> None:
    def fetch(_u: str, headers: Mapping[str, str]) -> FetchResult:
        return FetchResult(200, USER, (f".ROBLOSECURITY={ROTATED}",))

    lines = run(FakeBrowser([ORIGINAL]), fetch)
    assert any("Set-Cookie sent a NEW value" in line for line in lines)


def test_reports_when_the_browsers_own_cookie_changes() -> None:
    fetch = lambda *_: FetchResult(200, USER)  # noqa: E731
    lines = run(FakeBrowser([ORIGINAL, ROTATED]), fetch)
    assert any("CHANGED since login" in line for line in lines)


def test_browser_is_closed_before_the_post_close_checks() -> None:
    browser = FakeBrowser([ORIGINAL])
    lines = run(browser, lambda *_: FetchResult(200, USER))
    closed_at = next(i for i, line in enumerate(lines) if "browser closed" in line)
    assert any("right after closing" in line for line in lines[closed_at:])
    assert browser.closed_at_call is not None


def test_cancelled_if_the_browser_dies_before_login() -> None:
    class Dead(FakeBrowser):
        def is_alive(self) -> bool:
            return False

    with pytest.raises(LoginCancelled):
        run(Dead([ORIGINAL]), lambda *_: FetchResult(200, USER))
