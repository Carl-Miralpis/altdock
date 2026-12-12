"""Small use-cases that combine several repositories."""

from __future__ import annotations

import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace

from altdock.auth.capture import CapturedLogin
from altdock.auth.roblox_api import JsonPoster, Poster, default_post, default_post_json
from altdock.auth.sharelinks import resolve_share_link
from altdock.auth.tickets import request_auth_ticket
from altdock.errors import (
    AltDockError,
    InvalidSessionError,
    LaunchError,
    MultiInstanceBlockedError,
    ValidationError,
)
from altdock.launcher import Launcher, WindowsLauncher, build_launch_uri
from altdock.models import Account
from altdock.monitor import ClientMonitor
from altdock.multi_instance import MultiInstanceController
from altdock.processes import wait_for_new_pid
from altdock.servers import PrivateServer, ServerTarget, ShareLink
from altdock.storage.accounts import AccountRepository


def save_login(
    accounts: AccountRepository, login: CapturedLogin, *, group_id: int | None = None
) -> tuple[Account, bool]:
    """Store a captured login. Returns ``(account, created)``.

    An existing account is matched by Roblox user id first (so a renamed account is not
    duplicated), then by username. Matching accounts just get a fresh session cookie.
    """
    user = login.user
    existing = accounts.find_by_roblox_user_id(user.id) or accounts.find_by_username(user.name)
    if existing is None:
        account = accounts.add(
            user.name,
            cookie=login.cookie.reveal(),
            display_name=user.display_name,
            roblox_user_id=user.id,
            group_id=group_id,
        )
        return account, True
    accounts.set_cookie(existing.id, login.cookie.reveal())
    account = accounts.update(existing.id, display_name=user.display_name, roblox_user_id=user.id)
    return account, False


@dataclass(frozen=True, slots=True)
class LaunchOutcome:
    account: Account
    place_id: int
    started: bool  # False when only a ticket was requested
    session_refreshed: bool  # True if Roblox rotated the cookie and the new one was stored


def resolve_private_server(
    accounts: AccountRepository,
    account_id: int,
    link: PrivateServer | ShareLink,
    *,
    post_json: JsonPoster = default_post_json,
) -> PrivateServer:
    """The private server to join. A share link is resolved with this account's session."""
    if isinstance(link, PrivateServer):
        return link
    account = accounts.get(account_id)
    cookie = accounts.get_cookie(account_id)
    if cookie is None:
        raise ValidationError(
            f"{account.username} has no stored session. Log in with Add account... in altdock."
        )
    resolved = resolve_share_link(cookie, link.code, post=post_json)
    if resolved.rotated:
        accounts.set_cookie(account_id, resolved.cookie.reveal())
    return PrivateServer(resolved.link_code, resolved.place_id)


def launch_account(
    accounts: AccountRepository,
    account_id: int,
    place_id: int,
    *,
    post: Poster = default_post,
    launcher: Launcher | None = None,
    ticket_only: bool = False,
    now: Callable[[], float] = time.time,
    server: ServerTarget | None = None,
    channel: str = "",
) -> LaunchOutcome:
    """Start Roblox for one account in ``place_id``.

    With ``ticket_only`` the launch ticket is requested (proving the login flow works) but
    Roblox is not started.
    """
    account = accounts.get(account_id)
    cookie = accounts.get_cookie(account_id)
    if cookie is None:
        raise ValidationError(
            f"{account.username} has no stored session. Log in with Add account... in altdock."
        )
    result = request_auth_ticket(cookie, post=post)
    if result.rotated:
        accounts.set_cookie(account_id, result.cookie.reveal())
    if ticket_only:
        return LaunchOutcome(account, place_id, started=False, session_refreshed=result.rotated)
    uri = build_launch_uri(result.ticket, place_id, now=now, server=server, channel=channel)
    (launcher or WindowsLauncher()).launch(uri)
    return LaunchOutcome(account, place_id, started=True, session_refreshed=result.rotated)


@dataclass(frozen=True, slots=True)
class BatchLaunchResult:
    account_id: int
    username: str | None
    pid: int | None = None
    error: str | None = None
    exited_after: float | None = None  # seconds into the batch when this client stopped running
    closed: bool = False  # altdock closed this client on purpose when it stopped

    @property
    def ok(self) -> bool:
        """The client was started (it may have stopped running again; see ``exited_after``)."""
        return self.error is None and self.pid is not None


_BLOCKED = (
    "Another Roblox client already owns Roblox's singleton lock, so extra clients can't start. "
    "Close every Roblox window once (also check the system tray), then run this again."
)


def _pause(seconds: float, sleep: Callable[[float], None], monitor: ClientMonitor) -> None:
    """Sleep in one-second steps, noting any launched client that stops running meanwhile."""
    remaining = seconds
    while remaining > 0:
        step = min(1.0, remaining)
        sleep(step)
        remaining -= step
        monitor.check()


def launch_batch(
    accounts: AccountRepository,
    account_ids: Sequence[int],
    place_id: int,
    *,
    multi: MultiInstanceController,
    list_pids: Callable[[], set[int]],
    post: Poster = default_post,
    launcher: Launcher | None = None,
    delay: float = 5.0,
    settle: float = 10.0,
    start_timeout: float = 60.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    emit: Callable[[str], None] = lambda _line: None,
    hold: Callable[[ClientMonitor], None] | None = None,
    close: Callable[[Collection[int]], None] | None = None,
    channel: str = "",
) -> list[BatchLaunchResult]:
    """Launch several accounts one after another, each in its own Roblox client.

    Multi-instance stays active for the whole batch. Afterwards it is held for a short
    ``settle`` period, or, if ``hold`` is given, until that function returns (for example
    until the user presses Ctrl+C). Each account is matched to its client by comparing the
    running Roblox PIDs before and after, and every launched client is watched so that one
    that stops running is reported with a timestamp. A failure for one account (expired
    session, Roblox not starting) doesn't stop the others.
    """
    launcher = launcher or WindowsLauncher()
    status = multi.enable()
    try:
        if status.error:
            raise LaunchError(f"Multi-instance could not start: {status.error}")
        if not status.owned:
            raise MultiInstanceBlockedError(_BLOCKED)
        existing = " (the objects already existed)" if status.adopted_existing else ""
        emit(f"Multi-instance active, holding: {', '.join(status.held) or 'nothing'}{existing}.")

        monitor = ClientMonitor(list_pids, emit=emit, clock=clock)
        results: list[BatchLaunchResult] = []
        for index, account_id in enumerate(account_ids):
            if index > 0 and delay > 0:
                emit(f"Waiting {delay:g}s before the next launch...")
                _pause(delay, sleep, monitor)
            results.append(
                _launch_one(
                    accounts,
                    account_id,
                    place_id,
                    list_pids=list_pids,
                    post=post,
                    launcher=launcher,
                    start_timeout=start_timeout,
                    sleep=sleep,
                    clock=clock,
                    emit=emit,
                    monitor=monitor,
                    channel=channel,
                )
            )
        if hold is not None:
            if monitor.tracked:
                hold(monitor)
                monitor.check()
                still_open = [p for p in monitor.tracked if p not in monitor.exited]
                if close is not None and still_open:
                    # Close our clients while we still hold the lock: a clean, predictable stop,
                    # instead of Roblox choosing which extra clients to close once it is released.
                    emit("Closing the Roblox clients altdock started...")
                    close(still_open)
                    monitor.mark_closed(still_open)
        elif settle > 0 and any(r.ok for r in results):
            emit(f"Keeping multi-instance active {settle:g}s while Roblox finishes starting...")
            _pause(settle, sleep, monitor)
        monitor.check()
        return [
            replace(r, exited_after=monitor.exited.get(r.pid), closed=r.pid in monitor.closed)
            if r.pid is not None
            else r
            for r in results
        ]
    finally:
        multi.disable()


def _launch_one(
    accounts: AccountRepository,
    account_id: int,
    place_id: int,
    *,
    list_pids: Callable[[], set[int]],
    post: Poster,
    launcher: Launcher,
    start_timeout: float,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    emit: Callable[[str], None],
    monitor: ClientMonitor,
    channel: str = "",
) -> BatchLaunchResult:
    username: str | None = None
    try:
        username = accounts.get(account_id).username
        emit(f"Launching {username} (id {account_id})...")
        before = list_pids()
        launch_account(
            accounts, account_id, place_id, post=post, launcher=launcher, channel=channel
        )
        pid = wait_for_new_pid(
            before, list_pids=list_pids, timeout=start_timeout, sleep=sleep, clock=clock
        )
        if pid is None:
            return BatchLaunchResult(
                account_id, username, error=f"Roblox did not start within {start_timeout:g}s."
            )
        monitor.track(pid, username)
        monitor.check()
        return BatchLaunchResult(account_id, username, pid=pid)
    except InvalidSessionError:
        return BatchLaunchResult(
            account_id, username, error="session expired; log in again with Add account..."
        )
    except AltDockError as exc:
        return BatchLaunchResult(account_id, username, error=str(exc))
