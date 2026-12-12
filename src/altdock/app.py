"""The application layer behind the desktop UI: accounts, login, the supervisor, settings.

Everything the UI can see or do goes through :class:`AppService`. It never returns a cookie,
password, ticket or any other secret; account data comes from the secret-free ``Account``
model. SQLite connections are opened per use (they can't be shared between threads), and the
supervisor runs on its own background thread with its own connection.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from collections import deque
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from altdock import __version__
from altdock.alerts import AlertService, Sender, parse_webhook, post_webhook
from altdock.auth.capture import CaptureFn, capture_login_with_browser
from altdock.auth.roblox_api import (
    Fetcher,
    JsonPoster,
    Poster,
    default_fetch,
    default_post,
    default_post_json,
    fetch_authenticated_session,
    fetch_avatar_png,
)
from altdock.autostart import Autostart, RegistryApi, Win32Registry, startup_command
from altdock.connectivity import internet_available
from altdock.errors import (
    AltDockError,
    InvalidSessionError,
    RobloxApiError,
    ValidationError,
)
from altdock.eventlog import log_event
from altdock.hotkeys import (
    ACTIONS as HOTKEY_ACTIONS,
)
from altdock.hotkeys import (
    DEFAULT_BINDINGS,
    HotkeyApi,
    HotkeyManager,
    Win32HotkeyApi,
    normalize_hotkey,
)
from altdock.keepalive import KeepAlivePolicy
from altdock.launcher import DirectLauncher, Launcher, WindowsLauncher
from altdock.multi_instance import MultiInstance, MultiInstanceController
from altdock.processes import (
    close_clients,
    close_installers,
    installer_running,
    list_roblox_pids,
    terminate_process,
)
from altdock.roblox_logs import LogSource, RobloxLogs
from altdock.security.secret import Secret
from altdock.security.vault import Vault
from altdock.servers import SERVER_MODES, PrivateServer, parse_private_server
from altdock.services import resolve_private_server, save_login
from altdock.settings import apply_low_resource, restore_settings
from altdock.storage.accounts import AccountRepository
from altdock.storage.db import connect
from altdock.storage.groups import GroupRepository
from altdock.storage.settings import SettingsRepository
from altdock.supervisor import RUNNING, RestartPolicy, ServerPolicy, Supervisor
from altdock.versions import (
    clean_old_versions,
    install_activity,
    read_protocol_command,
    registered_version,
)
from altdock.window_manager import WindowApi, WindowManager
from altdock.windows import DEFAULT_KEY, InputBackend, WindowsInput, normalize_key

MAX_EVENTS = 500
ACCOUNT_VIEWS = ("list", "cards")
THEMES = ("dark", "light")
AVATAR_TTL = 6 * 3600.0  # a found picture is reused this long
AVATAR_RETRY = 300.0  # after a miss, don't ask Roblox again for this long
MAX_PLACE_ID = 2**53

_DEFAULTS = {
    "place_id": "",
    "keepalive_minutes": "8",
    "keepalive_action": DEFAULT_KEY,
    "server_mode": "any",
    "private_server": "",
    "tile_columns": "0",
    "alerts_enabled": "false",
    "alerts_relaunch": "false",
    "fps": "20",
    "potato": "false",
    "resume": "false",
    "lowres_auto": "false",
    "remove_old_versions": "false",
    "pin_production": "true",
    "direct_launch": "true",
    "selected_ids": "[]",
    "hotkeys_enabled": "true",
    "privacy_mode": "false",
    "account_order": "[]",
    "account_view": "list",
    "theme": "dark",
    **{f"hotkey_{action}": text for action, text in DEFAULT_BINDINGS.items()},
}
_BOOLEANS = (
    "potato",
    "resume",
    "lowres_auto",
    "remove_old_versions",
    "pin_production",
    "direct_launch",
    "hotkeys_enabled",
    "privacy_mode",
    "alerts_enabled",
    "alerts_relaunch",
)
MAX_SELECTED = 200


@dataclass(slots=True)
class SystemDeps:
    """The system pieces the app uses. Tests replace them with fakes."""

    post: Poster = default_post
    post_json: JsonPoster = default_post_json
    installer_running: Callable[[], bool] = installer_running
    close_installers: Callable[[], list[int]] = close_installers
    alert_sender: Sender = post_webhook
    fetch: Fetcher = default_fetch
    fetch_avatar: Callable[[int], bytes | None] = fetch_avatar_png
    launcher: Launcher | None = None
    make_multi: Callable[[], MultiInstanceController] = MultiInstance
    list_pids: Callable[[], set[int]] = list_roblox_pids
    online: Callable[[], bool] = internet_available
    terminate: Callable[[int, bool], None] = terminate_process
    make_input: Callable[[], InputBackend] = WindowsInput
    make_windows: Callable[[], WindowApi] = WindowsInput
    make_hotkeys: Callable[[], HotkeyApi] = Win32HotkeyApi
    make_registry: Callable[[], RegistryApi] = Win32Registry
    logs: LogSource | None = None
    capture: CaptureFn = capture_login_with_browser
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    roblox_dir: Path | None = None
    protocol_command: Callable[[], str | None] = read_protocol_command
    post_start_watch: float = 20.0  # seconds to watch for a Roblox version switch after a launch


def _number(value: Any, name: str, low: float, high: float, *, integer: bool) -> float | int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValidationError(f"{name} must be a number.")
    if integer and value != int(value):
        raise ValidationError(f"{name} must be a whole number.")
    if not low <= value <= high:
        raise ValidationError(f"{name} must be between {low:g} and {high:g}.")
    return int(value) if integer else float(value)


class AppService:
    def __init__(self, db_path: Path, vault: Vault, deps: SystemDeps | None = None) -> None:
        self._db_path = db_path
        self._vault = vault
        self._deps = deps or SystemDeps()
        self._lock = threading.Lock()
        self._events: deque[tuple[int, str, str]] = deque(maxlen=MAX_EVENTS)
        self._seq = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._supervisor: Supervisor | None = None
        self._runner_error: str | None = None
        self._run_place: int | None = None
        self._login: dict[str, str] = {"state": "idle", "message": ""}
        self.log_file: Path | None = None  # shown in the UI when file logging is on
        self._hotkeys: HotkeyManager | None = None
        self._hotkeys_wanted = False
        self._hotkey_lock = threading.Lock()
        self._hotkey_status: dict[str, str | None] = {}
        self._hotkey_error: str | None = None
        self._windows: WindowManager | None = None
        self._window_lock = threading.Lock()
        self._alerts = AlertService(self._deps.alert_sender)
        self._avatars: dict[int, tuple[float, bytes | None]] = {}
        self._avatar_lock = threading.Lock()
        self._migrate_keepalive_default()
        self._configure_alerts()

    def _migrate_keepalive_default(self) -> None:
        """Once: anyone on a removed input (Esc, mouse, F15...) goes back to Space."""
        with self._connection() as conn:  # (this also creates/migrates the database)
            repo = SettingsRepository(conn)
            if repo.get("keepalive_key_v3") is None:
                try:
                    normalize_key(repo.get("keepalive_action"))
                except ValueError:
                    repo.set("keepalive_action", DEFAULT_KEY)
                repo.set("keepalive_key_v3", "1")

    # -- plumbing ----------------------------------------------------------

    @contextmanager
    def _connection(self) -> Iterator[Any]:
        conn = connect(self._db_path)
        try:
            yield conn
        finally:
            conn.close()

    def _accounts(self, conn: Any) -> AccountRepository:
        return AccountRepository(conn, self._vault)

    def emit(self, line: str) -> None:
        with self._lock:
            self._seq += 1
            self._events.append((self._seq, line, time.strftime("%H:%M:%S")))
        log_event(line)

    def events_since(self, since: int) -> dict[str, Any]:
        with self._lock:
            lines = [{"n": n, "t": at, "text": text} for n, text, at in self._events if n > since]
            return {"next": self._seq, "lines": lines}

    # -- reading state -----------------------------------------------------

    def _order_rank(self, conn: Any) -> dict[int, int]:
        """Position of each account in the order the user arranged (unlisted ones come last)."""
        try:
            saved = json.loads(SettingsRepository(conn).get("account_order", "[]") or "[]")
        except ValueError:
            saved = []
        ids = [i for i in saved if isinstance(i, int) and not isinstance(i, bool)]
        return {account_id: n for n, account_id in enumerate(ids)}

    def ordered_ids(self, ids: Collection[int]) -> list[int]:
        """``ids`` in the order the accounts are arranged in the list (top to bottom)."""
        with self._connection() as conn:
            rank = self._order_rank(conn)
        return sorted(ids, key=lambda account_id: rank.get(account_id, len(rank)))

    def set_account_order(self, ids: Any) -> dict[str, Any]:
        """Save the order the accounts are listed in; it is also the order they start in."""
        wanted = self._clean_ids(ids)
        if len(set(wanted)) != len(wanted):
            raise ValidationError("An account is listed twice.")
        with self._connection() as conn:
            known = [a.id for a in self._accounts(conn).list_all()]
            rank = self._order_rank(conn)
            current = sorted(known, key=lambda account_id: rank.get(account_id, len(rank)))
            first = [i for i in wanted if i in known]  # an account removed meanwhile is ignored
            order = first + [i for i in current if i not in first]
            SettingsRepository(conn).set("account_order", json.dumps(order))
        return {"ok": True}

    def accounts_view(self) -> list[dict[str, Any]]:
        supervisor = self._supervisor
        runtime = supervisor.states if supervisor is not None and self.is_running() else {}
        with self._connection() as conn:
            groups = {g.id: g.name for g in GroupRepository(conn).list_all()}
            accounts = self._accounts(conn).list_all()
            rank = self._order_rank(conn)
        accounts = sorted(accounts, key=lambda a: rank.get(a.id, len(rank)))
        view = []
        for a in accounts:
            state = runtime.get(a.id)
            view.append(
                {
                    "id": a.id,
                    "username": a.username,
                    "display_name": a.display_name,
                    "group": groups.get(a.group_id) if a.group_id is not None else None,
                    "has_session": a.has_cookie,
                    "has_avatar": a.roblox_user_id is not None,
                    "runtime": None
                    if state is None
                    else {
                        "status": state.status,
                        "pid": state.pid,
                        "restarts": state.total_restarts,
                        "error": state.error,
                    },
                }
            )
        return view

    def avatar_png(self, account_id: int) -> bytes | None:
        """The account's Roblox headshot (public data, cached in memory), or ``None``."""
        with self._connection() as conn:
            user_id = self._accounts(conn).get(account_id).roblox_user_id
        if user_id is None:
            return None
        now = self._deps.clock()
        with self._avatar_lock:
            cached = self._avatars.get(user_id)
        if cached is not None and cached[0] > now:
            return cached[1]
        try:
            image = self._deps.fetch_avatar(user_id)
        except AltDockError:
            image = None
        with self._avatar_lock:
            self._avatars[user_id] = (now + (AVATAR_TTL if image else AVATAR_RETRY), image)
        return image

    def state(self) -> dict[str, Any]:
        try:
            pids = sorted(self._deps.list_pids())
        except AltDockError:
            pids = []
        return {
            "version": __version__,
            "accounts": self.accounts_view(),
            "runner": self.runner_status(),
            "login": self.login_status(),
            "settings": self.get_settings(),
            "roblox_pids": pids,
            "log_path": str(self.log_file) if self.log_file else None,
            "hotkeys": self.hotkey_view(),
            "autostart": self.autostart_view(),
            "alerts": self.alerts_view(),
        }

    # -- accounts ----------------------------------------------------------

    def check_session(self, account_id: int) -> dict[str, Any]:
        with self._connection() as conn:
            accounts = self._accounts(conn)
            account = accounts.get(account_id)
            cookie = accounts.get_cookie(account_id)
            if cookie is None:
                return {"ok": False, "message": f"{account.username} has no stored session."}
            try:
                check = fetch_authenticated_session(cookie, fetch=self._deps.fetch)
            except InvalidSessionError:
                expired = f"{account.username}: session expired. Add it again."
                return {"ok": False, "message": expired}
            if check.rotated:
                accounts.set_cookie(account_id, check.cookie.reveal())
        return {"ok": True, "message": f"{account.username}: session is valid."}

    def remove_account(self, account_id: int) -> None:
        in_run = self._supervisor.states.keys() if self._supervisor else ()
        if self.is_running() and account_id in in_run:
            raise ValidationError("Stop the run before removing an account that is in it.")
        with self._connection() as conn:
            self._accounts(conn).delete(account_id)

    # -- login (opens a temporary browser) -----------------------------------

    def login_status(self) -> dict[str, str]:
        with self._lock:
            return dict(self._login)

    def _set_login(self, state: str, message: str) -> None:
        with self._lock:
            self._login = {"state": state, "message": message}

    def start_login(self) -> None:
        with self._lock:
            if self._login["state"] == "waiting":
                raise ValidationError("A login is already in progress.")
            self._login = {
                "state": "waiting",
                "message": "Log in to the account in the browser window that just opened.",
            }
        threading.Thread(target=self._do_login, name="altdock-login", daemon=True).start()

    def _do_login(self) -> None:
        try:
            login = self._deps.capture(None, 300.0)
            with self._connection() as conn:
                account, created = save_login(self._accounts(conn), login)
            verb = "Added" if created else "Updated session for"
            self._set_login("done", f"{verb} {account.username}.")
            self.emit(f"{verb} {account.username}.")
        except AltDockError as exc:
            self._set_login("error", str(exc))
        except Exception:  # noqa: BLE001 - never leak details of an unexpected failure to the UI
            self._set_login("error", "Login failed unexpectedly.")

    # -- settings and low-resource mode ----------------------------------------

    def get_settings(self) -> dict[str, Any]:
        with self._connection() as conn:
            stored = {**_DEFAULTS, **SettingsRepository(conn).all()}
        place = stored["place_id"]
        try:
            ids = [i for i in json.loads(stored["selected_ids"]) if isinstance(i, int)]
        except ValueError:
            ids = []
        settings: dict[str, Any] = {
            "place_id": int(place) if place.isdigit() else None,
            "keepalive_minutes": float(stored["keepalive_minutes"]),
            "fps": int(float(stored["fps"])),
            "tile_columns": int(float(stored["tile_columns"])),
            "selected_ids": ids,
            "keepalive_action": self._valid_key(stored["keepalive_action"]),
            "server_mode": stored["server_mode"]
            if stored["server_mode"] in SERVER_MODES
            else "any",
            "private_server": stored["private_server"],
            "account_view": stored["account_view"]
            if stored["account_view"] in ACCOUNT_VIEWS
            else "list",
            "theme": stored["theme"] if stored["theme"] in THEMES else "dark",
        }
        for key in _BOOLEANS:
            settings[key] = stored[key] == "true"
        settings["hotkeys"] = {a: stored[f"hotkey_{a}"] for a in HOTKEY_ACTIONS}
        return settings

    def set_settings(self, values: Mapping[str, Any]) -> dict[str, Any]:
        clean: dict[str, str] = {}
        for key, value in values.items():
            if key == "place_id":
                clean[key] = (
                    ""
                    if value in (None, "")
                    else str(_number(value, "Place ID", 1, MAX_PLACE_ID, integer=True))
                )
            elif key == "keepalive_minutes":
                clean[key] = str(_number(value, "Keep-alive minutes", 0, 240, integer=False))
            elif key == "fps":
                clean[key] = str(_number(value, "FPS cap", 1, 1000, integer=True))
            elif key == "keepalive_action":
                clean[key] = self._clean_action(value)
            elif key == "tile_columns":
                clean[key] = str(_number(value, "Tile columns", 0, 12, integer=True))
            elif key == "server_mode":
                clean[key] = self._clean_server_mode(value)
            elif key == "account_view":
                if value not in ACCOUNT_VIEWS:
                    raise ValidationError("The account view must be list or cards.")
                clean[key] = str(value)
            elif key == "theme":
                if value not in THEMES:
                    raise ValidationError("The theme must be dark or light.")
                clean[key] = str(value)
            elif key == "private_server":
                clean[key] = "" if value in (None, "") else self._clean_private_server(value)
            elif key == "hotkeys":
                clean.update(self._clean_hotkeys(value))
            elif key in _BOOLEANS:
                if not isinstance(value, bool):
                    raise ValidationError(f"{key} must be true or false.")
                clean[key] = "true" if value else "false"
            elif key == "selected_ids":
                clean[key] = json.dumps(self._clean_ids(value))
            else:
                raise ValidationError(f"Unknown setting {key!r}.")
        with self._connection() as conn:
            repo = SettingsRepository(conn)
            for key, value in clean.items():
                repo.set(key, value)
        if "hotkeys_enabled" in clean or any(k.startswith("hotkey_") for k in clean):
            self.apply_hotkeys()  # takes effect immediately (if the UI is running them)
        if {"alerts_enabled", "alerts_relaunch"} & clean.keys():
            self._configure_alerts()
        return self.get_settings()

    def _clean_hotkeys(self, value: Any) -> dict[str, str]:
        if not isinstance(value, dict):
            raise ValidationError('hotkeys must be an object such as {"tile": "Ctrl+Alt+T"}.')
        merged = dict(self.get_settings()["hotkeys"])
        clean: dict[str, str] = {}
        for action, text in value.items():
            if action not in HOTKEY_ACTIONS:
                raise ValidationError(f"Unknown hotkey action {action!r}.")
            merged[action] = clean[f"hotkey_{action}"] = normalize_hotkey(text)
        owners: dict[str, str] = {}
        for action, text in merged.items():
            if text in owners:
                raise ValidationError(f"{text} is used for both {owners[text]} and {action}.")
            owners[text] = action
        return clean

    @staticmethod
    def _clean_server_mode(value: Any) -> str:
        if value not in SERVER_MODES:
            raise ValidationError(f"Server must be one of: {', '.join(SERVER_MODES)}.")
        return str(value)

    @staticmethod
    def _clean_private_server(value: Any) -> str:
        parse_private_server(value)  # raises ValidationError with a helpful message
        return str(value).strip()

    def _server_policy(self, mode: Any, private: Any, account_ids: list[int]) -> ServerPolicy:
        settings = self.get_settings()
        chosen = settings["server_mode"] if mode is None else self._clean_server_mode(mode)
        if chosen != "private":
            return ServerPolicy(mode=chosen)
        text = settings["private_server"] if private is None else private
        return ServerPolicy(mode="private", private=self._resolve_private(text, account_ids))

    def _resolve_private(self, text: Any, account_ids: list[int]) -> PrivateServer:
        """The private server to join; a share link is resolved online (and remembered)."""
        link = parse_private_server(text)
        if isinstance(link, PrivateServer):
            return link
        failure: Exception | None = None
        for account_id in account_ids:  # a signed-in session is needed: try each until one works
            try:
                with self._connection() as conn:
                    accounts = AccountRepository(conn, self._vault)
                    found = resolve_private_server(
                        accounts, account_id, link, post_json=self._deps.post_json
                    )
            except (RobloxApiError, InvalidSessionError) as exc:
                failure = exc
                continue
            with self._connection() as conn:
                SettingsRepository(conn).set(
                    "share_cache", json.dumps([link.code, found.place_id, found.link_code])
                )
            return found
        cached = self._cached_share(link.code)
        if cached is not None:  # e.g. no internet right after a reboot: use the last answer
            self.emit(f"Could not resolve the share link now ({failure}); using the last result.")
            return cached
        raise failure if failure is not None else ValidationError("No account to resolve it with.")

    def _cached_share(self, code: str) -> PrivateServer | None:
        with self._connection() as conn:
            raw = SettingsRepository(conn).get("share_cache")
        try:
            cached_code, place_id, link_code = json.loads(raw or "[]")
        except (TypeError, ValueError):
            return None
        return PrivateServer(link_code, int(place_id)) if cached_code == code else None

    @staticmethod
    def _valid_key(value: Any) -> str:
        try:
            return normalize_key(value)
        except ValueError:
            return DEFAULT_KEY

    @staticmethod
    def _clean_action(value: Any) -> str:
        try:
            return normalize_key(value)
        except ValueError as exc:
            raise ValidationError(f"Keep-alive key: {exc}") from exc

    @staticmethod
    def _clean_ids(value: Any) -> list[int]:
        if not isinstance(value, list) or len(value) > MAX_SELECTED:
            raise ValidationError("selected_ids must be a short list of account ids.")
        return [int(_number(v, "Account id", 1, 2**31, integer=True)) for v in value]

    def resume_if_enabled(self) -> bool:
        """Start the saved selection again if the user turned on "resume". Never raises."""
        settings = self.get_settings()
        if not settings["resume"]:
            return False
        place = settings["place_id"]
        with self._connection() as conn:
            usable = {a.id for a in self._accounts(conn).list_all() if a.has_cookie}
        ids = [i for i in settings["selected_ids"] if i in usable]
        if not ids or place is None:
            self.emit("Resume is on, but there is no saved selection and Place ID to resume.")
            return False
        try:
            self.start_run(
                ids,
                place,
                keepalive_minutes=settings["keepalive_minutes"],
                keepalive_action=settings["keepalive_action"],
            )
        except AltDockError as exc:
            self.emit(f"Could not resume the last run: {exc}")
            return False
        self.emit("Resumed the last run.")
        return True

    def lowres(self, fps: Any, *, potato: bool, restore: bool) -> dict[str, list[str]]:
        if restore:
            report = restore_settings(roblox_dir=self._deps.roblox_dir)
        else:
            cap = int(_number(fps, "FPS cap", 1, 1000, integer=True))
            report = apply_low_resource(cap, potato=potato, roblox_dir=self._deps.roblox_dir)
        for line in report.changed:
            self.emit(line)
        return {"changed": report.changed, "notes": report.notes}

    # -- the supervisor ----------------------------------------------------

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def runner_status(self) -> dict[str, Any]:
        running = self.is_running()
        return {
            "running": running,
            "stopping": running and self._stop.is_set(),
            "place_id": self._run_place if running else None,
            "error": self._runner_error,
        }

    def start_run(
        self,
        account_ids: Collection[Any],
        place_id: Any,
        *,
        keepalive_minutes: Any = 8,
        keepalive_action: Any = None,
        leave_running: bool = False,
        server_mode: Any = None,
        private_server: Any = None,
    ) -> None:
        if self.is_running():
            raise ValidationError("Already running. Stop first.")
        ids = [int(_number(i, "Account id", 1, 2**31, integer=True)) for i in account_ids]
        if not ids:
            raise ValidationError("Select at least one account.")
        ids = self.ordered_ids(ids)  # start (and tile) in the order of the list, top to bottom
        place = int(_number(place_id, "Place ID", 1, MAX_PLACE_ID, integer=True))
        minutes = float(_number(keepalive_minutes, "Keep-alive minutes", 0, 240, integer=False))
        action = (
            self.get_settings()["keepalive_action"]
            if keepalive_action is None
            else self._clean_action(keepalive_action)
        )
        server_policy = self._server_policy(server_mode, private_server, ids)
        with self._connection() as conn:
            accounts = self._accounts(conn)
            for account_id in ids:
                account = accounts.get(account_id)  # raises if unknown
                if not account.has_cookie:
                    raise ValidationError(f"{account.username} has no stored session.")
        saved = self.get_settings()
        self.set_settings({"place_id": place, "selected_ids": ids})
        if saved["lowres_auto"]:
            try:  # Roblox updates create fresh version folders, so re-apply on every start
                self.lowres(saved["fps"], potato=saved["potato"], restore=False)
            except AltDockError as exc:
                self.emit(f"Could not apply low-resource settings: {exc}")
        self._stop.clear()
        self._runner_error = None
        self._run_place = place
        self._thread = threading.Thread(
            target=self._run_supervisor,
            args=(ids, place, minutes, action, leave_running, server_policy),
            name="altdock-supervisor",
            daemon=True,
        )
        self._thread.start()

    def _reapply_lowres(self) -> None:
        """Roblox has just installed a new version: give its folder the low-resource flags too,
        before the remaining accounts start (the folder did not exist when the run began)."""
        saved = self.get_settings()
        if saved["lowres_auto"]:
            self.lowres(saved["fps"], potato=saved["potato"], restore=False)

    def stop_run(self) -> None:
        self._stop.set()

    def shutdown(self, timeout: float = 90.0) -> None:
        """Stop supervising (closing the clients) and wait for the supervisor to finish."""
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        self._alerts.stop()
        with self._hotkey_lock:
            self._hotkeys_wanted = False
            if self._hotkeys is not None:
                self._hotkeys.stop()
                self._hotkeys = None

    # -- window actions and global hotkeys -------------------------------------

    # -- Discord alerts ----------------------------------------------------------

    def _webhook(self) -> Secret | None:
        with self._connection() as conn:
            raw = SettingsRepository(conn).get("alerts_webhook")
        if not raw:
            return None
        try:
            return self._vault.open(base64.b64decode(raw))
        except (ValueError, AltDockError):
            return None

    def _configure_alerts(self) -> None:
        settings = self.get_settings()
        self._alerts.configure(
            self._webhook(),
            enabled=settings["alerts_enabled"],
            relaunch=settings["alerts_relaunch"],
        )

    def set_webhook(self, url: Any) -> dict[str, Any]:
        """Save (or, with an empty value, remove) the Discord webhook. It is stored sealed."""
        removing = url in (None, "")
        with self._connection() as conn:
            repo = SettingsRepository(conn)
            if removing:
                repo.set("alerts_webhook", "")
            else:
                sealed = self._vault.seal(parse_webhook(url))
                repo.set("alerts_webhook", base64.b64encode(sealed).decode("ascii"))
        self._configure_alerts()
        self.emit("Discord webhook removed." if removing else "Discord webhook saved.")
        return self.alerts_view()

    def test_alert(self) -> dict[str, Any]:
        ok, message = self._alerts.send_test()
        return {"ok": ok, "message": message}

    def alerts_view(self) -> dict[str, Any]:
        """What the UI may know: never the webhook itself, only whether one is saved."""
        settings = self.get_settings()
        return {
            "enabled": settings["alerts_enabled"],
            "relaunch": settings["alerts_relaunch"],
            "has_webhook": self._webhook() is not None,
            "error": self._alerts.last_error,
        }

    # -- start with Windows ------------------------------------------------------

    def _autostart(self) -> Autostart:
        return Autostart(self._deps.make_registry(), startup_command())

    def autostart_view(self) -> dict[str, Any]:
        try:
            auto = self._autostart()
            return {"enabled": auto.enabled(), "stale": auto.stale(), "error": None}
        except AltDockError as exc:
            return {"enabled": False, "stale": False, "error": str(exc)}

    def set_autostart(self, enabled: Any) -> dict[str, Any]:
        if not isinstance(enabled, bool):
            raise ValidationError("enabled must be true or false.")
        try:
            auto = self._autostart()
            auto.enable() if enabled else auto.disable()
        except OSError as exc:
            raise ValidationError(f"Windows refused the change: {exc}") from exc
        self.emit(f"Start with Windows: {'on' if enabled else 'off'}.")
        return self.autostart_view()

    def _managed_pids(self) -> list[int]:
        """Roblox clients altdock started that are still running (account order)."""
        supervisor = self._supervisor
        if supervisor is None or not self.is_running():
            return []
        try:
            running = self._deps.list_pids()
        except AltDockError:
            return []
        return [
            s.pid
            for s in supervisor.states.values()
            if s.status == RUNNING and s.pid is not None and s.pid in running
        ]

    def _label_for_pid(self, pid: int) -> str:
        supervisor = self._supervisor
        for state in supervisor.states.values() if supervisor else ():
            if state.pid == pid:
                return state.label
        return f"pid {pid}"

    def window_action(self, name: str) -> dict[str, Any]:
        """Tile / minimise / restore / cycle the windows of the clients altdock manages."""
        if name not in HOTKEY_ACTIONS:
            raise ValidationError(f"Unknown window action {name!r}.")
        with self._window_lock:
            if self._windows is None:
                self._windows = WindowManager(
                    self._deps.make_windows(),
                    self._managed_pids,
                    label=self._label_for_pid,
                    columns=lambda: self.get_settings()["tile_columns"],
                )
            manager = self._windows
            actions = {
                "tile": manager.tile,
                "minimize": manager.minimize_all,
                "restore": manager.restore_all,
                "next": manager.focus_next,
                "cascade": manager.cascade,
                "gather": manager.gather,
            }
            result = actions[name]()
        self.emit(result.message)
        return {"ok": result.ok, "message": result.message}

    def _on_hotkey(self, action: str) -> None:
        try:
            self.window_action(action)
        except AltDockError as exc:
            self.emit(f"Hotkey {action}: {exc}")

    def start_hotkeys(self) -> None:
        """Turn the global hotkeys on (call once when the UI starts)."""
        self._hotkeys_wanted = True
        self.apply_hotkeys()

    def apply_hotkeys(self) -> None:
        """(Re)register the hotkeys from the saved settings, or release them if turned off."""
        if not self._hotkeys_wanted:
            return
        settings = self.get_settings()
        with self._hotkey_lock:
            try:
                if self._hotkeys is None:
                    self._hotkeys = HotkeyManager(self._deps.make_hotkeys(), self._on_hotkey)
                    self._hotkeys.start()
                bindings = settings["hotkeys"] if settings["hotkeys_enabled"] else {}
                self._hotkey_status = self._hotkeys.apply(bindings)
                self._hotkey_error = None
            except AltDockError as exc:
                self._hotkeys, self._hotkey_status = None, {}
                self._hotkey_error = str(exc)
        for action, problem in self._hotkey_status.items():
            if problem:
                self.emit(f"Hotkey {action}: {problem}")

    def hotkey_view(self) -> dict[str, Any]:
        settings = self.get_settings()
        return {
            "enabled": settings["hotkeys_enabled"],
            "error": self._hotkey_error,
            "bindings": {
                action: {
                    "binding": settings["hotkeys"][action],
                    "error": self._hotkey_status.get(action),
                }
                for action in HOTKEY_ACTIONS
            },
        }

    def _closer(self, pids: Collection[int]) -> None:
        deps = self._deps
        result = close_clients(
            pids,
            list_pids=deps.list_pids,
            terminate=deps.terminate,
            sleep=deps.sleep,
            clock=deps.clock,
        )
        closed = len(result.requested) - len(result.still_running)
        self.emit(f"Closed {closed} Roblox client(s).")
        if result.still_running:
            self.emit("Could not close pid(s) " + ", ".join(map(str, sorted(result.still_running))))

    def _run_supervisor(
        self,
        ids: list[int],
        place: int,
        minutes: float,
        action: str,
        leave_running: bool,
        server_policy: ServerPolicy,
    ) -> None:
        deps = self._deps
        try:
            with self._connection() as conn:
                keepalive = (
                    KeepAlivePolicy(interval=minutes * 60, action=action) if minutes > 0 else None
                )
                saved_settings = self.get_settings()
                cleanup = saved_settings["remove_old_versions"]
                launcher = deps.launcher
                direct: DirectLauncher | None = None
                real_launch = launcher is None  # tests bring their own launcher
                wants_direct = saved_settings["pin_production"] and saved_settings["direct_launch"]
                if real_launch and wants_direct:
                    direct = DirectLauncher(WindowsLauncher(), command=deps.protocol_command)
                    direct.set_target(RobloxLogs().wanted_folder("production"))
                    launcher = direct
                supervisor = Supervisor(
                    self._accounts(conn),
                    ids,
                    place,
                    multi=deps.make_multi(),
                    list_pids=deps.list_pids,
                    post=deps.post,
                    launcher=launcher,
                    direct=direct,
                    policy=RestartPolicy(post_start_watch=deps.post_start_watch),
                    sleep=deps.sleep,
                    clock=deps.clock,
                    emit=self.emit,
                    close=self._closer,
                    close_on_stop=not leave_running,
                    keepalive=keepalive,
                    input_backend=deps.make_input() if keepalive is not None else None,
                    logs=deps.logs or RobloxLogs(),
                    online=deps.online,
                    server=server_policy,
                    notify=self._alerts.notify,
                    updating=deps.installer_running,
                    close_installer=deps.close_installers,
                    progress=lambda: install_activity(deps.roblox_dir),
                    channel="production" if saved_settings["pin_production"] else "",
                    handler=lambda: registered_version(deps.protocol_command()),
                    after_update=self._reapply_lowres,
                    prepare=(
                        (
                            lambda: clean_old_versions(
                                list_pids=deps.list_pids,
                                installer_running=deps.installer_running,
                                roblox_dir=deps.roblox_dir,
                                command=deps.protocol_command(),
                            )
                        )
                        if cleanup
                        else None
                    ),
                )
                self._supervisor = supervisor
                supervisor.run(should_stop=self._stop.is_set)
        except AltDockError as exc:
            self._runner_error = str(exc)
            self.emit(f"error: {exc}")
        except Exception:  # noqa: BLE001 - keep details out of the UI
            self._runner_error = "The supervisor stopped unexpectedly."
            self.emit("error: the supervisor stopped unexpectedly.")
        finally:
            self._supervisor = None
            self.emit("Stopped.")
