"""An experiment that records how Roblox treats a brand-new session over time.

It logs in through the temporary browser, then calls the "who am I" endpoint at several
moments (browser open, after a pause, after the browser is closed, after another pause)
and prints a timeline of HTTP status codes and whether Roblox sent a replacement cookie.

Only statuses and 8-character SHA-256 fingerprints are printed, never cookie values, so
the output is safe to paste into a bug report.
"""

from __future__ import annotations

import contextlib
import hashlib
import time
from collections.abc import Callable
from typing import Protocol

from altdock.auth.capture import DEFAULT_TIMEOUT, LoginSession, extract_session_cookie
from altdock.auth.roblox_api import (
    Fetcher,
    build_authenticated_user_request,
    default_fetch,
    parse_cookie_update,
    set_cookies_of,
)
from altdock.errors import AltDockError, LoginCancelled, LoginTimeout, RobloxApiError
from altdock.security.secret import Secret


class DiagnosableSession(LoginSession, Protocol):
    def close(self) -> None: ...


def fingerprint(value: str) -> str:
    """A short, non-reversible tag that lets two cookie values be compared safely."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


def run_diagnosis(
    session: DiagnosableSession,
    *,
    fetch: Fetcher = default_fetch,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    emit: Callable[[str], None] = print,
    timeout: float = DEFAULT_TIMEOUT,
    waits: tuple[float, float] = (20.0, 30.0),
) -> None:
    """Run the experiment against an already-started browser session."""
    start = clock()

    def stamp() -> str:
        return f"[{clock() - start:6.1f}s]"

    # 1. Wait for the cookie to appear, without calling Roblox yet.
    original: Secret | None = None
    while original is None:
        if not session.is_alive():
            raise LoginCancelled("The browser was closed before the login finished.")
        with contextlib.suppress(AltDockError):
            original = extract_session_cookie(session.cookies())
        if original is None:
            if clock() - start >= timeout:
                raise LoginTimeout("No login was completed in time.")
            sleep(1.0)
    emit(f"{stamp()} session cookie appeared in the browser (fp {fingerprint(original.reveal())})")

    newest = original  # newest value known to altdock (grows via Set-Cookie)
    browser_now = original  # what the browser currently holds, when we can still ask

    def probe(label: str, cookie: Secret) -> None:
        nonlocal newest
        try:
            url, headers = build_authenticated_user_request(cookie)
            result = fetch(url, headers)
        except RobloxApiError as exc:
            emit(f"{stamp()}   {label}: request failed ({exc})")
            return
        status = result[0]
        update = parse_cookie_update(set_cookies_of(result))
        if update is None:
            note = "no Set-Cookie"
        elif update.reveal() == cookie.reveal():
            note = "Set-Cookie re-sent the same value"
        else:
            note = f"Set-Cookie sent a NEW value (fp {fingerprint(update.reveal())})"
            newest = update
        emit(f"{stamp()}   {label}: HTTP {status}, {note}")

    def probe_known(when: str) -> None:
        emit(f"{stamp()} {when}")
        candidates: dict[str, tuple[str, Secret]] = {}
        for label, cookie in (
            ("original cookie", original),
            ("newest from Set-Cookie", newest),
            ("browser's current cookie", browser_now),
        ):
            assert cookie is not None  # noqa: S101
            candidates.setdefault(fingerprint(cookie.reveal()), (label, cookie))
        for fp, (label, cookie) in candidates.items():
            probe(f"{label} (fp {fp})", cookie)

    # 2. With the browser still open.
    probe_known("browser open: first checks")
    with contextlib.suppress(AltDockError):
        current = extract_session_cookie(session.cookies())
        if current is not None:
            browser_now = current
            same = current.reveal() == original.reveal()
            emit(
                f"{stamp()} browser's cookie is now fp {fingerprint(current.reveal())} "
                f"({'unchanged' if same else 'CHANGED since login'})"
            )
    emit(f"{stamp()} waiting {waits[0]:.0f}s with the browser still open...")
    sleep(waits[0])
    probe_known(f"browser open, {waits[0]:.0f}s later")

    # 3. After closing the browser.
    session.close()
    emit(f"{stamp()} browser closed and its temporary profile deleted")
    probe_known("right after closing the browser")
    emit(f"{stamp()} waiting {waits[1]:.0f}s...")
    sleep(waits[1])
    probe_known(f"{waits[1]:.0f}s after closing the browser")
    emit(f"{stamp()} done")
