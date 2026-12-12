"""Wait for the user to log in, then return the session cookie and who it belongs to."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from altdock.auth.browser import BrowserSession, find_browser
from altdock.auth.roblox_api import (
    Fetcher,
    RobloxUser,
    default_fetch,
    fetch_authenticated_session,
)
from altdock.errors import (
    AltDockError,
    InvalidSessionError,
    LoginCancelled,
    LoginTimeout,
)
from altdock.security.secret import Secret

COOKIE_NAME = ".ROBLOSECURITY"
DEFAULT_TIMEOUT = 300.0


@dataclass(frozen=True, slots=True)
class CapturedLogin:
    """A verified login. The cookie stays wrapped in :class:`Secret`."""

    cookie: Secret = field(repr=False)
    user: RobloxUser


class LoginSession(Protocol):
    """What the capture loop needs from a browser (real or fake)."""

    def is_alive(self) -> bool: ...

    def cookies(self) -> list[dict[str, Any]]: ...


CaptureFn = Callable[[Path | None, float], CapturedLogin]


def extract_session_cookie(cookies: list[dict[str, Any]]) -> Secret | None:
    """Find the Roblox session cookie in a list of CDP cookie objects."""
    for item in cookies:
        domain = str(item.get("domain", "")).lstrip(".").lower()
        value = item.get("value")
        if (
            item.get("name") == COOKIE_NAME
            and (domain == "roblox.com" or domain.endswith(".roblox.com"))
            and isinstance(value, str)
            and value
        ):
            return Secret(value)
    return None


def wait_for_login(
    session: LoginSession,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    poll_interval: float = 1.0,
    fetch: Fetcher = default_fetch,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> CapturedLogin:
    """Poll the browser once per ``poll_interval`` until a valid login appears.

    Polling once a second keeps CPU use negligible while the user types.
    """
    deadline = clock() + timeout
    rejected: str | None = None  # a cookie value Roblox already refused; don't re-check it
    while True:
        if not session.is_alive():
            raise LoginCancelled("The browser was closed before the login finished.")
        try:
            cookie = extract_session_cookie(session.cookies())
        except AltDockError:
            if not session.is_alive():
                raise LoginCancelled("The browser was closed before the login finished.") from None
            cookie = None  # transient DevTools hiccup; try again next tick
        if cookie is not None and cookie.reveal() != rejected:
            try:
                check = fetch_authenticated_session(cookie, fetch=fetch)
                # Roblox may have rotated the session; keep the newest cookie value.
                return CapturedLogin(cookie=check.cookie, user=check.user)
            except InvalidSessionError:
                rejected = cookie.reveal()
        if clock() >= deadline:
            raise LoginTimeout("No login was completed in time.")
        sleep(poll_interval)


def capture_login_with_browser(
    browser_path: Path | None = None, timeout: float = DEFAULT_TIMEOUT
) -> CapturedLogin:
    """Open a fresh browser profile, wait for a login, and clean everything up."""
    exe = find_browser(browser_path)
    with BrowserSession(exe) as session:
        return wait_for_login(session, timeout=timeout)
