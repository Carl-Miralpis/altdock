import json
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from altdock.app import AppService, SystemDeps
from altdock.auth.capture import CapturedLogin
from altdock.auth.roblox_api import FetchResult, RobloxUser
from altdock.errors import LoginCancelled, ValidationError
from altdock.multi_instance import MultiInstanceStatus
from altdock.security.secret import Secret
from altdock.security.vault import Vault
from altdock.storage.accounts import AccountRepository
from altdock.storage.db import connect
from tests.conftest import FAKE_COOKIE

OWNED = MultiInstanceStatus(running=True, owned=True, held=("mutex", "event"))
USER_JSON = json.dumps({"id": 7, "name": "Alt_One", "displayName": "One"}).encode()


class World:
    def __init__(self) -> None:
        self.pids: set[int] = set()
        self.next_pid = 3000
        self.uris: list[str] = []
        self.expired = False

    def post(self, _url: str, _headers: Mapping[str, str]) -> FetchResult:
        if self.expired:
            return FetchResult(401, b"")
        return FetchResult(200, b"", (), (("rbx-authentication-ticket", "TICKET_1"),))

    def fetch(self, _url: str, _headers: Mapping[str, str]) -> FetchResult:
        return FetchResult(401, b"") if self.expired else FetchResult(200, USER_JSON)


class FakeLauncher:
    def __init__(self, world: World) -> None:
        self.world = world

    def launch(self, uri: Secret) -> None:
        self.world.uris.append(uri.reveal())
        self.world.pids.add(self.world.next_pid)
        self.world.next_pid += 1


class FakeMulti:
    def enable(self, timeout: float = 5.0) -> MultiInstanceStatus:
        return OWNED

    def disable(self) -> None:
        pass


class FakeInput:
    def find_window(self, pid: int) -> int | None:
        return pid

    def nudge(self, hwnd: int, action: str) -> str | None:
        return None

    def idle_seconds(self) -> float:
        return 1000.0


class NoLogs:
    def snapshot(self) -> frozenset[str]:
        return frozenset()

    def claim(self, before: frozenset[str], since: object = None) -> None:
        return None


def make_app(tmp_path: Path, vault: Vault, **overrides: object) -> tuple[AppService, World]:
    world = World()
    values: dict[str, object] = {
        "post": world.post,
        "fetch": world.fetch,
        "launcher": FakeLauncher(world),
        "make_multi": FakeMulti,
        "list_pids": lambda: set(world.pids),
        "online": lambda: True,
        "terminate": lambda pid, force: world.pids.discard(pid),
        "make_input": FakeInput,
        "logs": NoLogs(),
        "sleep": lambda _s: time.sleep(0.001),
        "roblox_dir": tmp_path / "roblox",
        "post_start_watch": 0.0,  # the real 12 s watch would only slow these fake-clock tests
    }
    values.update(overrides)
    app = AppService(tmp_path / "app.db", vault, SystemDeps(**values))  # type: ignore[arg-type]
    return app, world


def add_account(app: AppService, vault: Vault, tmp_path: Path, name: str = "Alt_One") -> int:
    conn = connect(tmp_path / "app.db")
    account = AccountRepository(conn, vault).add(name, cookie=FAKE_COOKIE, password="pw-secret")
    conn.close()
    return account.id


def wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_state_never_contains_secrets(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    add_account(app, vault, tmp_path)
    text = json.dumps(app.state())
    assert "Alt_One" in text and '"has_session": true' in text
    assert "FAKEFAKEFAKE" not in text and "pw-secret" not in text and "WARNING" not in text


def test_check_session_valid_expired_and_rotated(tmp_path: Path, vault: Vault) -> None:
    app, world = make_app(tmp_path, vault)
    account_id = add_account(app, vault, tmp_path)
    assert app.check_session(account_id)["ok"]
    world.expired = True
    result = app.check_session(account_id)
    assert not result["ok"] and "expired" in result["message"]

    def rotating(_u: str, _h: Mapping[str, str]) -> FetchResult:
        return FetchResult(200, USER_JSON, (".ROBLOSECURITY=NEWVALUE; Path=/",))

    app2, _ = make_app(tmp_path, vault, fetch=rotating)
    assert app2.check_session(account_id)["ok"]
    conn = connect(tmp_path / "app.db")
    stored = AccountRepository(conn, vault).get_cookie(account_id)
    conn.close()
    assert stored is not None and stored.reveal() == "NEWVALUE"


def test_remove_account(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    account_id = add_account(app, vault, tmp_path)
    app.remove_account(account_id)
    assert app.accounts_view() == []


def test_settings_roundtrip_and_validation(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    assert app.get_settings() == {
        "place_id": None,
        "keepalive_minutes": 8.0,
        "keepalive_action": "space",
        "fps": 20,
        "server_mode": "any",
        "private_server": "",
        "tile_columns": 0,
        "alerts_enabled": False,
        "alerts_relaunch": False,
        "selected_ids": [],
        "potato": False,
        "resume": False,
        "lowres_auto": False,
        "remove_old_versions": False,
        "pin_production": True,
        "direct_launch": True,
        "hotkeys_enabled": True,
        "privacy_mode": False,
        "account_view": "list",
        "theme": "dark",
        "hotkeys": {
            "tile": "Ctrl+Alt+T",
            "minimize": "Ctrl+Alt+M",
            "restore": "Ctrl+Alt+R",
            "next": "Ctrl+Alt+N",
            "cascade": "Ctrl+Alt+C",
            "gather": "Ctrl+Alt+G",
        },
    }
    saved = app.set_settings({"place_id": 123, "keepalive_minutes": 8, "fps": 30})
    assert (saved["place_id"], saved["keepalive_minutes"], saved["fps"]) == (123, 8.0, 30)
    assert app.set_settings({"place_id": None})["place_id"] is None
    for bad in (
        {"fps": 0},
        {"fps": True},
        {"fps": "x"},
        {"keepalive_minutes": 999},
        {"place_id": -1},
        {"unknown": 1},
    ):
        with pytest.raises(ValidationError):
            app.set_settings(bad)


def test_start_run_validates_its_input(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    account_id = add_account(app, vault, tmp_path)
    conn = connect(tmp_path / "app.db")
    no_session = AccountRepository(conn, vault).add("NoSession").id
    conn.close()
    with pytest.raises(ValidationError, match="at least one"):
        app.start_run([], 5)
    with pytest.raises(ValidationError, match="Place ID"):
        app.start_run([account_id], None)
    with pytest.raises(ValidationError, match="Place ID"):
        app.start_run([account_id], "abc")
    with pytest.raises(ValidationError, match="no stored session"):
        app.start_run([no_session], 5)
    with pytest.raises(Exception, match="No account"):
        app.start_run([9999], 5)


def test_start_and_stop_a_run_closes_the_clients(tmp_path: Path, vault: Vault) -> None:
    app, world = make_app(tmp_path, vault)
    account_id = add_account(app, vault, tmp_path)
    app.start_run([account_id], 777, keepalive_minutes=0)
    assert wait_until(lambda: (app.accounts_view()[0]["runtime"] or {}).get("status") == "running")
    assert app.runner_status()["running"] and app.runner_status()["place_id"] == 777
    with pytest.raises(ValidationError, match="Already running"):
        app.start_run([account_id], 777)
    with pytest.raises(ValidationError, match="Stop the run"):
        app.remove_account(account_id)
    app.stop_run()
    assert wait_until(lambda: not app.runner_status()["running"])
    assert world.pids == set()  # the client was closed on the way out
    text = " ".join(line["text"] for line in app.events_since(0)["lines"])
    assert "running (pid 3000)" in text and "Closed 1 Roblox client(s)." in text


def test_a_blocked_lock_is_reported_not_raised(tmp_path: Path, vault: Vault) -> None:
    class Blocked(FakeMulti):
        def enable(self, timeout: float = 5.0) -> MultiInstanceStatus:
            return MultiInstanceStatus(running=True, waiting=True)

    app, _ = make_app(tmp_path, vault, make_multi=Blocked)
    account_id = add_account(app, vault, tmp_path)
    app.start_run([account_id], 5, keepalive_minutes=0)
    assert wait_until(lambda: not app.runner_status()["running"])
    assert "Close every Roblox window" in (app.runner_status()["error"] or "")


def test_login_flow_adds_an_account(tmp_path: Path, vault: Vault) -> None:
    def capture(_browser: Path | None, _timeout: float) -> CapturedLogin:
        return CapturedLogin(cookie=Secret(FAKE_COOKIE), user=RobloxUser(7, "Alt_One", "One"))

    app, _ = make_app(tmp_path, vault, capture=capture)
    app.start_login()
    assert wait_until(lambda: app.login_status()["state"] == "done")
    assert app.login_status()["message"] == "Added Alt_One."
    assert [a["username"] for a in app.accounts_view()] == ["Alt_One"]


def test_login_errors_are_reported_and_only_one_runs_at_a_time(
    tmp_path: Path, vault: Vault
) -> None:
    gate = threading.Event()

    def slow_capture(_browser: Path | None, _timeout: float) -> CapturedLogin:
        gate.wait(5)
        raise LoginCancelled("The browser was closed before the login finished.")

    app, _ = make_app(tmp_path, vault, capture=slow_capture)
    app.start_login()
    assert app.login_status()["state"] == "waiting"
    with pytest.raises(ValidationError, match="already in progress"):
        app.start_login()
    gate.set()
    assert wait_until(lambda: app.login_status()["state"] == "error")
    assert "closed" in app.login_status()["message"]


def test_lowres_apply_and_restore(tmp_path: Path, vault: Vault) -> None:
    roblox = tmp_path / "roblox"
    (roblox / "Versions" / "version-a").mkdir(parents=True)
    (roblox / "GlobalBasicSettings_13.xml").write_text(
        '<roblox><int name="FramerateCap">-1</int></roblox>', encoding="utf-8"
    )
    app, _ = make_app(tmp_path, vault)
    assert app.lowres(15, potato=False, restore=False)["changed"]
    assert "15" in (roblox / "GlobalBasicSettings_13.xml").read_text(encoding="utf-8")
    assert app.lowres(None, potato=False, restore=True)["changed"]
    with pytest.raises(ValidationError):
        app.lowres("fast", potato=False, restore=False)


def test_events_are_numbered_and_capped(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    for i in range(3):
        app.emit(f"line {i}")
    first = app.events_since(0)
    assert [e["text"] for e in first["lines"]] == ["line 0", "line 1", "line 2"]
    assert app.events_since(first["next"])["lines"] == []
    for i in range(700):
        app.emit(str(i))
    assert len(app.events_since(0)["lines"]) == 500


# ---- persistence for multi-day use ---------------------------------------------------------


def test_boolean_and_selection_settings_are_validated(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    saved = app.set_settings(
        {"resume": True, "potato": True, "lowres_auto": True, "selected_ids": [3, 1]}
    )
    assert (
        saved["resume"]
        and saved["potato"]
        and saved["lowres_auto"]
        and saved["selected_ids"] == [3, 1]
    )
    for bad in (
        {"resume": "yes"},
        {"potato": 1},
        {"selected_ids": "1,2"},
        {"selected_ids": [True]},
        {"selected_ids": [0]},
        {"selected_ids": list(range(1, 300))},
    ):
        with pytest.raises(ValidationError):
            app.set_settings(bad)


def test_starting_a_run_remembers_the_selection_and_place(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    account_id = add_account(app, vault, tmp_path)
    app.start_run([account_id], 4242, keepalive_minutes=0)
    assert wait_until(lambda: app.runner_status()["running"])
    settings = app.get_settings()
    assert settings["selected_ids"] == [account_id] and settings["place_id"] == 4242
    app.shutdown()


def test_resume_only_starts_when_it_was_turned_on(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    account_id = add_account(app, vault, tmp_path)
    app.set_settings({"place_id": 99, "selected_ids": [account_id], "keepalive_minutes": 0})
    assert app.resume_if_enabled() is False and not app.runner_status()["running"]
    app.set_settings({"resume": True})
    assert app.resume_if_enabled() is True
    assert wait_until(lambda: app.runner_status()["running"])
    assert "Resumed the last run." in [e["text"] for e in app.events_since(0)["lines"]]
    app.shutdown()


def test_resume_explains_itself_when_there_is_nothing_to_resume(
    tmp_path: Path, vault: Vault
) -> None:
    app, _ = make_app(tmp_path, vault)
    app.set_settings({"resume": True})
    assert app.resume_if_enabled() is False
    assert any("no saved selection" in e["text"] for e in app.events_since(0)["lines"])


def test_resume_skips_accounts_that_no_longer_exist(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    account_id = add_account(app, vault, tmp_path)
    app.set_settings(
        {"resume": True, "place_id": 5, "selected_ids": [999, account_id], "keepalive_minutes": 0}
    )
    assert app.resume_if_enabled() is True
    assert wait_until(lambda: (app.accounts_view()[0]["runtime"] or {}).get("status") == "running")
    app.shutdown()


def test_low_resource_settings_are_reapplied_on_every_start_when_asked(
    tmp_path: Path, vault: Vault
) -> None:
    roblox = tmp_path / "roblox"
    (roblox / "Versions" / "version-new").mkdir(parents=True)  # e.g. created by a Roblox update
    (roblox / "GlobalBasicSettings_13.xml").write_text(
        '<roblox><int name="FramerateCap">-1</int></roblox>', encoding="utf-8"
    )
    app, _ = make_app(tmp_path, vault)
    account_id = add_account(app, vault, tmp_path)
    app.set_settings({"fps": 25, "lowres_auto": True})
    app.start_run([account_id], 7, keepalive_minutes=0)
    assert wait_until(lambda: app.runner_status()["running"])
    assert ">25<" in (roblox / "GlobalBasicSettings_13.xml").read_text(encoding="utf-8")
    assert (
        roblox / "Versions" / "version-new" / "ClientSettings" / "ClientAppSettings.json"
    ).is_file()
    app.shutdown()


def test_state_reports_the_log_file_when_logging_is_on(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    assert app.state()["log_path"] is None
    app.log_file = tmp_path / "logs" / "altdock.log"
    assert app.state()["log_path"].endswith("altdock.log")


def test_events_carry_server_side_times(tmp_path: Path, vault: Vault) -> None:
    import re

    app, _ = make_app(tmp_path, vault)
    app.emit("hello")
    (line,) = app.events_since(0)["lines"]
    assert re.fullmatch(r"\d\d:\d\d:\d\d", line["t"]) and line["text"] == "hello"


def test_the_keep_alive_key_is_validated_normalised_and_remembered(
    tmp_path: Path, vault: Vault
) -> None:
    app, _ = make_app(tmp_path, vault)
    assert app.get_settings()["keepalive_action"] == "space"
    for given, stored in (("3", "3"), (" X ", "x"), ("SPACE", "space"), ("m", "m")):
        assert app.set_settings({"keepalive_action": given})["keepalive_action"] == stored
    for bad in ("esc", "", None, 5, "ab", "!", "f15"):
        with pytest.raises(ValidationError, match="Keep-alive key"):
            app.set_settings({"keepalive_action": bad})
    assert app.get_settings()["keepalive_action"] == "m"  # a rejected value changes nothing


def test_the_chosen_keep_alive_input_reaches_the_supervisor(tmp_path: Path, vault: Vault) -> None:
    class Recording(FakeInput):
        def __init__(self) -> None:
            self.sent: list[str] = []

        def nudge(self, hwnd: int, action: str) -> str | None:
            self.sent.append(action)
            return None

    recorder = Recording()
    app, _ = make_app(tmp_path, vault, make_input=lambda: recorder)
    account_id = add_account(app, vault, tmp_path)
    app.start_run([account_id], 5, keepalive_minutes=0.01, keepalive_action="4")  # ~0.6 s
    assert wait_until(lambda: bool(recorder.sent))
    app.shutdown()
    assert set(recorder.sent) == {"4"}
    with pytest.raises(ValidationError):
        app.start_run([account_id], 5, keepalive_action="bogus")


# ---- window actions and global hotkeys ---------------------------------------------------

from tests.test_hotkeys import FakeHotkeyApi, wait_for  # noqa: E402
from tests.test_window_manager import FakeApi as FakeWindows  # noqa: E402


def running_app(
    tmp_path: Path, vault: Vault, windows: FakeWindows, hotkeys: FakeHotkeyApi, names=("Alt_One",)
):  # type: ignore[no-untyped-def]
    app, world = make_app(
        tmp_path, vault, make_windows=lambda: windows, make_hotkeys=lambda: hotkeys
    )
    ids = [add_account(app, vault, tmp_path, name) for name in names]
    app.start_run(ids, 5, keepalive_minutes=0)
    assert wait_until(
        lambda: all((a["runtime"] or {}).get("status") == "running" for a in app.accounts_view())
    )
    for account in app.accounts_view():
        windows.windows[account["runtime"]["pid"]] = account["runtime"]["pid"] + 100
    return app, world


def test_window_actions_only_touch_clients_altdock_started(tmp_path: Path, vault: Vault) -> None:
    windows = FakeWindows({999: 9999})  # somebody else's window must never be touched
    app, _ = running_app(tmp_path, vault, windows, FakeHotkeyApi(), ("Alt_One", "Alt_Two"))
    result = app.window_action("tile")
    assert result["ok"] and result["message"] == "Tiled 2 of 2 window(s)."
    assert all(hwnd != 9999 for hwnd, _ in windows.moves) and len(windows.moves) == 2
    assert all(9999 not in ask for ask in windows.asked_for) and all(
        999 not in ask for ask in windows.asked_for
    )
    assert app.window_action("minimize")["message"] == "Minimised 2 window(s)."
    assert app.window_action("next")["message"] == "Alt_One is in front."
    assert app.window_action("next")["message"] == "Alt_Two is in front."
    app.shutdown()


def test_window_actions_with_nothing_running_say_so(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault, make_windows=lambda: FakeWindows({}))
    result = app.window_action("tile")
    assert not result["ok"] and "No altdock clients" in result["message"]
    with pytest.raises(ValidationError, match="Unknown window action"):
        app.window_action("explode")


def test_a_window_action_off_windows_is_a_clear_error(tmp_path: Path, vault: Vault) -> None:
    from altdock.errors import UnsupportedPlatformError

    def unavailable() -> FakeWindows:
        raise UnsupportedPlatformError("Window management needs Windows.")

    app, _ = make_app(tmp_path, vault, make_windows=unavailable)
    with pytest.raises(UnsupportedPlatformError):
        app.window_action("tile")


def test_pressing_a_hotkey_runs_the_window_action(tmp_path: Path, vault: Vault) -> None:
    windows, hotkeys = FakeWindows({}), FakeHotkeyApi()
    app, _ = running_app(tmp_path, vault, windows, hotkeys)
    app.start_hotkeys()
    ids = {
        action: hid
        for hid, (mods, vk) in hotkeys.registered.items()
        for action in ("tile", "minimize", "restore", "next")
        if app.get_settings()["hotkeys"][action]
        and hid == list(app.get_settings()["hotkeys"]).index(action) + 1
    }
    hotkeys.events.put(ids["minimize"])
    assert wait_for(lambda: bool(windows.minimized))
    assert any("Minimised 1 window(s)." in e["text"] for e in app.events_since(0)["lines"])
    app.shutdown()
    assert hotkeys.registered == {}  # hotkeys are released on shutdown


def test_hotkey_settings_are_normalised_validated_and_applied_live(
    tmp_path: Path, vault: Vault
) -> None:
    from altdock.hotkeys import parse_hotkey

    hotkeys = FakeHotkeyApi()
    app, _ = make_app(tmp_path, vault, make_hotkeys=lambda: hotkeys)
    app.start_hotkeys()
    assert len(hotkeys.registered) == 6 and app.state()["hotkeys"]["error"] is None
    saved = app.set_settings({"hotkeys": {"tile": "alt+ctrl+q"}})
    assert saved["hotkeys"]["tile"] == "Ctrl+Alt+Q"
    assert parse_hotkey("Ctrl+Alt+Q") in hotkeys.registered.values()  # registered straight away
    assert parse_hotkey("Ctrl+Alt+T") not in hotkeys.registered.values()
    for bad, message in (
        ({"tile": "G"}, "at least one of Ctrl"),
        ({"tile": "Ctrl+Alt+M"}, "used for both"),  # that is the minimise hotkey
        ({"explode": "Ctrl+Alt+X"}, "Unknown hotkey action"),
    ):
        with pytest.raises(ValidationError, match=message):
            app.set_settings({"hotkeys": bad})
    with pytest.raises(ValidationError):
        app.set_settings({"hotkeys": ["Ctrl+Alt+T"]})
    app.set_settings({"hotkeys_enabled": False})
    assert hotkeys.registered == {} and app.state()["hotkeys"]["enabled"] is False
    app.set_settings({"hotkeys_enabled": True})
    assert len(hotkeys.registered) == 6
    app.shutdown()


def test_a_hotkey_used_by_another_program_is_shown_in_the_state(
    tmp_path: Path, vault: Vault
) -> None:
    from altdock.hotkeys import parse_hotkey

    hotkeys = FakeHotkeyApi(taken={parse_hotkey("Ctrl+Alt+R")})
    app, _ = make_app(tmp_path, vault, make_hotkeys=lambda: hotkeys)
    app.start_hotkeys()
    view = app.state()["hotkeys"]
    assert view["bindings"]["restore"]["error"] == "Ctrl+Alt+R is already used by another program."
    assert view["bindings"]["tile"]["error"] is None and len(hotkeys.registered) == 5
    app.shutdown()


def test_hotkeys_off_windows_are_reported_not_fatal(tmp_path: Path, vault: Vault) -> None:
    from altdock.errors import UnsupportedPlatformError

    def unavailable() -> FakeHotkeyApi:
        raise UnsupportedPlatformError("Global hotkeys need Windows.")

    app, _ = make_app(tmp_path, vault, make_hotkeys=unavailable)
    app.start_hotkeys()
    assert app.state()["hotkeys"]["error"] == "Global hotkeys need Windows."


def test_hotkeys_do_nothing_until_the_ui_turns_them_on(tmp_path: Path, vault: Vault) -> None:
    hotkeys = FakeHotkeyApi()
    app, _ = make_app(tmp_path, vault, make_hotkeys=lambda: hotkeys)
    app.set_settings(
        {"hotkeys_enabled": True}
    )  # changing a setting alone must not register anything
    assert hotkeys.registered == {} and hotkeys.prepared_on is None


def test_removed_inputs_go_back_to_space_exactly_once(tmp_path: Path, vault: Vault) -> None:
    from altdock.storage.settings import SettingsRepository

    def seeded(name: str, value: str) -> Path:
        path = tmp_path / name
        conn = connect(path)
        SettingsRepository(conn).set("keepalive_action", value)
        conn.close()
        return path

    for old in ("both", "esc", "jiggle", "key"):  # inputs that no longer exist
        path = seeded(f"{old}.db", old)
        assert AppService(path, vault, SystemDeps()).get_settings()["keepalive_action"] == "space"
    for kept in ("space", "3", "x"):  # still valid: left alone
        path = seeded(f"keep-{kept}.db", kept)
        assert AppService(path, vault, SystemDeps()).get_settings()["keepalive_action"] == kept
    path = seeded("again.db", "esc")
    AppService(path, vault, SystemDeps()).set_settings({"keepalive_action": "7"})
    assert AppService(path, vault, SystemDeps()).get_settings()["keepalive_action"] == "7"  # sticks


# ---- server settings and Start with Windows -------------------------------------------------

LINK = "https://www.roblox.com/games/4321/Game?privateServerLinkCode=0123456789abcdef"


def test_server_settings_are_validated_and_remembered(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    saved = app.set_settings({"server_mode": "same", "private_server": f"  {LINK} "})
    assert saved["server_mode"] == "same" and saved["private_server"] == LINK
    assert app.set_settings({"private_server": ""})["private_server"] == ""
    for bad, message in (
        ({"server_mode": "anywhere"}, "Server must be one of"),
        ({"private_server": "https://evil.example/x"}, "roblox.com"),
        ({"private_server": "https://www.roblox.com/share?code=1&type=Server"}, "valid code"),
    ):
        with pytest.raises(ValidationError, match=message):
            app.set_settings(bad)


def test_a_private_run_needs_a_link_and_uses_it(tmp_path: Path, vault: Vault) -> None:
    app, world = make_app(tmp_path, vault)
    account_id = add_account(app, vault, tmp_path)
    with pytest.raises(ValidationError, match="private server link"):
        app.start_run([account_id], 5, keepalive_minutes=0, server_mode="private")
    with pytest.raises(ValidationError, match="Server must be one of"):
        app.start_run([account_id], 5, keepalive_minutes=0, server_mode="elsewhere")
    app.set_settings(
        {"server_mode": "private", "private_server": LINK}
    )  # remembered, so resume works too
    app.start_run([account_id], 5, keepalive_minutes=0)
    assert wait_until(lambda: bool(world.uris))
    assert "RequestPrivateGame%26placeId%3D4321%26linkCode%3D0123456789abcdef" in world.uris[0]
    app.shutdown()


def test_start_with_windows_can_be_switched_on_and_off(tmp_path: Path, vault: Vault) -> None:
    from tests.test_autostart import FakeRegistry

    registry = FakeRegistry()
    app, _ = make_app(tmp_path, vault, make_registry=lambda: registry)
    assert app.state()["autostart"] == {"enabled": False, "stale": False, "error": None}
    assert app.set_autostart(True)["enabled"] is True and "altdock" in registry.values
    registry.values["altdock"] = "something else"
    assert app.autostart_view()["stale"] is True
    assert app.set_autostart(False)["enabled"] is False and registry.values == {}
    with pytest.raises(ValidationError):
        app.set_autostart("yes")


def test_start_with_windows_off_windows_is_reported_not_fatal(tmp_path: Path, vault: Vault) -> None:
    from altdock.errors import UnsupportedPlatformError

    def unavailable() -> object:
        raise UnsupportedPlatformError("Starting with Windows needs Windows.")

    app, _ = make_app(tmp_path, vault, make_registry=unavailable)
    assert app.autostart_view()["error"] == "Starting with Windows needs Windows."
    with pytest.raises(UnsupportedPlatformError):
        app.set_autostart(True)


SHARE = "https://www.roblox.com/share?code=5706bd423bc9fd4db1be47001c603e57&type=Server"


def share_poster(results):  # type: ignore[no-untyped-def]
    import json as _json

    from altdock.auth.roblox_api import FetchResult

    invite = {
        "privateServerInviteData": {
            "status": "Valid",
            "placeId": 777,
            "linkCode": "feedface12345678",
        }
    }
    calls = []

    def post(url, headers, body):  # type: ignore[no-untyped-def]
        calls.append(body)
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return FetchResult(result, _json.dumps(invite).encode(), (), ())

    return post, calls


def test_a_share_link_is_resolved_with_an_account_and_used_to_join(
    tmp_path: Path, vault: Vault
) -> None:
    post, calls = share_poster([200])
    app, world = make_app(tmp_path, vault, post_json=post)
    account_id = add_account(app, vault, tmp_path)
    app.set_settings({"server_mode": "private", "private_server": SHARE})
    app.start_run([account_id], 5, keepalive_minutes=0)
    assert wait_until(lambda: bool(world.uris))
    assert "RequestPrivateGame%26placeId%3D777%26linkCode%3Dfeedface12345678" in world.uris[0]
    assert len(calls) == 1
    app.shutdown()


def test_the_last_resolution_is_used_when_roblox_cannot_be_reached(
    tmp_path: Path, vault: Vault
) -> None:
    from altdock.errors import RobloxApiError

    post, _ = share_poster([200, RobloxApiError("Could not reach Roblox: URLError.")])
    app, world = make_app(tmp_path, vault, post_json=post)
    account_id = add_account(app, vault, tmp_path)
    app.set_settings({"server_mode": "private", "private_server": SHARE})
    app.start_run([account_id], 5, keepalive_minutes=0)
    assert wait_until(lambda: bool(world.uris))
    app.stop_run()
    assert wait_until(lambda: not app.is_running())  # stopping takes a moment
    world.pids.clear()
    app.start_run(
        [account_id], 5, keepalive_minutes=0
    )  # e.g. right after a reboot with no internet
    assert wait_until(lambda: len(world.uris) >= 2)
    assert "linkCode%3Dfeedface12345678" in world.uris[1]
    assert any("using the last result" in e["text"] for e in app.events_since(0)["lines"])
    app.shutdown()


def test_an_unresolvable_share_link_with_no_earlier_result_is_an_error(
    tmp_path: Path, vault: Vault
) -> None:
    from altdock.errors import RobloxApiError

    post, _ = share_poster([RobloxApiError("Could not reach Roblox: URLError.")])
    app, _ = make_app(tmp_path, vault, post_json=post)
    account_id = add_account(app, vault, tmp_path)
    with pytest.raises(RobloxApiError, match="Could not reach Roblox"):
        app.start_run(
            [account_id], 5, keepalive_minutes=0, server_mode="private", private_server=SHARE
        )


# ---- Discord alerts ---------------------------------------------------------------------------

HOOK = "https://discord.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz0123456789"


def test_the_webhook_is_stored_sealed_and_never_given_back(tmp_path: Path, vault: Vault) -> None:
    from tests.test_alerts import FakeDiscord

    discord = FakeDiscord()
    app, _ = make_app(tmp_path, vault, alert_sender=discord)
    assert app.alerts_view() == {
        "enabled": False,
        "relaunch": False,
        "has_webhook": False,
        "error": None,
    }
    view = app.set_webhook(f"  {HOOK} ")
    assert view["has_webhook"] is True
    assert "discord" not in json.dumps(app.state()) and "abcdefgh" not in json.dumps(
        app.state()
    )  # never shown
    files = [f for f in tmp_path.rglob("*") if f.is_file()]
    assert files and all(
        b"abcdefghijklmnop" not in f.read_bytes() for f in files
    )  # not on disk as text
    assert app.test_alert() == {
        "ok": True,
        "message": "Test message sent. Check your Discord channel.",
    }
    assert discord.sent[0][0] == HOOK  # but the real URL is what gets used
    assert app.set_webhook("")["has_webhook"] is False  # and it can be removed
    assert app.test_alert() == {"ok": False, "message": "Save a webhook first."}


def test_a_bad_webhook_is_refused_and_changes_nothing(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    app.set_webhook(HOOK)
    for bad in ("https://evil.example/api/webhooks/1/x", "http://discord.com/x", 5):
        with pytest.raises(ValidationError, match="Discord webhook URL"):
            app.set_webhook(bad)
    assert app.alerts_view()["has_webhook"] is True


def test_alerts_follow_the_settings_toggles_and_reach_discord(tmp_path: Path, vault: Vault) -> None:
    from tests.test_alerts import FakeDiscord

    discord = FakeDiscord()
    app, _ = make_app(tmp_path, vault, alert_sender=discord)
    app.set_webhook(HOOK)
    app._alerts.notify("stopped", "Alt_One stopped.")  # alerts are off by default
    app.set_settings({"alerts_enabled": True})
    app._alerts.notify("stopped", "Alt_One stopped.")
    assert discord.event.wait(2.0) and len(discord.sent) == 1
    app.shutdown()


class FakeClock:
    """Time that only moves when the supervisor sleeps, so a 90 second update takes no real time."""

    def __init__(self) -> None:
        self.now = 0.0

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        time.sleep(0.0005)


def test_an_update_is_installed_by_the_first_account_before_the_next_one_starts(
    tmp_path: Path, vault: Vault
) -> None:
    from altdock.settings import PLAYER_EXE

    roblox = tmp_path / "roblox"
    (roblox / "Versions").mkdir(parents=True)
    (roblox / "GlobalBasicSettings_13.xml").write_text(
        '<roblox><int name="FramerateCap">-1</int></roblox>', encoding="utf-8"
    )
    flags = roblox / "Versions" / "version-new" / "ClientSettings" / "ClientAppSettings.json"
    fake = FakeClock()
    state = {"installer_until": None, "second_launch_saw_flags": None, "launches": 0}

    class UpdatingLauncher:
        def __init__(self, world: World) -> None:
            self.world = world

        def launch(self, uri: Secret) -> None:
            state["launches"] += 1  # type: ignore[operator]
            if state["launches"] == 1:
                state["installer_until"] = fake.now + 90  # Roblox starts installing an update
                return
            state["second_launch_saw_flags"] = flags.is_file()
            self.world.pids.add(self.world.next_pid)
            self.world.next_pid += 1

    holder: dict[str, World] = {}

    def list_pids() -> set[int]:
        until = state["installer_until"]
        world = holder["world"]
        if until is not None and fake.now >= until and not world.pids:
            (roblox / "Versions" / "version-new").mkdir()  # the new version is installed...
            (roblox / "Versions" / "version-new" / PLAYER_EXE).write_bytes(b"x")
            world.pids.add(world.next_pid)  # ...and the first client starts
            world.next_pid += 1
        return set(world.pids)

    def installer_running() -> bool:
        until = state["installer_until"]
        return until is not None and fake.now < until

    app, world = make_app(
        tmp_path,
        vault,
        roblox_dir=roblox,
        sleep=fake.sleep,
        clock=fake.clock,
        list_pids=list_pids,
        installer_running=installer_running,
    )
    holder["world"] = world
    app._deps.launcher = UpdatingLauncher(world)  # type: ignore[assignment]
    first = add_account(app, vault, tmp_path, "Alt_One")
    second = add_account(app, vault, tmp_path, "Alt_Two")
    app.set_settings({"fps": 25, "lowres_auto": True})
    app.start_run([first, second], 7, keepalive_minutes=0)
    assert wait_until(lambda: state["launches"] == 2 and len(world.pids) == 2)
    # The second account started only after the update, and after the new folder had the flags.
    assert state["second_launch_saw_flags"] is True
    assert '"DFIntTaskSchedulerTargetFps": 25' in flags.read_text(encoding="utf-8")
    assert any("updating to the latest version" in e["text"] for e in app.events_since(0)["lines"])
    app.shutdown()


def _two_player_versions(roblox: Path) -> tuple[Path, Path, str]:
    import os

    from altdock.settings import PLAYER_EXE

    made = []
    for name, stamp in (
        ("version-aaaaaaaaaaaaaaaa", 1_000_000_000),
        ("version-bbbbbbbbbbbbbbbb", 2_000_000_000),
    ):
        folder = roblox / "Versions" / name
        folder.mkdir(parents=True)
        (folder / PLAYER_EXE).write_bytes(b"x")
        os.utime(folder / PLAYER_EXE, (stamp, stamp))
        made.append(folder)
    command = f'"{made[1]}\\RobloxPlayerLauncher.exe" %1'.replace("/", "\\")
    return made[0], made[1], command


def test_old_roblox_versions_are_removed_when_a_run_starts_if_asked(
    tmp_path: Path, vault: Vault
) -> None:
    roblox = tmp_path / "roblox"
    old, new, command = _two_player_versions(roblox)
    app, _ = make_app(tmp_path, vault, protocol_command=lambda: command)
    account_id = add_account(app, vault, tmp_path)
    assert (
        app.get_settings()["remove_old_versions"] is False
    )  # off by default: Roblox may need them
    app.set_settings({"remove_old_versions": True})
    app.start_run([account_id], 7, keepalive_minutes=0)
    assert wait_until(lambda: app.runner_status()["running"] and not old.exists())
    assert new.is_dir()
    app.shutdown()


def test_old_roblox_versions_are_left_alone_by_default(tmp_path: Path, vault: Vault) -> None:
    roblox = tmp_path / "roblox"
    old, new, command = _two_player_versions(roblox)
    app, _ = make_app(tmp_path, vault, protocol_command=lambda: command)
    account_id = add_account(app, vault, tmp_path)
    app.start_run([account_id], 7, keepalive_minutes=0)
    assert wait_until(lambda: app.runner_status()["running"])
    time.sleep(0.2)
    assert old.is_dir() and new.is_dir()
    app.shutdown()


def test_the_production_channel_is_sent_by_default_and_can_be_switched_off(
    tmp_path: Path, vault: Vault
) -> None:
    app, world = make_app(tmp_path, vault)
    account_id = add_account(app, vault, tmp_path)
    assert app.get_settings()["pin_production"] is True
    app.start_run([account_id], 7, keepalive_minutes=0)
    assert wait_until(lambda: len(world.uris) == 1)
    assert world.uris[0].endswith("+channel:production")
    app.shutdown()
    other = tmp_path / "b"
    other.mkdir()
    app2, world2 = make_app(other, vault)
    account2 = add_account(app2, vault, other)
    app2.set_settings({"pin_production": False})
    app2.start_run([account2], 7, keepalive_minutes=0)
    assert wait_until(lambda: len(world2.uris) == 1)
    assert "channel:" not in world2.uris[0]
    app2.shutdown()


def test_privacy_mode_is_a_saved_on_off_setting(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    assert app.get_settings()["privacy_mode"] is False
    assert app.set_settings({"privacy_mode": True})["privacy_mode"] is True
    assert app.get_settings()["privacy_mode"] is True
    with pytest.raises(ValidationError):
        app.set_settings({"privacy_mode": "yes"})


def test_avatars_are_fetched_once_and_only_for_accounts_with_a_user_id(
    tmp_path: Path, vault: Vault
) -> None:
    calls: list[int] = []

    def fetch_avatar(user_id: int) -> bytes | None:
        calls.append(user_id)
        return b"\x89PNG\r\n\x1a\nimage" if user_id == 77 else None

    app, _ = make_app(tmp_path, vault, fetch_avatar=fetch_avatar, clock=lambda: 1000.0)
    conn = connect(tmp_path / "app.db")
    repo = AccountRepository(conn, vault)
    known = repo.add("Has_Avatar", cookie=FAKE_COOKIE, roblox_user_id=77).id
    unknown = repo.add("No_User_Id", cookie=FAKE_COOKIE).id
    missing = repo.add("Not_Found", cookie=FAKE_COOKIE, roblox_user_id=78).id
    conn.close()
    assert app.avatar_png(known) == b"\x89PNG\r\n\x1a\nimage"
    assert app.avatar_png(known) is not None  # second call comes from the cache
    assert app.avatar_png(unknown) is None
    assert app.avatar_png(missing) is None and app.avatar_png(missing) is None
    assert calls == [77, 78]  # one lookup each, even after a miss
    assert {a["username"]: a["has_avatar"] for a in app.accounts_view()} == {
        "Has_Avatar": True,
        "No_User_Id": False,
        "Not_Found": True,
    }


def test_accounts_keep_the_order_the_user_arranged(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    a, b, c = (
        add_account(app, vault, tmp_path, name) for name in ("Aaa_One", "Bbb_Two", "Ccc_Three")
    )
    names = lambda: [x["username"] for x in app.accounts_view()]  # noqa: E731
    assert names() == ["Aaa_One", "Bbb_Two", "Ccc_Three"]  # alphabetical until arranged
    app.set_account_order([c, a])  # an account left out keeps its place after the listed ones
    assert names() == ["Ccc_Three", "Aaa_One", "Bbb_Two"]
    assert app.ordered_ids([b, a, c]) == [c, a, b]  # runs start top to bottom
    add_account(app, vault, tmp_path, "Ddd_Four")
    assert names()[-1] == "Ddd_Four"  # a new account goes to the bottom
    app.set_account_order([b, 99999, c])  # an id that no longer exists is ignored
    assert names()[:3] == ["Bbb_Two", "Ccc_Three", "Aaa_One"]
    with pytest.raises(ValidationError):
        app.set_account_order([a, a])
    with pytest.raises(ValidationError):
        app.set_account_order("abc")
    assert "account_order" not in app.get_settings()


def test_the_account_view_is_a_saved_choice_of_list_or_cards(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    assert app.get_settings()["account_view"] == "list"
    assert app.set_settings({"account_view": "cards"})["account_view"] == "cards"
    with pytest.raises(ValidationError):
        app.set_settings({"account_view": "grid"})


def test_the_theme_is_a_saved_choice_of_dark_or_light(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    assert app.get_settings()["theme"] == "dark"
    assert app.set_settings({"theme": "light"})["theme"] == "light"
    with pytest.raises(ValidationError):
        app.set_settings({"theme": "sepia"})
