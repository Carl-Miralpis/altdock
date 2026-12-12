import json
from collections.abc import Mapping
from typing import Any

import pytest

from altdock.auth.capture import CapturedLogin, extract_session_cookie, wait_for_login
from altdock.auth.roblox_api import RobloxUser
from altdock.errors import CdpError, LoginCancelled, LoginTimeout
from altdock.security.secret import Secret


def cookie(
    value: str, *, domain: str = ".roblox.com", name: str = ".ROBLOSECURITY"
) -> dict[str, Any]:
    return {"name": name, "value": value, "domain": domain}


class FakeSession:
    """Plays back a script: a list of cookie lists, exceptions, or the string 'CLOSE'."""

    def __init__(self, script: list[Any]) -> None:
        self._script = script
        self._i = 0
        self.alive = True

    def is_alive(self) -> bool:
        return self.alive

    def cookies(self) -> list[dict[str, Any]]:
        item = self._script[min(self._i, len(self._script) - 1)]
        self._i += 1
        if isinstance(item, Exception):
            raise item
        if item == "CLOSE":
            self.alive = False
            return []
        return list(item)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class FakeRoblox:
    """Accepts only cookies listed in ``valid``; counts every lookup."""

    def __init__(self, valid: set[str]) -> None:
        self.valid = valid
        self.calls: list[str] = []

    def __call__(self, _url: str, headers: Mapping[str, str]) -> tuple[int, bytes]:
        value = headers["Cookie"].split("=", 1)[1]
        self.calls.append(value)
        if value in self.valid:
            return 200, json.dumps({"id": 7, "name": "Alt_One", "displayName": "One"}).encode()
        return 401, b""


def run(session: FakeSession, roblox: FakeRoblox, timeout: float = 30.0) -> CapturedLogin:
    clock = FakeClock()
    return wait_for_login(
        session, timeout=timeout, poll_interval=1.0, fetch=roblox, sleep=clock.sleep, clock=clock
    )


def test_returns_login_once_the_cookie_appears() -> None:
    roblox = FakeRoblox({"good"})
    result = run(FakeSession([[], [], [cookie("good")]]), roblox)
    assert result.user == RobloxUser(7, "Alt_One", "One")
    assert result.cookie.reveal() == "good"
    assert roblox.calls == ["good"]


def test_captured_login_repr_hides_the_cookie() -> None:
    login = CapturedLogin(cookie=Secret("topsecret"), user=RobloxUser(1, "a", "a"))
    assert "topsecret" not in repr(login)


def test_cookie_for_another_domain_is_ignored() -> None:
    roblox = FakeRoblox({"good"})
    with pytest.raises(LoginTimeout):
        run(FakeSession([[cookie("good", domain="evil.com")]]), roblox, timeout=5)
    assert roblox.calls == []


def test_closing_the_browser_cancels() -> None:
    with pytest.raises(LoginCancelled):
        run(FakeSession([[], "CLOSE"]), FakeRoblox(set()))


def test_times_out_when_nobody_logs_in() -> None:
    with pytest.raises(LoginTimeout):
        run(FakeSession([[]]), FakeRoblox(set()), timeout=5)


def test_a_rejected_cookie_is_checked_once_then_new_value_is_tried() -> None:
    roblox = FakeRoblox({"good"})
    session = FakeSession(
        [[cookie("stale")], [cookie("stale")], [cookie("stale")], [cookie("good")]]
    )
    result = run(session, roblox)
    assert result.cookie.reveal() == "good"
    assert roblox.calls == ["stale", "good"]  # no hammering Roblox with the same bad cookie


def test_transient_devtools_errors_are_retried() -> None:
    roblox = FakeRoblox({"good"})
    result = run(FakeSession([CdpError("hiccup"), [cookie("good")]]), roblox)
    assert result.cookie.reveal() == "good"


def test_devtools_error_after_browser_exit_means_cancelled() -> None:
    session = FakeSession([CdpError("gone")])
    session.alive = True

    class Dying(FakeSession):
        def cookies(self) -> list[dict[str, Any]]:
            self.alive = False
            raise CdpError("gone")

    with pytest.raises(LoginCancelled):
        run(Dying([[]]), FakeRoblox(set()))


def test_extract_session_cookie_rules() -> None:
    assert extract_session_cookie([cookie("v")]) is not None
    assert extract_session_cookie([cookie("v", domain="www.roblox.com")]) is not None
    assert extract_session_cookie([cookie("v", domain="roblox.com")]) is not None
    assert extract_session_cookie([cookie("v", name="other")]) is None
    assert extract_session_cookie([cookie("")]) is None
    assert extract_session_cookie([cookie("v", domain="notroblox.com")]) is None
    assert extract_session_cookie([]) is None


def test_capture_keeps_the_rotated_cookie_not_the_original() -> None:
    from altdock.auth.roblox_api import FetchResult

    def fetch(_url: str, _headers: Mapping[str, str]) -> FetchResult:
        body = json.dumps({"id": 7, "name": "Alt_One"}).encode()
        return FetchResult(200, body, (".ROBLOSECURITY=ROTATED; Path=/",))

    clock = FakeClock()
    result = wait_for_login(
        FakeSession([[cookie("ORIGINAL")]]), fetch=fetch, sleep=clock.sleep, clock=clock
    )
    assert result.cookie.reveal() == "ROTATED"
