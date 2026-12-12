"""``python -m altdock``: command-line interface.

Commands:
  doctor           verify DPAPI and show where data is stored
  login            open a browser, log in to a Roblox account, store its session
  accounts         list stored accounts (never prints secrets)
  check ID         ask Roblox whether a stored session is still valid
  launch IDS --place PLACE   start Roblox for one or more accounts in a game
  run IDS --place PLACE      launch accounts and keep them running (relaunch on exit)
  ui               open the desktop UI (a local window)
  quit             stop a running altdock (closes the clients it started)
  running          list running Roblox clients
  nudge            send one keep-alive nudge to every running client
  windows ACTION   tile | minimize | restore | next, for the running Roblox windows
  probe-ticket ID  explain what Roblox answers during the launch-ticket flow (no secrets shown)
  lowres           cap FPS / simplify graphics for new Roblox clients
  logs             show recent Roblox logs and disconnects (diagnostics)
  remove ID        delete an account
  diagnose         timeline test of how Roblox treats a fresh session
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from altdock import __version__
from altdock.app import AppService
from altdock.auth.browser import BrowserSession, find_browser, remove_stale_profiles
from altdock.auth.capture import DEFAULT_TIMEOUT, CaptureFn, capture_login_with_browser
from altdock.auth.diagnose import run_diagnosis
from altdock.auth.probe import probe_ticket
from altdock.auth.roblox_api import (
    Fetcher,
    JsonPoster,
    Poster,
    default_fetch,
    default_post,
    default_post_json,
    fetch_authenticated_session,
)
from altdock.autostart import Autostart, RegistryApi, Win32Registry, startup_command
from altdock.connectivity import internet_available
from altdock.errors import AltDockError, InvalidSessionError, UnsupportedPlatformError
from altdock.eventlog import close_file_logging, setup_file_logging
from altdock.instance import quit_existing, remove_lock, reopen_existing, write_lock
from altdock.keepalive import KeepAlivePolicy
from altdock.launcher import DirectLauncher, Launcher, WindowsLauncher
from altdock.monitor import ClientMonitor, watch_after_release
from altdock.multi_instance import (
    ALL_LOCKS,
    LOCK_EVENT,
    LOCK_MUTEX,
    MultiInstance,
    MultiInstanceController,
)
from altdock.paths import data_dir, database_path
from altdock.processes import (
    close_clients,
    close_installers,
    installer_running,
    list_roblox_pids,
    terminate_process,
)
from altdock.roblox_logs import LogSource, LogTailer, RobloxLogs
from altdock.security.vault import Vault, default_vault
from altdock.servers import SERVER_MODES, parse_private_server
from altdock.services import launch_account, launch_batch, resolve_private_server, save_login
from altdock.settings import apply_low_resource, restore_settings
from altdock.storage.accounts import AccountRepository
from altdock.storage.db import connect
from altdock.storage.groups import GroupRepository
from altdock.supervisor import (
    CLOSED,
    EXPIRED,
    FAILED,
    RUNNING,
    ClientState,
    RestartPolicy,
    ServerPolicy,
    Supervisor,
)
from altdock.versions import (
    clean_old_versions,
    install_activity,
    read_protocol_command,
    registered_version,
)
from altdock.webui import UiServer, open_app_window
from altdock.window_manager import WindowApi, WindowManager
from altdock.windows import (
    DEFAULT_KEY,
    InputBackend,
    WindowsInput,
    focus_ui_window,
    normalize_key,
    show_error_popup,
)


def _doctor() -> int:
    """Check the things altdock depends on, without touching real account data."""
    print(f"altdock {__version__}")
    print(f"platform:  {sys.platform}")
    print(f"data dir:  {data_dir(create=False)}")
    print(f"database:  {database_path(create=False)}")
    try:
        vault = default_vault()
        token = secrets.token_urlsafe(24)
        ok = vault.open(vault.seal(token)).reveal() == token
    except UnsupportedPlatformError:
        print("DPAPI:     unavailable (altdock's vault needs Windows)")
        return 1
    except AltDockError as exc:
        print(f"DPAPI:     FAILED ({exc})")
        return 1
    print(f"DPAPI:     round-trip {'OK' if ok else 'FAILED'}")
    return 0 if ok else 1


def _cmd_accounts(accounts: AccountRepository, groups: GroupRepository) -> int:
    group_names = {g.id: g.name for g in groups.list_all()}
    rows = accounts.list_all()
    if not rows:
        print("No accounts yet. Run: python -m altdock login")
        return 0
    print(f"{'ID':>4}  {'USERNAME':<20}  {'DISPLAY NAME':<20}  {'GROUP':<12}  SESSION")
    for acc in rows:
        group = group_names.get(acc.group_id, "-") if acc.group_id is not None else "-"
        print(
            f"{acc.id:>4}  {acc.username:<20}  {(acc.display_name or '-'):<20}  "
            f"{group:<12}  {'stored' if acc.has_cookie else 'none'}"
        )
    return 0


def _cmd_login(accounts: AccountRepository, args: argparse.Namespace, capture: CaptureFn) -> int:
    print("Opening a temporary browser window. Log in to the account you want to add.")
    print("Close the window to cancel. Your normal browser profile is not used.")
    browser = Path(args.browser) if args.browser else None
    login = capture(browser, args.timeout)
    account, created = save_login(accounts, login)
    verb = "Added" if created else "Updated session for"
    print(f"{verb} {account.username} (id {account.id}).")
    return 0


def _cmd_check(accounts: AccountRepository, account_id: int, fetch: Fetcher) -> int:
    account = accounts.get(account_id)
    cookie = accounts.get_cookie(account_id)
    if cookie is None:
        print(f"{account.username}: no stored session. Run: python -m altdock login")
        return 1
    try:
        check = fetch_authenticated_session(cookie, fetch=fetch)
    except InvalidSessionError:
        print(f"{account.username}: session expired. Run: python -m altdock login")
        return 1
    if check.rotated:
        # Roblox issued a replacement cookie; the old one will stop working, so keep the new one.
        accounts.set_cookie(account_id, check.cookie.reveal())
    refreshed = " Roblox refreshed the session; the new one is stored." if check.rotated else ""
    user = check.user
    print(f"{account.username}: session valid (Roblox user {user.name}, id {user.id}).{refreshed}")
    return 0


@dataclass(slots=True)
class LaunchEnvironment:
    """The system pieces a launch uses. Tests replace them with fakes."""

    post: Poster = default_post
    post_json: JsonPoster = default_post_json
    installer_running: Callable[[], bool] = installer_running
    close_installers: Callable[[], list[int]] = close_installers
    launcher: Launcher | None = None
    multi: MultiInstanceController | None = None
    list_pids: Callable[[], set[int]] = list_roblox_pids
    online: Callable[[], bool] = internet_available
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    terminate: Callable[[int, bool], None] = terminate_process
    input_backend: InputBackend | None = None
    windows_api: WindowApi | None = None
    registry: RegistryApi | None = None
    logs: LogSource | None = None
    logs_dir: Path | None = None
    roblox_dir: Path | None = None
    protocol_command: Callable[[], str | None] = read_protocol_command
    post_start_watch: float = 20.0  # seconds to watch for a Roblox version switch after a launch


def _make_closer(env: LaunchEnvironment) -> Callable[[Collection[int]], None]:
    """Build the function that closes launched clients (politely, then forcing if needed)."""

    def close(pids: Collection[int]) -> None:
        result = close_clients(
            pids,
            list_pids=env.list_pids,
            terminate=env.terminate,
            sleep=env.sleep,
            clock=env.clock,
        )
        closed = len(result.requested) - len(result.still_running)
        print(f"Closed {closed} Roblox client(s).", flush=True)
        if result.forced:
            print(f"{len(result.forced)} did not close politely and were force-closed.")
        if result.still_running:
            print(
                "Could not close pid(s) "
                + ", ".join(str(p) for p in sorted(result.still_running))
                + "; close them by hand.",
                flush=True,
            )

    return close


def _lock_objects(choice: str) -> tuple[str, ...]:
    """Map the ``--lock`` option to the singleton objects to hold."""
    return {"both": ALL_LOCKS, "mutex": (LOCK_MUTEX,), "event": (LOCK_EVENT,)}[choice]


def _cmd_launch(
    accounts: AccountRepository, args: argparse.Namespace, env: LaunchEnvironment
) -> int:
    ids = [a.id for a in accounts.list_all() if a.has_cookie] if args.all else list(args.ids)
    if not ids:
        print("Give at least one account id (see: accounts) or use --all.")
        return 2

    if args.ticket_only:
        failures = 0
        for account_id in ids:
            try:
                outcome = launch_account(
                    accounts, account_id, args.place, post=env.post, ticket_only=True
                )
                print(f"{outcome.account.username}: launch ticket obtained (Roblox not started).")
            except InvalidSessionError:
                failures += 1
                print(f"id {account_id}: session expired. Run: python -m altdock login")
            except AltDockError as exc:
                failures += 1
                print(f"id {account_id}: {exc}")
        return 1 if failures else 0

    def hold(monitor: ClientMonitor) -> None:
        print(
            "\nHolding multi-instance. Keep this window open while you play: when altdock "
            "stops, Roblox closes the extra clients.\nPress Ctrl+C to stop.",
            flush=True,
        )
        try:
            while not monitor.all_gone():
                env.sleep(2.0)
                monitor.check()
            print("All launched clients have exited; releasing multi-instance.")
        except KeyboardInterrupt:
            print("Releasing multi-instance...")

    results = launch_batch(
        accounts,
        ids,
        args.place,
        multi=env.multi or MultiInstance(objects=_lock_objects(args.lock)),
        list_pids=env.list_pids,
        post=env.post,
        launcher=env.launcher,
        delay=args.delay,
        settle=args.settle,
        sleep=env.sleep,
        clock=env.clock,
        emit=lambda line: print(line, flush=True),
        hold=None if args.no_hold else hold,
        close=None if args.no_hold or args.leave_running else _make_closer(env),
        channel=_channel(args),
    )

    # The lock is released now. Roblox closes extra clients once nothing holds it, so watch
    # for a few seconds and say so, rather than leaving a window vanishing unexplained.
    survivors = {
        r.pid: r.username or f"id {r.account_id}"
        for r in results
        if r.pid is not None and r.exited_after is None and not r.closed
    }
    closed_on_release: set[str] = set()
    if survivors:
        print("\nMulti-instance released. Watching for 6s to see what Roblox does...", flush=True)
        closed_on_release = set(
            watch_after_release(
                survivors, list_pids=env.list_pids, sleep=env.sleep, clock=env.clock
            )
        )
    print()
    for result in results:
        name = result.username or f"id {result.account_id}"
        if result.ok and result.closed:
            print(f"  {name}: closed by altdock (pid {result.pid})")
        elif result.ok and result.exited_after is None and name in closed_on_release:
            print(f"  {name}: CLOSED BY ROBLOX when altdock released the lock (pid {result.pid})")
        elif result.ok and result.exited_after is None:
            print(f"  {name}: running (Roblox pid {result.pid})")
        elif result.ok:
            print(
                f"  {name}: STARTED BUT STOPPED RUNNING {result.exited_after:.0f}s into the "
                f"batch (pid {result.pid})"
            )
        else:
            print(f"  {name}: FAILED - {result.error}")
    started = sum(1 for r in results if r.ok)
    running = sum(
        1
        for r in results
        if r.ok
        and r.exited_after is None
        and not r.closed
        and (r.username or f"id {r.account_id}") not in closed_on_release
    )
    closed_by_us = sum(1 for r in results if r.closed)
    extra = f", {closed_by_us} closed by altdock" if closed_by_us else ""
    print(f"\n{started} of {len(results)} started, {running} still running{extra}.")
    if closed_on_release:
        print(
            "Extra Roblox clients only stay open while altdock holds the lock, so keep altdock "
            "running for as long as you want them open."
        )
    # Success means every account started and none stopped during the session. A client closed
    # by Roblox *after* the lock was released is the expected result of stopping altdock.
    return 0 if all(r.ok and r.exited_after is None for r in results) else 1


def _cmd_run(accounts: AccountRepository, args: argparse.Namespace, env: LaunchEnvironment) -> int:
    ids = [a.id for a in accounts.list_all() if a.has_cookie] if args.all else list(args.ids)
    if not ids:
        print("Give at least one account id (see: accounts) or use --all.")
        return 2
    keepalive = (
        None
        if args.keepalive_minutes <= 0
        else KeepAlivePolicy(interval=args.keepalive_minutes * 60, action=args.keepalive_key)
    )
    backend = env.input_backend or (WindowsInput() if keepalive is not None else None)
    private = None
    if args.server_mode == "private":
        link = parse_private_server(args.private_server)
        private = resolve_private_server(accounts, ids[0], link, post_json=env.post_json)
    server = ServerPolicy(mode=args.server_mode, private=private)
    policy = RestartPolicy(
        enabled=not args.no_relaunch,
        max_restarts=args.max_restarts,
        min_launch_gap=args.delay,
        post_start_watch=env.post_start_watch,
    )
    launcher = env.launcher
    direct: DirectLauncher | None = None
    if _channel(args) and not getattr(args, "no_direct", False) and launcher is None:
        direct = DirectLauncher(WindowsLauncher(), command=env.protocol_command)
        direct.set_target(RobloxLogs(env.logs_dir).wanted_folder(_channel(args)))
        launcher = direct
    supervisor = Supervisor(
        accounts,
        ids,
        args.place,
        multi=env.multi or MultiInstance(objects=_lock_objects(args.lock)),
        list_pids=env.list_pids,
        post=env.post,
        launcher=launcher,
        direct=direct,
        policy=policy,
        sleep=env.sleep,
        clock=env.clock,
        emit=lambda line: print(line, flush=True),
        close=_make_closer(env),
        close_on_stop=not args.leave_running,
        keepalive=keepalive,
        input_backend=backend,
        logs=None if args.no_disconnect_detect else (env.logs or RobloxLogs()),
        online=env.online,
        server=server,
        updating=env.installer_running,
        close_installer=env.close_installers,
        progress=lambda: install_activity(env.roblox_dir),
        channel=_channel(args),
        handler=lambda: registered_version(env.protocol_command()),
        prepare=(
            (
                lambda: clean_old_versions(
                    list_pids=env.list_pids,
                    installer_running=env.installer_running,
                    roblox_dir=env.roblox_dir,
                    command=env.protocol_command(),
                )
            )
            if getattr(args, "remove_old_versions", False)
            else None
        ),
    )
    print("Supervising. Keep this window open; press Ctrl+C to stop.", flush=True)
    if keepalive is not None:
        print(f"Keep-alive: a nudge about every {args.keepalive_minutes:g} min per client.")
    print()
    states = supervisor.run()
    print()
    for state in states:
        print(f"  {state.label}: {_describe(state)}")
    if args.leave_running:
        print("\nStopped. Roblox closes extra clients once altdock releases the lock.")
    else:
        print("\nStopped. altdock closed the Roblox clients it started.")
    return 0 if all(s.status not in (FAILED, EXPIRED) for s in states) else 1


def _describe(state: ClientState) -> str:
    restarts = f", restarted {state.total_restarts}x" if state.total_restarts else ""
    if state.status == RUNNING:
        return f"running (pid {state.pid}){restarts}"
    if state.status == CLOSED:
        return f"closed by altdock{restarts}"
    detail = f" - {state.error}" if state.error else ""
    return f"{state.status}{restarts}{detail}"


def _key_arg(text: str) -> str:
    try:
        return normalize_key(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _cmd_nudge(env: LaunchEnvironment, key: str) -> int:
    """Send one keep-alive nudge to every running Roblox client (to test the input)."""
    backend = env.input_backend or WindowsInput()
    pids = sorted(env.list_pids())
    if not pids:
        print("No Roblox clients are running.")
        return 1
    failures = 0
    for pid in pids:
        hwnd = backend.find_window(pid)
        problem = "no window found" if hwnd is None else backend.nudge(hwnd, key)
        failures += problem is not None
        print(f"  pid {pid}: {'nudge sent' if problem is None else 'FAILED - ' + problem}")
    return 1 if failures else 0


def _cmd_lowres(args: argparse.Namespace, env: LaunchEnvironment) -> int:
    report = (
        restore_settings(roblox_dir=env.roblox_dir)
        if args.restore
        else apply_low_resource(args.fps, potato=args.potato, roblox_dir=env.roblox_dir)
    )
    for line in report.changed:
        print(f"  {line}")
    for note in report.notes:
        print(f"  note: {note}")
    if report.changed and not args.restore:
        print("Applies to Roblox clients started from now on. Undo with: lowres --restore")
    return 0


def _cmd_logs(env: LaunchEnvironment) -> int:
    """Show the newest Roblox log files and any disconnect lines in them (diagnostics)."""
    logs = RobloxLogs(env.logs_dir)
    files = logs.files()
    if not files:
        print("No Roblox player logs found.")
        return 1
    for path in files:
        codes = [e.code for e in LogTailer(path).poll()]
        found = f"disconnect reasons: {codes}" if codes else "no disconnects"
        print(f"  {path.name}: {found}")
    return 0


def _cmd_ui(args: argparse.Namespace, vault: Vault | None, db_path: Path | None) -> int:
    directory = data_dir()
    existing = reopen_existing(directory)
    if existing is not None and args.background:
        return 0  # started at sign-in while already running: nothing to do
    if existing is not None:  # a second copy would fight the first over Roblox's lock
        if args.no_browser:
            print("altdock is already running.")
            print(f"Open this one-time link (valid for 5 minutes): {existing}")
        elif focus_ui_window():
            print("altdock is already running; brought its window to the front.")
        else:  # the window was closed: give the running server a new one
            print("altdock is already running; reopening its window.")
            open_app_window(existing, directory / "ui-profile")
        return 0
    remove_stale_profiles()
    app = AppService(db_path or database_path(), vault or default_vault())
    app.log_file = setup_file_logging(directory)
    server = UiServer(app, port=args.port)
    write_lock(directory, server.port, server.reopen_secret)
    print(f"altdock UI is running on http://127.0.0.1:{server.port}/")
    print(f"Log file: {app.log_file}")
    if args.no_browser:
        print(f"Open this one-time link (valid for 5 minutes): {server.url}")
    elif not args.background:  # started at sign-in: run quietly, open the window from the shortcut
        open_app_window(server.url, directory / "ui-profile")
    print("Press Ctrl+C here (or use Quit in the window) to stop.", flush=True)
    app.start_hotkeys()  # global hotkeys (can be turned off in the UI)
    app.resume_if_enabled()  # does nothing unless the user turned "resume" on
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        app.shutdown()  # stops supervising and closes the clients it started
        server.close()
        remove_lock(directory)
        close_file_logging()
    return 0


def _cmd_windows(env: LaunchEnvironment, action: str) -> int:
    """Arrange every running Roblox client's window (from the command line, all of them)."""
    api = env.windows_api or WindowsInput()
    pids = sorted(env.list_pids())
    manager = WindowManager(api, lambda: pids)
    result = {
        "tile": manager.tile,
        "minimize": manager.minimize_all,
        "restore": manager.restore_all,
        "next": manager.focus_next,
        "cascade": manager.cascade,
        "gather": manager.gather,
    }[action]()
    print(result.message)
    return 0 if result.ok else 1


def _cmd_autostart(env: LaunchEnvironment, action: str) -> int:
    auto = Autostart(env.registry or Win32Registry(), startup_command())
    if action == "on":
        auto.enable()
    elif action == "off":
        auto.disable()
    state = "on" if auto.enabled() else "off"
    stale = ""
    if auto.stale():
        stale = " (it points at a different copy of altdock; run `autostart on` to fix)"
    print(f"Start with Windows: {state}{stale}")
    return 0


def _cmd_quit() -> int:
    if quit_existing(data_dir()):
        print("altdock is shutting down; it closes the Roblox clients it started.")
        return 0
    print("altdock is not running.")
    return 1


def _ensure_standard_streams() -> bool:
    """A windowed build (no console) has no stdout/stderr; give print() somewhere to go.

    Returns True when there was no console, so errors should be shown in a message box.
    """
    missing = False
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
            missing = True
    return missing


def _cmd_running(list_pids: Callable[[], set[int]]) -> int:
    pids = sorted(list_pids())
    if not pids:
        print("No Roblox clients are running.")
    else:
        print(f"{len(pids)} Roblox client(s) running: " + ", ".join(str(p) for p in pids))
    return 0


def _cmd_probe_ticket(accounts: AccountRepository, account_id: int) -> int:
    account = accounts.get(account_id)
    cookie = accounts.get_cookie(account_id)
    if cookie is None:
        print(f"{account.username} has no stored session. Run: python -m altdock login")
        return 1
    rotated = probe_ticket(cookie, lambda line: print(line, flush=True))
    if rotated is not None:
        accounts.set_cookie(account_id, rotated.reveal())
    return 0


def _cmd_diagnose(args: argparse.Namespace) -> int:
    exe = find_browser(Path(args.browser) if args.browser else None)
    print("Diagnostic: log in to an ALT account in the window that opens, then wait.")
    print("It takes about a minute after login. Only statuses and short fingerprints are printed.")
    print("Nothing is saved to the database.\n")
    with BrowserSession(exe) as session:
        run_diagnosis(session, emit=lambda line: print(line, flush=True), timeout=args.timeout)
    return 0


def _channel(args: argparse.Namespace) -> str:
    """The Roblox channel to launch on (``none`` turns it off and lets Roblox's launcher decide)."""
    value = str(getattr(args, "channel", "production") or "")
    return "" if value.lower() == "none" else value


def _add_channel_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--channel",
        default="production",
        help=(
            "Roblox release channel to start every account on (default production). Roblox puts "
            "some accounts in test channels with their own build, which makes it switch versions "
            "and close the other clients; 'none' lets each account use its own channel"
        ),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="altdock", description="Roblox alt account organizer.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="verify DPAPI and show where data is stored")
    login = sub.add_parser("login", help="log in through a temporary browser profile")
    login.add_argument("--browser", help="path to msedge.exe or chrome.exe (auto-detected)")
    login.add_argument(
        "--timeout", type=float, default=DEFAULT_TIMEOUT, help="seconds to wait for the login"
    )
    diag = sub.add_parser("diagnose", help="record how Roblox treats a fresh session over time")
    diag.add_argument("--browser", help="path to msedge.exe or chrome.exe (auto-detected)")
    diag.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    sub.add_parser("accounts", help="list stored accounts")
    check = sub.add_parser("check", help="check that a stored session is still valid")
    check.add_argument("id", type=int)
    launch = sub.add_parser("launch", help="start Roblox for one or more accounts in a game")
    launch.add_argument("ids", type=int, nargs="*", help="account ids (see: accounts)")
    launch.add_argument(
        "--place", type=int, required=True, help="the number in roblox.com/games/<PLACE_ID>/..."
    )
    launch.add_argument("--all", action="store_true", help="launch every account with a session")
    launch.add_argument(
        "--delay", type=float, default=5.0, help="seconds between launches (default 5)"
    )
    launch.add_argument(
        "--settle", type=float, default=10.0, help="seconds to keep multi-instance on afterwards"
    )
    launch.add_argument(
        "--no-hold",
        action="store_true",
        help="release multi-instance right after launching (Roblox then closes extra clients)",
    )
    launch.add_argument(
        "--lock",
        choices=("both", "mutex", "event"),
        default="both",
        help="which Roblox singleton objects to hold (default both; for troubleshooting)",
    )
    launch.add_argument(
        "--ticket-only",
        action="store_true",
        help="request launch tickets but don't start Roblox",
    )
    _add_channel_option(launch)
    run = sub.add_parser("run", help="launch accounts and keep them running")
    _add_channel_option(run)
    run.add_argument(
        "--no-direct",
        action="store_true",
        help="don't start Roblox from the production build's own folder; use Windows' link only",
    )
    run.add_argument("ids", type=int, nargs="*", help="account ids (see: accounts)")
    run.add_argument("--place", type=int, required=True, help="Place ID to join")
    run.add_argument("--all", action="store_true", help="every account with a stored session")
    run.add_argument(
        "--no-relaunch", action="store_true", help="don't relaunch a client that exits"
    )
    run.add_argument(
        "--max-restarts",
        type=int,
        default=5,
        help="restarts allowed per account within 30 minutes before giving up (default 5)",
    )
    run.add_argument(
        "--delay", type=float, default=5.0, help="minimum seconds between launches (default 5)"
    )
    run.add_argument("--lock", choices=("both", "mutex", "event"), default="both")
    run.add_argument(
        "--keepalive-minutes",
        type=float,
        default=8.0,
        help="minutes between keep-alive nudges per client; 0 turns it off (default 8)",
    )
    run.add_argument(
        "--keepalive-key",
        type=_key_arg,
        default=DEFAULT_KEY,
        help="the key to tap: space (default) or one letter/digit",
    )
    run.add_argument(
        "--server-mode",
        choices=SERVER_MODES,
        default="any",
        help="any server (default), rejoin the same server after a drop, or a private server",
    )
    run.add_argument(
        "--private-server",
        help="private server link, share link (roblox.com/share?...) or link code",
    )
    run.add_argument(
        "--no-disconnect-detect",
        action="store_true",
        help="don't read Roblox logs to detect disconnects",
    )
    run.add_argument(
        "--leave-running",
        action="store_true",
        help="don't close the clients when stopping (Roblox then closes extras by itself)",
    )
    run.add_argument(
        "--remove-old-versions",
        action="store_true",
        help="before launching, delete old Roblox player versions that nothing is using",
    )
    ui = sub.add_parser("ui", help="open the desktop UI")
    ui.add_argument("--port", type=int, default=0, help="port on 127.0.0.1 (default: random)")
    ui.add_argument("--no-browser", action="store_true", help="print the link instead of opening")
    ui.add_argument(
        "--background", action="store_true", help="run without opening a window (used at sign-in)"
    )
    nudge = sub.add_parser("nudge", help="send one keep-alive nudge to every running client")
    nudge.add_argument(
        "--key", type=_key_arg, default=DEFAULT_KEY, help="space (default) or one letter/digit"
    )
    sub.add_parser("quit", help="stop a running altdock (it closes the clients it started)")
    autostart = sub.add_parser("autostart", help="start altdock when you sign in to Windows")
    autostart.add_argument("action", choices=("on", "off", "status"), nargs="?", default="status")
    windows = sub.add_parser("windows", help="arrange the running Roblox windows")
    windows.add_argument(
        "action", choices=("tile", "cascade", "minimize", "restore", "next", "gather")
    )
    lowres = sub.add_parser("lowres", help="cap FPS / simplify graphics for new Roblox clients")
    lowres.add_argument("--fps", type=int, default=20, help="frame rate cap (default 20)")
    lowres.add_argument("--potato", action="store_true", help="also lower graphics quality")
    lowres.add_argument("--restore", action="store_true", help="undo, using altdock's backups")
    sub.add_parser("logs", help="show recent Roblox logs and any disconnects (diagnostics)")
    sub.add_parser("running", help="list running Roblox clients")
    launch.add_argument(
        "--leave-running",
        action="store_true",
        help="don't close the clients when stopping (Roblox then closes extras by itself)",
    )
    probe = sub.add_parser("probe-ticket", help="diagnose the launch-ticket flow for an account")
    probe.add_argument("id", type=int)
    remove = sub.add_parser("remove", help="delete an account")
    remove.add_argument("id", type=int)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    vault: Vault | None = None,
    db_path: Path | None = None,
    capture: CaptureFn | None = None,
    fetch: Fetcher | None = None,
    launch_env: LaunchEnvironment | None = None,
) -> int:
    """Run the CLI. The keyword arguments let tests inject fakes."""
    windowed = _ensure_standard_streams()
    raw = list(argv) if argv is not None else sys.argv[1:]
    args = _build_parser().parse_args(raw or ["ui"])  # no arguments (e.g. a double-click): the UI
    env = launch_env or LaunchEnvironment()
    if args.command == "doctor":
        return _doctor()
    if args.command == "quit":
        return _cmd_quit()
    if args.command == "ui":
        try:
            return _cmd_ui(args, vault, db_path)
        except AltDockError as exc:
            print(f"error: {exc}", file=sys.stderr)
            if windowed:
                show_error_popup("altdock", str(exc))
            return 1
        except Exception as exc:  # noqa: BLE001 - with no console, a popup is the only report
            if windowed:
                show_error_popup("altdock", f"altdock stopped unexpectedly: {type(exc).__name__}")
            raise
    if args.command in ("running", "nudge", "lowres", "logs", "windows", "autostart"):
        try:
            if args.command == "autostart":
                return _cmd_autostart(env, args.action)
            if args.command == "windows":
                return _cmd_windows(env, args.action)
            if args.command == "running":
                return _cmd_running(env.list_pids)
            if args.command == "nudge":
                return _cmd_nudge(env, args.key)
            if args.command == "lowres":
                return _cmd_lowres(args, env)
            return _cmd_logs(env)
        except AltDockError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    if args.command == "diagnose":
        try:
            return _cmd_diagnose(args)
        except AltDockError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    try:
        conn = connect(db_path or database_path())
        try:
            accounts = AccountRepository(conn, vault or default_vault())
            if args.command == "accounts":
                return _cmd_accounts(accounts, GroupRepository(conn))
            if args.command == "login":
                return _cmd_login(accounts, args, capture or capture_login_with_browser)
            if args.command == "check":
                return _cmd_check(accounts, args.id, fetch or default_fetch)
            if args.command == "launch":
                return _cmd_launch(accounts, args, env)
            if args.command == "probe-ticket":
                return _cmd_probe_ticket(accounts, args.id)
            if args.command == "run":
                return _cmd_run(accounts, args, env)
            if args.command == "remove":
                accounts.delete(args.id)
                print(f"Removed account {args.id}.")
                return 0
        finally:
            conn.close()
    except AltDockError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
