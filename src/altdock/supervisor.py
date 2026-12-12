"""Keep a set of Roblox clients running: launch them, notice when one exits, relaunch it.

The supervisor holds multi-instance for its whole lifetime (Roblox closes extra clients
the moment nothing holds the singleton lock), so it is meant to run as long as the clients
should stay open. Each tick takes one cheap process snapshot; it never polls Roblox itself.

Relaunching is deliberately conservative: exponential backoff, a cap on restarts inside a
time window, one launch at a time with a minimum gap, and no retries for an account whose
session has expired (that needs a fresh login, not another attempt).

Roblox updates are handled first, never in parallel. A launch is blocking: when Roblox has to
install a new version, altdock waits for that installer (as long as it is making progress),
lets it finish, and only then launches the next account. So the first account is the one that
updates Roblox, and every other account starts on the new version, not on top of the installer.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from altdock.auth.roblox_api import Poster, default_post
from altdock.disconnects import classify_disconnect
from altdock.errors import (
    AltDockError,
    InvalidSessionError,
    LaunchError,
    MultiInstanceBlockedError,
)
from altdock.keepalive import KeepAlivePolicy, KeepAliveScheduler
from altdock.launcher import DirectControl, Launcher, WindowsLauncher
from altdock.multi_instance import MultiInstanceController
from altdock.roblox_logs import LogEvent, LogSource, LogTailer
from altdock.servers import PrivateServer, ServerTarget
from altdock.services import launch_account
from altdock.storage.accounts import AccountRepository
from altdock.windows import InputBackend

PENDING = "pending"
RUNNING = "running"
TELEPORT_CODES = frozenset({285})  # "the teleport target could not be reached"
RESTARTING = "restarting"
FAILED = "failed"  # gave up after too many restarts
EXPIRED = "expired"  # session expired: needs a fresh login
STOPPED = "stopped"  # exited and relaunching is turned off
CLOSED = "closed"  # altdock closed it on purpose when it stopped
ACTIVE = (PENDING, RUNNING, RESTARTING)
SWITCHED = "Roblox switched versions"  # why a client was closed by a Roblox version switch


@dataclass(frozen=True, slots=True)
class RestartPolicy:
    enabled: bool = True
    max_restarts: int = 5  # allowed within ``window`` before giving up
    window: float = 1800.0
    backoff: tuple[float, ...] = (5.0, 10.0, 20.0, 40.0, 80.0, 160.0, 300.0)  # as Astro: 5s, x2
    # When Roblox closes several clients at once it is almost always updating, not crashing:
    mass_exit_cooldown: float = 30.0  # wait this long (these exits are not counted as restarts)
    mass_exit_pause: float = 300.0  # ...and this long if it keeps happening
    mass_exit_limit: int = 3  # this many such events...
    mass_exit_window: float = 600.0  # ...within this many seconds count as "keeps happening"
    # A Roblox installer that has made no progress for this long is stuck (usually an error
    # window waiting for a click): close it. Without a progress measure, any installer open this
    # long counts as stuck.
    installer_wait: float = 240.0
    # A teleport disconnects the client from the old server, and then it joins the new one by
    # itself. Closing it at the disconnect kills healthy teleports, so wait to see if it rejoins.
    teleport_grace: float = 90.0  # after the game started a teleport
    disconnect_grace: float = 45.0  # a teleport-style disconnect (285) with no teleport line seen
    update_timeout: float = 1200.0  # ...and no update, even a slow one, is waited for longer
    update_confirm: float = 10.0  # an installer seen this long is an update, not a normal launch
    settle: float = 8.0  # after an update, wait until the installer has been gone this long
    progress_interval: float = 15.0  # how often to check whether an install is progressing
    # Some launches make Roblox switch to another build a few seconds *after* the client started
    # (and close every client). Watch for that this long after each launch; an installer must be
    # visible this long to count.
    post_start_watch: float = 20.0
    trigger_confirm: float = 3.0
    # This many version switches in a row, with no client starting on a current build between
    # them, means something outside altdock is fighting over the install: stop launching.
    max_switch_streak: int = 8
    relaunch_wait: float = 20.0  # how long to wait for Roblox to restart the account itself
    # A client's Roblox log can appear a minute after it starts when many are open; look this long.
    log_wait: float = 120.0
    min_launch_gap: float = 5.0  # seconds between any two launches
    stable_after: float = 600.0  # a client that ran this long gets a clean slate


@dataclass(frozen=True, slots=True)
class ServerPolicy:
    """Which server a (re)launch should join."""

    mode: str = "any"  # "any", "same" (rejoin where it was) or "private"
    private: PrivateServer | None = None
    change_after: int = 2  # same-server attempts before taking a new server


@dataclass(slots=True)
class ClientState:
    account_id: int
    username: str | None = None
    status: str = PENDING
    pid: int | None = None
    started_at: float | None = None
    next_attempt: float = 0.0
    restart_times: list[float] = field(default_factory=list)
    attempts: int = 0  # consecutive unsuccessful starts, drives the backoff
    total_restarts: int = 0
    error: str | None = None
    log_before: frozenset[str] = frozenset()
    last_join: tuple[int, str] | None = None  # (place id, server job id) it last joined
    same_attempts: int = 0  # consecutive tries to rejoin that same server
    prefer_new_server: bool = False  # the last drop suggests that server is gone
    launch_wall: datetime | None = None
    tailer: LogTailer | None = None
    log_deadline: float = 0.0
    log_warned: bool = False
    teleport_at: float | None = None  # when the game last started a teleport for this client
    # a teleport-style disconnect we are waiting on: (code, log context, give up at)
    pending_disconnect: tuple[int, tuple[str, ...], float] | None = None
    switch_triggers: int = 0  # launches of this account that made Roblox switch builds
    launch_pids: frozenset[int] = frozenset()  # Roblox clients that existed before the launch
    direct: bool = False  # this client was started from the production folder directly

    @property
    def label(self) -> str:
        return self.username or f"id {self.account_id}"


class Supervisor:
    def __init__(
        self,
        accounts: AccountRepository,
        account_ids: Sequence[int],
        place_id: int,
        *,
        multi: MultiInstanceController,
        list_pids: Callable[[], set[int]],
        post: Poster = default_post,
        launcher: Launcher | None = None,
        policy: RestartPolicy = RestartPolicy(),  # noqa: B008 - frozen, safe as a default
        tick: float = 2.0,
        start_timeout: float = 60.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        emit: Callable[[str], None] = lambda _line: None,
        close: Callable[[Collection[int]], None] | None = None,
        close_on_stop: bool = True,
        keepalive: KeepAlivePolicy | None = None,
        input_backend: InputBackend | None = None,
        logs: LogSource | None = None,
        ignore_codes: frozenset[int] = frozenset(),
        log_interval: float = 5.0,
        rng: Callable[[], float] = random.random,  # noqa: S311 - timing jitter only
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        online: Callable[[], bool] = lambda: True,
        server: ServerPolicy = ServerPolicy(),  # noqa: B008 - frozen, safe as a default
        notify: Callable[[str, str], None] = lambda kind, text: None,
        updating: Callable[[], bool] | None = None,
        close_installer: Callable[[], list[int]] | None = None,
        progress: Callable[[], object] | None = None,
        after_update: Callable[[], None] | None = None,
        prepare: Callable[[], list[str]] | None = None,
        channel: str = "",
        handler: Callable[[], str | None] | None = None,
        direct: DirectControl | None = None,
    ) -> None:
        self._notify = notify
        self._channel = channel  # Roblox release channel every launch asks for ("" = unspecified)
        self._watch_switches = updating is not None  # can only watch if we can see installers
        self._updating: Callable[[], bool] = updating or (lambda: False)
        self._close_installer = close_installer
        self._progress = progress  # a fingerprint that changes while an install is progressing
        self._after_update = after_update  # runs once an update is installed, before more launches
        self._prepare = prepare  # runs once before the first launch (old-version clean-up)
        self._should_stop: Callable[[], bool] = lambda: False
        self._strays_reported: set[int] = set()
        self._handler = handler  # which version folder Windows starts Roblox from
        self._handler_seen: str | None = None
        self._switch_streak = 0
        self._halted = False
        self._direct = direct  # starts the launcher of the right build, bypassing Windows' link
        self._direct_failures = 0
        self._direct_announced: str | None = None
        self._direct_reason_said: str | None = None
        self._production: str | None = None  # folder of the pinned channel's build, from logs
        self._held = False
        self._update_since: float | None = None
        self._progress_seen: object = None
        self._progress_changed_at = 0.0
        self._progress_checked_at = float("-inf")
        self._update_ignored_until = 0.0
        self._mass_exits: list[float] = []
        self._offline_since: float | None = None
        self._server = server
        self._wall = wall_clock
        self._online = online
        self._was_offline = False
        self._close = close
        self._close_on_stop = close_on_stop
        self._ka_policy = keepalive
        self._input = input_backend
        self._keepalive = (
            KeepAliveScheduler(keepalive, rng=rng) if keepalive and input_backend else None
        )
        self._logs = logs
        self._ignore_codes = ignore_codes
        self._log_interval = log_interval
        self._last_log_poll = float("-inf")
        self._accounts = accounts
        self._place_id = place_id
        self._multi = multi
        self._list_pids = list_pids
        self._post = post
        self._launcher = launcher or WindowsLauncher()
        self._policy = policy
        self._tick_seconds = tick
        self._start_timeout = start_timeout
        self._sleep = sleep
        self._clock = clock
        self._emit_line = emit
        self._start = clock()
        self._last_launch = float("-inf")
        self.states: dict[int, ClientState] = {i: ClientState(i) for i in account_ids}

    # -- public ------------------------------------------------------------

    def run(self, should_stop: Callable[[], bool] = lambda: False) -> list[ClientState]:
        """Launch everything, then supervise until stopped or nothing is left to supervise."""
        self._should_stop = should_stop
        status = self._multi.enable()
        try:
            if status.error:
                raise LaunchError(f"Multi-instance could not start: {status.error}")
            if not status.owned:
                raise MultiInstanceBlockedError(
                    "Another Roblox client already owns Roblox's singleton lock, so extra "
                    "clients can't start. Close every Roblox window once (also check the "
                    "system tray), then run this again."
                )
            held = ", ".join(status.held) or "nothing"
            self._say(f"Multi-instance active, holding: {held}.")
            try:
                self._report_direct()
                self._prepare_for_launch()
                self._launch_all()
                while not should_stop() and self._active():
                    self._sleep(self._tick_seconds)
                    self._tick()
                if not self._active():
                    self._say("Nothing left to supervise.")
            except KeyboardInterrupt:
                self._say("Stopping...")
            self._close_clients()
        finally:
            self._multi.disable()
        return list(self.states.values())

    # -- internals ---------------------------------------------------------

    def _close_clients(self) -> None:
        """On the way out, close every client we started while we still hold the lock."""
        running = [s for s in self.states.values() if s.status == RUNNING and s.pid is not None]
        if self._close is None or not self._close_on_stop or not running:
            return
        self._say("Closing the Roblox clients altdock started...")
        try:
            self._close([s.pid for s in running if s.pid is not None])
        except KeyboardInterrupt:
            self._say("Interrupted while closing; releasing the lock now.")
            return
        for state in running:
            state.status = CLOSED

    def _say(self, line: str) -> None:
        self._emit_line(f"[+{self._clock() - self._start:.0f}s] {line}")

    def _active(self) -> bool:
        return any(s.status in ACTIVE for s in self.states.values())

    def _prepare_for_launch(self) -> None:
        """Tidy up before the first launch (remove old Roblox versions nothing is using)."""
        if self._prepare is None:
            return
        try:
            removed = self._prepare()
        except (AltDockError, OSError) as exc:
            self._say(f"Could not remove old Roblox versions: {exc}")
            return
        if removed:
            self._say(
                f"Removed {len(removed)} old Roblox version folder(s) that nothing was using."
            )

    def _launch_all(self) -> None:
        queue = list(self.states.values())
        first = True
        while queue:
            if self._should_stop() or self._halted:
                return
            state = queue.pop(0)
            if not first:
                self._wait_for_launch_gap()
            first = False
            self._launch(state)  # blocks through a Roblox update, so the rest start on top of it
            # A version switch closes clients: bring those back before starting new accounts,
            # the account that caused it last.
            back = sorted(
                (
                    s
                    for s in self.states.values()
                    if s.status == RESTARTING and s.error == SWITCHED and s not in queue
                ),
                key=lambda s: s.next_attempt,
            )
            queue = back + queue
        self._report_untracked()

    def _report_untracked(self) -> None:
        """Say so when Roblox windows are open that altdock is not tracking (a leftover from a
        version switch, or one started by hand). They are not tiled, kept alive or closed."""
        tracked = {s.pid for s in self.states.values() if s.pid is not None}
        stray = sorted(p for p in self._list_pids() - tracked if p not in self._strays_reported)
        if stray:
            self._strays_reported.update(stray)
            self._say(
                f"{len(stray)} Roblox window(s) are open that altdock is not tracking "
                f"(pid {', '.join(str(p) for p in stray)}). A black or unresponsive window is "
                "usually one of these: close it by hand. altdock does not tile or close them."
            )

    def _wait_for_launch_gap(self) -> None:
        gap = self._policy.min_launch_gap - (self._clock() - self._last_launch)
        if gap > 0:
            self._sleep(gap)

    def _launch(self, state: ClientState) -> None:
        """Start one client. On failure, schedule a retry or give up."""
        if not self._online():
            self._wait_for_internet(state)  # an outage is not the client's fault: don't count it
            return
        if self._installer_busy(state):
            return
        if self._hold_for_handler(state):
            return
        if self._was_offline:
            self._was_offline = False
            self._say("Internet connection is back.")
            if self._offline_since is not None:
                minutes = (self._clock() - self._offline_since) / 60
                if minutes >= 3:  # a long outage is worth knowing about; a blip is not
                    down = f"The internet was down for {minutes:.0f} min. Relaunching clients."
                    self._notify("internet", down)
            self._offline_since = None
        try:
            state.username = self._accounts.get(state.account_id).username
            self._say(f"Launching {state.label}...")
            target = self._choose_server(state)
            before = self._list_pids()
            state.launch_pids = frozenset(before)
            self._note_handler()
            state.direct = bool(self._direct is not None and self._direct.active)
            state.log_before = self._logs.snapshot() if self._logs else frozenset()
            state.launch_wall = self._wall()
            launch_account(
                self._accounts,
                state.account_id,
                self._place_id,
                post=self._post,
                launcher=self._launcher,
                server=target,
                channel=self._channel,
            )
            self._last_launch = self._clock()
            pid, updated, why = self._wait_for_client(before)
        except InvalidSessionError:
            state.status, state.pid = EXPIRED, None
            state.error = "session expired; log in again with Add account..."
            self._say(f"{state.label}: session expired. Log in again with Add account...")
            self._notify(
                "expired", f"{state.label}'s Roblox session expired. Log in to it again in altdock."
            )
            return
        except AltDockError as exc:
            self._retry_or_fail(state, str(exc))
            return
        if pid is None:
            if self._should_stop():
                return  # being stopped: not a failed launch
            timeout_reason = f"Roblox did not start within {self._start_timeout:g}s"
            self._retry_or_fail(state, why or timeout_reason)
            return
        state.status, state.pid, state.error = RUNNING, pid, None
        state.started_at = self._clock()
        state.tailer, state.log_warned = None, False
        state.teleport_at, state.pending_disconnect = None, None
        state.log_deadline = state.started_at + self._policy.log_wait
        if self._keepalive is not None:
            self._keepalive.register(state.account_id, state.started_at)
        self._say(f"{state.label}: running (pid {pid}).")
        self._last_launch = self._clock()
        if updated:
            self._finish_update(state)
        elif self._watch_switches:
            self._watch_for_switch(state)

    def _wait_for_client(self, before: Collection[int]) -> tuple[int | None, bool, str | None]:
        """Wait for the Roblox client this launch starts.

        Returns ``(pid, an update ran, why it failed)``; the reason is ``None`` for a plain
        timeout (the caller words that one) and for a stop request.

        Without an installer this is the usual ``start_timeout``. While Roblox's installer is
        running (a new version is being installed) the wait is extended instead of failing,
        for as long as the installer keeps making progress. A stuck one is closed.
        """
        known = set(before)
        policy = self._policy
        deadline = self._clock() + self._start_timeout
        update_seen = False
        while True:
            new = self._list_pids() - known
            if new:
                return min(new), update_seen, None
            now = self._clock()
            if self._should_stop():
                return None, update_seen, None
            busy = self._updating()
            if busy:
                since = self._update_since
                if since is None:
                    self._begin_update_tracking(now)
                    since = now
                if not update_seen and now - since >= policy.update_confirm:
                    update_seen = True  # a normal launch's helper is gone in seconds, this is not
                    self._say(
                        "Roblox is updating to the latest version. Waiting for it to finish "
                        "before launching anything else."
                    )
                deadline = max(deadline, now + self._start_timeout)  # installing is not failing
                if self._update_stuck(now):
                    self._handle_stuck_installer(now)
                    return None, update_seen, "Roblox's installer got stuck"
            else:
                self._update_since = None
            if now >= deadline:
                return None, update_seen, None
            self._sleep(1.0 if busy else 0.5)

    def _settle_after_update(self) -> None:
        """Let the installer finish (its helper processes gone for a moment) and refresh anything
        that lives in the new version folder."""
        policy = self._policy
        begun = self._clock()
        quiet_since: float | None = None
        while not self._should_stop():
            now = self._clock()
            if self._updating():
                quiet_since = None
            else:
                quiet_since = now if quiet_since is None else quiet_since
                if now - quiet_since >= policy.settle:
                    break
            if now - begun >= 60.0:
                break
            self._sleep(1.0)
        if self._after_update is not None:
            try:
                self._after_update()
            except (AltDockError, OSError) as exc:
                self._say(f"Could not refresh settings for the new Roblox version: {exc}")

    def _finish_update(self, first: ClientState) -> None:
        """The new version is installed and its first client is up: settle, then carry on."""
        self._log_verdict(first)
        self._settle_after_update()
        waiting = [
            s for s in self.states.values() if s is not first and s.status in (PENDING, RESTARTING)
        ]
        if waiting:
            self._say(
                f"Roblox is up to date. Starting the other {len(waiting)} account(s) on the "
                "new version."
            )
        else:
            self._say("Roblox is up to date.")

    def _log_verdict(self, state: ClientState) -> bool | None:
        """Find this client's Roblox log (once) and ask it: is this client already on the build
        its channel wants? ``False`` means Roblox is about to switch versions."""
        if self._logs is None:
            return None
        if state.tailer is None:
            state.tailer = self._logs.claim(state.log_before, state.launch_wall)
            if state.tailer is not None:
                self._say(f"{state.label}: watching {state.tailer.path.name}")
        check = getattr(state.tailer, "is_current", None)
        verdict = check() if check is not None else None
        if verdict is not None:
            self._learn_target(state)
        return verdict

    def _report_direct(self) -> None:
        """Say why clients are not being started from the production folder (once per reason):
        otherwise a Windows link that points at the wrong build just looks like a Roblox bug."""
        if self._direct is None:
            return
        why = self._direct.why_inactive()
        if why is not None and why != self._direct_reason_said:
            self._direct_reason_said = why
            self._say(f"Not starting Roblox from its production folder: {why}.")

    def _hold_for_handler(self, state: ClientState) -> bool:
        """Hold a launch while Windows' Roblox link points at the wrong build.

        If the link points at a build other than the one the pinned channel wants and clients
        cannot be started from the right folder directly, a new client starts on the wrong build
        and Roblox's updater closes every other client to fix it. With other clients running it
        is better to wait than to lose them; with none running, launching is harmless (the
        switch only affects that account, and it puts the link right again).
        """
        if self._handler is None or not self._channel or self._production is None:
            return False
        if self._direct is not None and self._direct.active:
            return False
        folder = self._handler()
        if folder is None or folder == self._production:
            if self._held:
                self._held = False
                self._say("Windows' Roblox link is on the right build again. Launching resumes.")
            return False
        running = [s for s in self.states.values() if s is not state and s.status == RUNNING]
        if not running:
            return False
        state.status, state.error = RESTARTING, "waiting: Windows' Roblox link is on another build"
        state.next_attempt = self._clock() + 15.0
        if not self._held:
            self._held = True
            self._say(
                f"Windows' Roblox link now points at {folder}, not {self._production}. Starting "
                f"another account that way would make Roblox switch versions and close the "
                f"{len(running)} running client(s), so the remaining launches are on hold."
            )
            self._notify(
                "update",
                f"Windows' Roblox link points at another Roblox build. altdock is keeping your "
                f"{len(running)} running client(s) and holding the rest, rather than letting "
                "Roblox close them. Start the run again to retry.",
            )
        return True

    def _learn_target(self, state: ClientState) -> None:
        """Remember which folder holds the build the pinned channel wants (production), as
        named in a client's own log, so later clients can be started from it directly."""
        if not self._channel:
            return
        folder = getattr(state.tailer, "wanted_folder", lambda: None)()
        if folder:
            self._production = folder
        if self._direct is not None and folder and folder != self._direct_announced:
            self._direct_announced = folder
            self._direct.set_target(folder)
            if self._direct.active:
                self._say(
                    f"Roblox's {self._channel} build is {folder}. Starting clients from it "
                    "directly from now on, so Windows' own link cannot start the wrong build."
                )
            else:
                self._report_direct()

    def _note_handler(self) -> None:
        """Say which version folder Windows starts Roblox from, when that changes: if it is not
        the build the account's channel wants, Roblox has to switch after starting."""
        if self._handler is None:
            return
        folder = self._handler()
        if folder != self._handler_seen:
            self._handler_seen = folder
            self._say(f"Windows starts Roblox from {folder or 'an unknown folder'}.")

    def _direct_missed(self, state: ClientState) -> None:
        """A client started from the production folder still ran the wrong build: starting
        directly is not helping here, so go back to Windows' own link after a second miss."""
        if self._direct is None or not state.direct:
            return
        self._direct_failures += 1
        if self._direct_failures >= 2:
            self._direct.disable()
            self._say(
                "Starting clients from Roblox's production folder did not give the right build "
                "(twice), so altdock is going back to Windows' own Roblox link."
            )

    def _watch_for_switch(self, trigger: ClientState) -> None:
        """Some launches make Roblox switch builds a few seconds *after* the client started: its
        installer appears, then every client is closed. The client's own log says right away
        whether that is coming (its build differs from what its channel wants), so a client that
        is already current is let through at once; otherwise watch for the installer.
        """
        policy = self._policy
        begun = self._clock()
        seen_since: float | None = None
        warned = False
        while not self._should_stop() and not self._halted:
            now = self._clock()
            verdict = self._log_verdict(trigger)
            if verdict is True:
                self._switch_streak = 0  # a client started on a current build: Roblox has settled
                return
            if verdict is False and not warned:
                warned = True
                self._direct_missed(trigger)
                wanted = getattr(trigger.tailer, "version_response", lambda: None)()
                running = getattr(trigger.tailer, "build", "?")
                self._say(
                    f"{trigger.label}: this client runs Roblox {running} but its channel wants "
                    f"{wanted}, so Roblox is about to switch versions."
                )
            if self._updating():
                seen_since = now if seen_since is None else seen_since
                if now - seen_since >= policy.trigger_confirm:
                    if not self._handle_switch(trigger):
                        return
                    # Roblox restarted the account itself and we kept that client: check it too.
                    begun, seen_since, warned = self._clock(), None, False
                    continue
            else:
                seen_since = None
            limit = policy.post_start_watch
            if verdict is None and trigger.tailer is not None:
                limit = min(limit, 8.0)  # its log exists but says nothing about versions
            if now - begun >= limit:
                return
            self._sleep(0.5)

    def _say_version_clues(self, state: ClientState) -> None:
        """Show what the client that caused a switch wrote about versions: the evidence for *why*
        it wanted a different build (for example the game server running another version)."""
        if self._logs is None:
            return
        tailer = state.tailer or self._logs.claim(state.log_before, state.launch_wall)
        if tailer is None:
            self._say(f"{state.label}: no Roblox log file found to explain the switch.")
            return
        build = tailer.path.name.split("_")[0]
        self._say(f"{state.label}: that client was Roblox build {build} ({tailer.path.name}).")
        for line in tailer.version_clues():
            self._say(f"{state.label}: log: {line}")

    def _handle_switch(self, trigger: ClientState) -> bool:
        """Roblox's installer started right after ``trigger`` launched: wait for it, then see
        which clients it closed. Returns ``True`` when Roblox restarted ``trigger`` on the new
        version by itself and that client was kept.

        Roblox's updater restarts the account that started the update, with the original launch
        link. Launching that account again would put the same account in the server twice, and
        Roblox kicks one of them, so the restarted client is kept instead. The other clients the
        installer closed are relaunched one at a time, without counting them as crashes.
        """
        while self._updating() and not self._should_stop():
            now = self._clock()
            if self._update_since is None:
                self._begin_update_tracking(now)
            if self._update_stuck(now):
                self._handle_stuck_installer(now)
                break
            self._sleep(1.0)
        self._update_since = None
        self._settle_after_update()
        alive = self._list_pids()
        closed = [s for s in self.states.values() if s.status == RUNNING and s.pid not in alive]
        if not closed:
            return False  # nothing was closed: that was only Roblox's launch helper
        now = self._clock()
        trigger.switch_triggers += 1
        self._switch_streak += 1
        self._say(
            f"{trigger.label}: starting this account made Roblox switch to a different version, "
            f"which closed {len(closed)} client(s). That usually means this account wants a "
            "different Roblox build than the one that was installed."
        )
        self._say_version_clues(trigger)
        for state in closed:
            state.tailer, state.pid = None, None
            if self._keepalive is not None:
                self._keepalive.unregister(state.account_id)
            state.status, state.error = RESTARTING, SWITCHED
            state.next_attempt = now + 5.0  # not a crash: no restart is counted
        others = [s for s in closed if s is not trigger]
        kept = trigger in closed and self._adopt_updater_relaunch(trigger)
        if self._switch_streak >= self._policy.max_switch_streak:
            self._halt_for_switches()
            return kept
        if trigger in closed and not kept:
            trigger.next_attempt = now + 5.0 + 5.0 * len(others)  # the odd one out goes last
        if others:
            self._say(f"Relaunching {len(others)} other client(s) one at a time.")
        return kept

    def _adopt_updater_relaunch(self, trigger: ClientState) -> bool:
        """Wait briefly for the client Roblox's updater restarts for ``trigger`` and keep it."""
        tracked = {s.pid for s in self.states.values() if s.pid is not None}
        deadline = self._clock() + self._policy.relaunch_wait
        while not self._should_stop():
            fresh = sorted(
                p for p in self._list_pids() if p not in trigger.launch_pids and p not in tracked
            )
            if fresh:
                now = self._clock()
                trigger.status, trigger.pid, trigger.error = RUNNING, fresh[0], None
                trigger.started_at, trigger.tailer = now, None
                trigger.log_deadline = now + self._policy.log_wait
                trigger.log_warned = False
                self._strays_reported.update(fresh)
                self._say(
                    f"{trigger.label}: Roblox restarted this account on the new version by itself "
                    f"(pid {fresh[0]}); keeping it instead of launching it a second time."
                )
                return True
            if self._clock() >= deadline:
                return False
            self._sleep(1.0)
        return False

    def _halt_for_switches(self) -> None:
        """Roblox keeps switching versions however often it is restarted: stop launching rather
        than closing the running clients over and over."""
        self._halted = True
        for state in self.states.values():
            if state.status in (PENDING, RESTARTING):
                state.status, state.error = STOPPED, "Roblox keeps switching versions"
        n = self._policy.max_switch_streak
        self._say(
            f"Roblox switched versions {n} times in a row without settling, so altdock stopped "
            "launching. Something else may be fighting over Roblox's install (Roblox Studio, "
            "Bloxstrap or another launcher). Close it, then start the run again."
        )
        self._notify(
            "stopped",
            f"Roblox switched versions {n} times in a row. altdock stopped launching so it "
            "does not keep closing your clients. Close other Roblox launchers and start again.",
        )

    def _mass_exit_wait(self, now: float, count: int) -> float:
        """Several clients closed in the same moment: Roblox updating (or its installer failing)
        does that. Wait before relaunching, and wait much longer if it keeps happening."""
        policy = self._policy
        self._mass_exits = [t for t in self._mass_exits if now - t < policy.mass_exit_window]
        self._mass_exits.append(now)
        if len(self._mass_exits) >= policy.mass_exit_limit:
            minutes = policy.mass_exit_window / 60
            self._say(
                f"Roblox closed {count} clients at once for the {len(self._mass_exits)}rd time in "
                f"{minutes:g} minutes. It is probably updating or its installer is failing. "
                f"Pausing {policy.mass_exit_pause / 60:g} minutes."
            )
            self._notify(
                "update",
                f"Roblox keeps closing every client ({len(self._mass_exits)} times in {minutes:g} "
                "minutes): an update or a broken installer. altdock is pausing for a few minutes.",
            )
            self._mass_exits.clear()
            return policy.mass_exit_pause
        self._say(
            f"Roblox closed {count} clients at once (usually an update). Not counting these as "
            f"restarts; waiting {policy.mass_exit_cooldown:g}s."
        )
        return policy.mass_exit_cooldown

    def _begin_update_tracking(self, now: float) -> None:
        self._update_since = now
        self._progress_seen = self._progress() if self._progress is not None else None
        self._progress_changed_at = now
        self._progress_checked_at = now

    def _update_stuck(self, now: float) -> bool:
        """Has the running installer stopped getting anywhere? (``_update_since`` must be set.)

        With a progress measure, an installer that keeps downloading or extracting is never
        called stuck (up to ``update_timeout``); one that changes nothing for ``installer_wait``
        is. Without one, any installer open for ``installer_wait`` counts as stuck.
        """
        policy = self._policy
        since = self._update_since
        if since is None:
            return False
        if now - since >= policy.update_timeout:
            return True
        if self._progress is None:
            return now - since >= policy.installer_wait
        if now - self._progress_checked_at >= policy.progress_interval:
            self._progress_checked_at = now
            fingerprint = self._progress()
            if fingerprint != self._progress_seen:
                self._progress_seen = fingerprint
                self._progress_changed_at = now
        return now - self._progress_changed_at >= policy.installer_wait

    def _handle_stuck_installer(self, now: float) -> None:
        """Close a stuck installer (if we can), say so, and let launching carry on."""
        since = self._update_since if self._update_since is not None else now
        stalled = now - (self._progress_changed_at if self._progress is not None else since)
        minutes = round(max(stalled, 0.0) / 60, 1)
        closed = self._close_installer() if self._close_installer is not None else []
        self._update_since = None
        self._update_ignored_until = now + (120.0 if closed else 600.0)
        if closed:
            self._say(
                f"Roblox's installer was stuck for {minutes:g} minutes (an error window "
                f"waiting?). Closed it ({len(closed)} process(es)); launching now."
            )
            self._notify(
                "update",
                f"Roblox's installer was stuck for {minutes:g} minutes. altdock closed it so "
                "launching can continue. If this repeats, repair or reinstall Roblox.",
            )
        else:
            self._say("Roblox's installer has been open for a long time; launching anyway.")
            self._notify(
                "update",
                "Roblox's installer has been open for a long time. Is an error window waiting "
                "for you to click OK? altdock is launching anyway.",
            )

    def _installer_busy(self, state: ClientState) -> bool:
        """True (and this launch is postponed) while Roblox's installer is running: more launches
        would only fight it over the same install. Gives up waiting if it is stuck."""
        now = self._clock()
        if now < self._update_ignored_until or not self._updating():
            self._update_since = None
            return False
        if self._update_since is None:
            self._begin_update_tracking(now)
            self._say("Roblox is installing an update. Waiting for it to finish before launching.")
        if self._update_stuck(now):
            self._handle_stuck_installer(now)
            return False
        state.status, state.error = RESTARTING, "Roblox is updating"
        state.next_attempt = now + 5.0
        return True

    def _wait_for_internet(self, state: ClientState) -> None:
        if not self._was_offline:
            self._was_offline = True
            self._offline_since = self._clock()
            self._say("No internet connection. Not relaunching until it is back.")
        state.status = RESTARTING
        state.error = "no internet connection"
        state.next_attempt = self._clock() + 10.0  # look again in 10 s, without using a restart

    def _choose_server(self, state: ClientState) -> ServerTarget | None:
        """The specific server to join, or ``None`` to let Roblox pick one."""
        policy = self._server
        if policy.mode == "private" and policy.private is not None:
            self._say(f"{state.label}: joining the private server.")
            link = policy.private
            return ServerTarget("private", link.place_id, None, link.link_code)
        if policy.mode == "same" and state.last_join is not None:
            place, job = state.last_join
            if state.prefer_new_server or state.same_attempts >= policy.change_after:
                state.last_join, state.same_attempts, state.prefer_new_server = None, 0, False
                self._say(f"{state.label}: that server is not available; joining a new one.")
                return None
            state.same_attempts += 1
            self._say(f"{state.label}: rejoining the same server ({job[:8]}).")
            return ServerTarget("job", place, job)
        return None

    def _retry_or_fail(self, state: ClientState, reason: str) -> None:
        state.teleport_at, state.pending_disconnect = None, None
        now = self._clock()
        state.pid = None
        state.error = reason
        if not self._policy.enabled:
            state.status = STOPPED
            self._say(f"{state.label}: {reason}. Relaunching is off.")
            self._notify("stopped", f"{state.label} stopped: {reason}. Relaunching is off.")
            return
        state.restart_times = [t for t in state.restart_times if now - t < self._policy.window]
        if len(state.restart_times) >= self._policy.max_restarts:
            state.status = FAILED
            self._say(
                f"{state.label}: {reason}. Giving up after {self._policy.max_restarts} "
                f"restarts in {self._policy.window / 60:g} minutes."
            )
            self._notify(
                "gave_up",
                f"{state.label} gave up after {self._policy.max_restarts} restarts "
                f"in {self._policy.window / 60:g} minutes: {reason}.",
            )
            return
        state.restart_times.append(now)
        state.attempts += 1
        state.total_restarts += 1
        backoff = self._policy.backoff
        delay = backoff[min(state.attempts - 1, len(backoff) - 1)]
        state.status = RESTARTING
        state.next_attempt = now + delay
        self._say(
            f"{state.label}: {reason}. Relaunching in {delay:g}s "
            f"(restart {len(state.restart_times)}/{self._policy.max_restarts})."
        )
        self._notify("relaunch", f"{state.label} dropped ({reason}); relaunching in {delay:g}s.")

    def _forget_old_trouble(self, state: ClientState, now: float) -> None:
        """A client that ran fine for a long time gets a clean slate, so one drop after 20 good
        minutes doesn't count as part of a crash loop (and doesn't lengthen the next delay)."""
        ran_for = now - state.started_at if state.started_at is not None else 0.0
        if ran_for >= self._policy.stable_after:
            state.restart_times.clear()
            state.attempts = 0
            state.same_attempts = 0

    def _tick(self) -> None:
        now = self._clock()
        alive = self._list_pids()
        exited = [s for s in self.states.values() if s.status == RUNNING and s.pid not in alive]
        wait = self._mass_exit_wait(now, len(exited)) if len(exited) >= 2 else None
        for state in exited:
            self._say(f"{state.label} (pid {state.pid}) is no longer running.")
            state.tailer = None
            if self._keepalive is not None:
                self._keepalive.unregister(state.account_id)
            self._forget_old_trouble(state, now)
            state.prefer_new_server = False  # no disconnect code: its server is probably fine
            if wait is not None:  # several at once: Roblox did it, so don't count it as a crash
                state.status, state.error = RESTARTING, "Roblox closed every client"
                state.next_attempt = now + wait
            else:
                self._retry_or_fail(state, "Roblox exited")
        self._watch_logs(now)
        self._keep_alive(now)
        due = [s for s in self.states.values() if s.status == RESTARTING and now >= s.next_attempt]
        if due and not self._halted and now - self._last_launch >= self._policy.min_launch_gap:
            self._launch(min(due, key=lambda s: s.next_attempt))

    def _watch_logs(self, now: float) -> None:
        """Find each client's log file, then read it for disconnects (every few seconds)."""
        if self._logs is None:
            return
        poll = now - self._last_log_poll >= self._log_interval
        if poll:
            self._last_log_poll = now
        for state in list(self.states.values()):
            if state.status != RUNNING:
                continue
            pending = state.pending_disconnect
            if pending is not None and now >= pending[2]:
                self._give_up_waiting_for_rejoin(state)
                continue
            if state.tailer is None:
                self._find_log(state, now, poll)
                continue
            if not poll:
                continue
            for event in state.tailer.poll():
                if self._on_log_event(state, event, now):
                    break

    def _find_log(self, state: ClientState, now: float, poll: bool) -> None:
        """Look for the client's log file. After the deadline keep looking (less often): giving up
        for good would leave that client unmonitored, and nobody would notice it failing."""
        late = now > state.log_deadline
        if self._logs is not None and (not late or poll):
            state.tailer = self._logs.claim(state.log_before, state.launch_wall)
            if state.tailer is not None:
                found = " (found late)" if late else ""
                self._say(f"{state.label}: watching {state.tailer.path.name}{found}")
                return
        if late and not state.log_warned:
            state.log_warned = True
            self._say(
                f"{state.label}: no Roblox log file found; disconnects won't be detected "
                "until it is found (still looking)."
            )

    def _on_log_event(self, state: ClientState, event: LogEvent, now: float) -> bool:
        """React to one log event. Returns True when this client's events should stop being read."""
        if event.kind == "teleport":
            state.teleport_at = now
            self._say(f"{state.label}: the game is teleporting this client.")
        elif event.kind == "joined":
            state.last_join = (event.place_id, event.job_id)
            if state.pending_disconnect is not None or state.teleport_at is not None:
                self._say(f"{state.label}: rejoined on its own (place {event.place_id}).")
            state.teleport_at, state.pending_disconnect = None, None
        elif event.kind == "disconnect" and event.code not in self._ignore_codes:
            grace = self._grace_for(state, event.code, now)
            if grace > 0:
                state.pending_disconnect = (event.code, event.context, now + grace)
                reason = classify_disconnect(event.code)
                self._say(
                    f"{state.label}: disconnected (reason {event.code}: {reason.label}), "
                    f"probably a teleport. Waiting up to {grace:g}s for it to rejoin on its own."
                )
                return False  # a "joined" line may follow in this same batch
            self._handle_disconnect(state, event.code, event.context)
            return True
        return False

    def _grace_for(self, state: ClientState, code: int, now: float) -> float:
        """How long to wait for a client to rejoin by itself after this disconnect (0 = act now)."""
        since = None if state.teleport_at is None else now - state.teleport_at
        if since is not None and since <= self._policy.teleport_grace:
            return self._policy.teleport_grace
        return self._policy.disconnect_grace if code in TELEPORT_CODES else 0.0

    def _give_up_waiting_for_rejoin(self, state: ClientState) -> None:
        """The client never rejoined, so the teleport failed.

        Roblox's own "Reconnect" button would only reuse a spent login ticket and drop to the
        sign-in screen, so relaunch with a fresh login instead.
        """
        if state.pending_disconnect is None:
            return
        code, context, _ = state.pending_disconnect
        state.pending_disconnect = state.teleport_at = None
        self._say(f"{state.label}: it did not rejoin, so the teleport failed. Relaunching it.")
        self._handle_disconnect(state, code, context)

    def _handle_disconnect(self, state: ClientState, code: int, context: tuple[str, ...]) -> None:
        """A client is still open but has been disconnected: close it and relaunch."""
        reason = classify_disconnect(code)
        self._say(f"{state.label}: disconnected from the game (reason {code}: {reason.label}).")
        for line in context[-4:]:  # Roblox's own words just before it: the best clue to why
            self._say(f"{state.label}: log: {line}")
        state.tailer = None
        if self._close is None:
            self._say(f"{state.label}: close that window by hand to rejoin.")
            return
        if self._keepalive is not None:
            self._keepalive.unregister(state.account_id)
        if state.pid is not None:
            self._close([state.pid])
        state.pid = None
        if not reason.retryable:
            # Rejoining would fight the other device / the game's kick, so don't.
            state.status, state.error = STOPPED, reason.label
            self._say(f"{state.label}: not relaunching ({reason.label}). Start again when ready.")
            self._notify(
                "stopped", f"{state.label} was stopped: {reason.label}. Start it again when ready."
            )
            return
        self._forget_old_trouble(state, self._clock())
        state.prefer_new_server = reason.prefer_new_server
        self._retry_or_fail(state, f"Disconnected (reason {code})")

    def _keep_alive(self, now: float) -> None:
        """Send at most one keep-alive nudge per tick, to whichever client is most overdue."""
        if self._keepalive is None or self._input is None or self._ka_policy is None:
            return
        key = self._keepalive.due(now)
        if key is None:
            return
        state = self.states[key]
        if state.status != RUNNING or state.pid is None:
            self._keepalive.unregister(key)
            return
        if self._keepalive.user_is_active(key, now, self._input.idle_seconds()):
            return  # you are typing or clicking: try again in a few seconds
        hwnd = self._input.find_window(state.pid)
        action = self._ka_policy.action
        problem = "no window found" if hwnd is None else self._input.nudge(hwnd, action)
        self._keepalive.done(key, now, problem is None)
        if problem is None:
            self._say(f"{state.label}: keep-alive nudge sent ({action}).")
        else:
            retry = self._ka_policy.retry_after_failure
            self._say(f"{state.label}: keep-alive failed ({problem}); retrying in {retry:g}s.")
