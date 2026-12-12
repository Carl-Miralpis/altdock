import json
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from altdock import __version__
from altdock.__main__ import main
from altdock.auth.capture import CapturedLogin
from altdock.auth.roblox_api import RobloxUser
from altdock.security.secret import Secret
from altdock.security.vault import Vault
from tests.conftest import FAKE_COOKIE


def fake_capture(_browser: Path | None, _timeout: float) -> CapturedLogin:
    return CapturedLogin(cookie=Secret(FAKE_COOKIE), user=RobloxUser(7, "Alt_One", "One"))


def run(argv: list[str], vault: Vault, tmp_path: Path, **kwargs: object) -> int:
    return main(argv, vault=vault, db_path=tmp_path / "t.db", **kwargs)  # type: ignore[arg-type]


def test_doctor_reports_platform(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["doctor"])
    out = capsys.readouterr().out
    assert f"altdock {__version__}" in out
    assert "DPAPI:" in out
    assert code == (0 if sys.platform == "win32" else 1)


def test_accounts_when_empty(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(["accounts"], vault, tmp_path) == 0
    assert "No accounts yet" in capsys.readouterr().out


def test_login_stores_the_account_and_never_prints_the_cookie(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(["login"], vault, tmp_path, capture=fake_capture) == 0
    out = capsys.readouterr().out
    assert "Added Alt_One (id 1)" in out
    assert "FAKEFAKEFAKE" not in out

    assert run(["accounts"], vault, tmp_path) == 0
    listing = capsys.readouterr().out
    assert "Alt_One" in listing and "stored" in listing
    assert "FAKEFAKEFAKE" not in listing


def test_login_again_updates_instead_of_adding(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(["login"], vault, tmp_path, capture=fake_capture)
    capsys.readouterr()
    assert run(["login"], vault, tmp_path, capture=fake_capture) == 0
    assert "Updated session for Alt_One" in capsys.readouterr().out


def _roblox(status: int):  # type: ignore[no-untyped-def]
    def fetch(_url: str, _headers: Mapping[str, str]) -> tuple[int, bytes]:
        return status, json.dumps({"id": 7, "name": "Alt_One"}).encode()

    return fetch


def test_check_reports_valid_and_expired_sessions(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(["login"], vault, tmp_path, capture=fake_capture)
    capsys.readouterr()
    assert run(["check", "1"], vault, tmp_path, fetch=_roblox(200)) == 0
    assert "session valid" in capsys.readouterr().out
    assert run(["check", "1"], vault, tmp_path, fetch=_roblox(401)) == 1
    assert "session expired" in capsys.readouterr().out


def test_remove_deletes_and_missing_ids_fail(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(["login"], vault, tmp_path, capture=fake_capture)
    capsys.readouterr()
    assert run(["remove", "1"], vault, tmp_path) == 0
    assert run(["remove", "1"], vault, tmp_path) == 1
    assert run(["check", "99"], vault, tmp_path, fetch=_roblox(200)) == 1


def test_check_stores_a_rotated_cookie(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from altdock.auth.roblox_api import FetchResult
    from altdock.storage.accounts import AccountRepository
    from altdock.storage.db import connect

    run(["login"], vault, tmp_path, capture=fake_capture)
    capsys.readouterr()

    def fetch(_url: str, _headers: Mapping[str, str]) -> FetchResult:
        body = json.dumps({"id": 7, "name": "Alt_One"}).encode()
        return FetchResult(200, body, (".ROBLOSECURITY=BRAND-NEW-COOKIE; Path=/",))

    assert run(["check", "1"], vault, tmp_path, fetch=fetch) == 0
    out = capsys.readouterr().out
    assert "refreshed" in out and "BRAND-NEW" not in out

    conn = connect(tmp_path / "t.db")
    stored = AccountRepository(conn, vault).get_cookie(1)
    conn.close()
    assert stored is not None and stored.reveal() == "BRAND-NEW-COOKIE"


# ---- launch / running ---------------------------------------------------------------------

from altdock.__main__ import LaunchEnvironment  # noqa: E402
from altdock.auth.roblox_api import FetchResult  # noqa: E402
from altdock.multi_instance import MultiInstanceStatus  # noqa: E402
from altdock.storage.accounts import AccountRepository  # noqa: E402
from altdock.storage.db import connect  # noqa: E402


class World:
    def __init__(self, *, kill_older: bool = False) -> None:
        self.kill_older = kill_older
        self.pids: set[int] = set()
        self.next_pid = 2000
        self.opened: list[str] = []


class FakeLauncher:
    def __init__(self, world: World) -> None:
        self.world = world

    def launch(self, uri: Secret) -> None:
        self.world.opened.append(uri.reveal())
        if self.world.kill_older:
            self.world.pids.clear()
        self.world.pids.add(self.world.next_pid)
        self.world.next_pid += 1


class FakeMulti:
    def __init__(
        self,
        status: MultiInstanceStatus | None = None,
        on_disable: Callable[[], None] | None = None,
    ) -> None:
        self.status = status or MultiInstanceStatus(running=True, owned=True)
        self.disabled = 0
        self.on_disable = on_disable

    def enable(self, timeout: float = 5.0) -> MultiInstanceStatus:
        return self.status

    def disable(self) -> None:
        self.disabled += 1
        if self.on_disable is not None:
            self.on_disable()


def ticket_post(_url: str, headers: Mapping[str, str]) -> FetchResult:
    cookie = headers["Cookie"].split("=", 1)[1]
    who = "".join(ch for ch in cookie if ch.isalnum())[-10:]  # a well-formed ticket
    return FetchResult(200, b"", (), (("rbx-authentication-ticket", f"SECRET_{who}"),))


class FakeInput:
    def __init__(self, *, problem: str | None = None, has_window: bool = True) -> None:
        self.problem, self.has_window = problem, has_window
        self.nudges: list[tuple[int, str]] = []

    def find_window(self, pid: int) -> int | None:
        return pid + 100 if self.has_window else None

    def nudge(self, hwnd: int, action: str) -> str | None:
        self.nudges.append((hwnd, action))
        return self.problem

    def idle_seconds(self) -> float:
        return 1000.0


class NoLogs:
    def snapshot(self) -> frozenset[str]:
        return frozenset()

    def claim(self, before: frozenset[str], since: object = None) -> None:
        return None


def env_for(world: World, **kw: object) -> LaunchEnvironment:
    values: dict[str, object] = {
        "post": ticket_post,
        "launcher": FakeLauncher(world),
        "multi": FakeMulti(),
        "list_pids": lambda: set(world.pids),
        "online": lambda: True,
        "sleep": lambda _s: None,
        "terminate": lambda pid, force: world.pids.discard(pid),
        "input_backend": FakeInput(),
        "logs": NoLogs(),
        "post_start_watch": 0.0,  # the real 12 s watch would only slow these fake-clock tests
    }
    values.update(kw)
    return LaunchEnvironment(**values)  # type: ignore[arg-type]


def add_account(vault: Vault, tmp_path: Path, name: str, cookie: str | None) -> None:
    conn = connect(tmp_path / "t.db")
    AccountRepository(conn, vault).add(name, cookie=cookie)
    conn.close()


def test_launch_starts_roblox_and_never_prints_secrets(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(["login"], vault, tmp_path, capture=fake_capture)
    capsys.readouterr()
    world = World()
    code = run(
        ["launch", "1", "--place", "4242", "--no-hold"], vault, tmp_path, launch_env=env_for(world)
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "Alt_One: running (Roblox pid 2000)" in out and "1 of 1 started, 1 still running" in out
    assert "SECRET_" not in out and "roblox-player" not in out
    assert len(world.opened) == 1 and "placeId%3D4242" in world.opened[0]


def test_launch_several_accounts_and_all(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    add_account(vault, tmp_path, "Alt_Two", "C2")
    add_account(vault, tmp_path, "No_Session", None)
    world = World()
    code = run(
        ["launch", "1", "2", "--place", "9", "--no-hold"],
        vault,
        tmp_path,
        launch_env=env_for(world),
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "2 of 2 started" in out and len(world.opened) == 2

    world2 = World()
    code = run(
        ["launch", "--all", "--place", "9", "--no-hold"],
        vault,
        tmp_path,
        launch_env=env_for(world2),
    )
    assert code == 0
    assert len(world2.opened) == 2  # the account without a session is skipped


def test_launch_needs_an_account(vault: Vault, tmp_path: Path) -> None:
    assert run(["launch", "--place", "9"], vault, tmp_path, launch_env=env_for(World())) == 2


def test_launch_reports_partial_failure_with_exit_code_1(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    world = World()
    code = run(
        ["launch", "1", "77", "--place", "9", "--no-hold"],
        vault,
        tmp_path,
        launch_env=env_for(world),
    )
    out = capsys.readouterr().out
    assert code == 1 and "id 77: FAILED" in out and "1 of 2 started" in out


def test_launch_ticket_only_does_not_start_roblox(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    world = World()
    code = run(
        ["launch", "1", "--place", "9", "--ticket-only"], vault, tmp_path, launch_env=env_for(world)
    )
    assert code == 0 and world.opened == []
    assert "launch ticket obtained" in capsys.readouterr().out


def test_launch_blocked_by_a_running_client(vault: Vault, tmp_path: Path) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    world = World()
    blocked = FakeMulti(MultiInstanceStatus(running=True, waiting=True))
    code = run(
        ["launch", "1", "--place", "9"], vault, tmp_path, launch_env=env_for(world, multi=blocked)
    )
    assert code == 1 and world.opened == []


def test_running_lists_roblox_clients(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["running"], launch_env=env_for(World(), list_pids=lambda: {7, 3})) == 0
    assert "2 Roblox client(s) running: 3, 7" in capsys.readouterr().out
    assert main(["running"], launch_env=env_for(World(), list_pids=lambda: set())) == 0
    assert "No Roblox clients are running." in capsys.readouterr().out


def test_a_client_that_stops_running_is_flagged_and_fails_the_command(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    add_account(vault, tmp_path, "Alt_Two", "C2")
    world = World(kill_older=True)
    code = run(
        ["launch", "1", "2", "--place", "9", "--no-hold"],
        vault,
        tmp_path,
        launch_env=env_for(world),
    )
    out = capsys.readouterr().out
    assert code == 1
    assert "Alt_One: STARTED BUT STOPPED RUNNING" in out
    assert "Alt_Two: running" in out and "2 of 2 started, 1 still running" in out


def test_hold_keeps_the_lock_until_ctrl_c(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    world, multi = World(), FakeMulti()
    ticks: list[float] = []

    def sleep(seconds: float) -> None:
        ticks.append(seconds)
        if len(ticks) == 3:
            raise KeyboardInterrupt

    env = env_for(world, multi=multi, sleep=sleep)
    code = run(["launch", "1", "--place", "9", "--settle", "0"], vault, tmp_path, launch_env=env)
    out = capsys.readouterr().out
    assert code == 0
    assert (
        "Holding multi-instance. Keep this window open" in out and "Releasing multi-instance" in out
    )
    assert multi.disabled == 1  # released on the way out


def test_hold_ends_by_itself_when_every_client_has_exited(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    world = World()

    def sleep(_seconds: float) -> None:
        world.pids.clear()  # the user closes Roblox

    code = run(
        ["launch", "1", "--place", "9"],
        vault,
        tmp_path,
        launch_env=env_for(world, sleep=sleep),
    )
    out = capsys.readouterr().out
    assert "All launched clients have exited" in out
    assert "no longer running" in out
    assert code == 1  # it did stop running during the session


def test_lock_option_maps_to_objects() -> None:
    from altdock.__main__ import _lock_objects

    assert _lock_objects("both") == ("mutex", "event")
    assert _lock_objects("mutex") == ("mutex",)
    assert _lock_objects("event") == ("event",)


def test_clients_closed_by_roblox_after_the_lock_is_released_are_named(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    add_account(vault, tmp_path, "Alt_Two", "C2")
    world = World()
    multi = FakeMulti(on_disable=lambda: world.pids.discard(2001))  # Roblox closes the 2nd client
    code = run(
        ["launch", "1", "2", "--place", "9", "--no-hold"],
        vault,
        tmp_path,
        launch_env=env_for(world, multi=multi),
    )
    out = capsys.readouterr().out
    assert code == 0  # stopping altdock closing extra clients is the expected outcome
    assert "Alt_Two: CLOSED BY ROBLOX when altdock released the lock" in out
    assert "Alt_One: running" in out
    assert "2 of 2 started, 1 still running" in out
    assert "keep altdock running" in out


# ---- run (supervisor) ---------------------------------------------------------------------


def test_run_supervises_until_ctrl_c(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    add_account(vault, tmp_path, "Alt_Two", "C2")
    world, multi = World(), FakeMulti()
    ticks: list[float] = []

    def sleep(seconds: float) -> None:
        ticks.append(seconds)
        if len(ticks) == 5:
            raise KeyboardInterrupt

    code = run(
        ["run", "1", "2", "--place", "9"],
        vault,
        tmp_path,
        launch_env=env_for(world, multi=multi, sleep=sleep),
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "Supervising. Keep this window open" in out
    assert "Alt_One: running (pid 2000)" in out and "Alt_Two: running (pid 2001)" in out
    assert "Stopping..." in out
    assert multi.disabled == 1


def test_run_needs_an_account(vault: Vault, tmp_path: Path) -> None:
    assert run(["run", "--place", "9"], vault, tmp_path, launch_env=env_for(World())) == 2


def test_run_reports_expired_sessions_with_exit_code_1(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    expired = lambda *_: FetchResult(401, b"")  # noqa: E731
    code = run(
        ["run", "1", "--place", "9"], vault, tmp_path, launch_env=env_for(World(), post=expired)
    )
    out = capsys.readouterr().out
    assert code == 1 and "session expired" in out and "Nothing left to supervise" in out


def test_run_no_relaunch_ends_when_the_client_exits(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    world = World()
    code = run(
        ["run", "1", "--place", "9", "--no-relaunch"],
        vault,
        tmp_path,
        launch_env=env_for(world, sleep=lambda _s: world.pids.clear()),
    )
    out = capsys.readouterr().out
    assert code == 0 and "Relaunching is off" in out and "stopped" in out


def test_ctrl_c_during_a_launch_exits_cleanly_and_releases_the_lock(
    vault: Vault, tmp_path: Path
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")

    class Interrupting:
        def launch(self, uri: Secret) -> None:
            raise KeyboardInterrupt

    multi = FakeMulti()
    code = run(
        ["launch", "1", "--place", "9"],
        vault,
        tmp_path,
        launch_env=env_for(World(), launcher=Interrupting(), multi=multi),
    )
    assert code == 130 and multi.disabled == 1


def test_stopping_launch_closes_the_clients_it_started(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    add_account(vault, tmp_path, "Alt_Two", "C2")
    world = World()
    terminated: list[tuple[int, bool]] = []
    ticks: list[float] = []

    def sleep(seconds: float) -> None:
        ticks.append(seconds)
        if len(ticks) == 3:
            raise KeyboardInterrupt  # the user presses Ctrl+C

    def terminate(pid: int, force: bool) -> None:
        terminated.append((pid, force))
        world.pids.discard(pid)

    code = run(
        ["launch", "1", "2", "--place", "9", "--delay", "0"],
        vault,
        tmp_path,
        launch_env=env_for(world, sleep=sleep, terminate=terminate),
    )
    out = capsys.readouterr().out
    assert code == 0
    assert sorted(terminated) == [(2000, False), (2001, False)]  # polite requests only
    assert "Closed 2 Roblox client(s)." in out
    assert "Alt_One: closed by altdock" in out and "Alt_Two: closed by altdock" in out
    assert "2 of 2 started, 0 still running, 2 closed by altdock" in out
    assert "Multi-instance released. Watching" not in out  # nothing left to watch


def test_leave_running_skips_closing(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    world = World()
    terminated: list[int] = []
    ticks: list[float] = []

    def sleep(seconds: float) -> None:
        ticks.append(seconds)
        if len(ticks) == 3:
            raise KeyboardInterrupt

    code = run(
        ["launch", "1", "--place", "9", "--leave-running"],
        vault,
        tmp_path,
        launch_env=env_for(world, sleep=sleep, terminate=lambda p, f: terminated.append(p)),
    )
    out = capsys.readouterr().out
    assert code == 0 and terminated == []
    assert "Multi-instance released. Watching" in out


def test_stopping_run_closes_clients_and_says_so(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    world = World()
    ticks: list[float] = []

    def sleep(seconds: float) -> None:
        ticks.append(seconds)
        if len(ticks) == 4:
            raise KeyboardInterrupt

    code = run(
        ["run", "1", "--place", "9"], vault, tmp_path, launch_env=env_for(world, sleep=sleep)
    )
    out = capsys.readouterr().out
    assert code == 0 and world.pids == set()
    assert "Alt_One: closed by altdock" in out
    assert "altdock closed the Roblox clients it started" in out


def test_run_leave_running_keeps_clients(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    world = World()
    ticks: list[float] = []

    def sleep(seconds: float) -> None:
        ticks.append(seconds)
        if len(ticks) == 4:
            raise KeyboardInterrupt

    code = run(
        ["run", "1", "--place", "9", "--leave-running"],
        vault,
        tmp_path,
        launch_env=env_for(world, sleep=sleep),
    )
    assert code == 0 and world.pids == {2000}
    assert "Roblox closes extra clients once altdock releases the lock" in capsys.readouterr().out


# ---- nudge / lowres / logs / keep-alive options ------------------------------------------


def test_nudge_tests_every_running_client(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeInput()
    env = env_for(World(), input_backend=fake, list_pids=lambda: {7, 3})
    assert main(["nudge"], launch_env=env) == 0
    out = capsys.readouterr().out
    assert "pid 3: nudge sent" in out and "pid 7: nudge sent" in out
    assert fake.nudges == [(103, "space"), (107, "space")]
    assert main(["nudge", "--key", "3"], launch_env=env) == 0
    assert fake.nudges[-1][1] == "3"


def test_nudge_reports_failures_and_no_clients(capsys: pytest.CaptureFixture[str]) -> None:
    failing = env_for(
        World(), input_backend=FakeInput(problem="could not focus"), list_pids=lambda: {7}
    )
    assert main(["nudge"], launch_env=failing) == 1
    assert "FAILED - could not focus" in capsys.readouterr().out
    assert main(["nudge"], launch_env=env_for(World(), list_pids=lambda: set())) == 1
    no_window = env_for(World(), input_backend=FakeInput(has_window=False), list_pids=lambda: {7})
    assert main(["nudge"], launch_env=no_window) == 1
    assert "no window found" in capsys.readouterr().out


def test_lowres_applies_and_restores(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "GlobalBasicSettings_13.xml").write_text(
        '<roblox><int name="FramerateCap">-1</int></roblox>', encoding="utf-8"
    )
    (tmp_path / "Versions" / "version-a").mkdir(parents=True)
    env = env_for(World(), roblox_dir=tmp_path)
    assert main(["lowres", "--fps", "15"], launch_env=env) == 0
    out = capsys.readouterr().out
    assert "FramerateCap=15" in out and "lowres --restore" in out
    assert main(["lowres", "--restore"], launch_env=env) == 0
    assert "restored" in capsys.readouterr().out
    assert "-1" in (tmp_path / "GlobalBasicSettings_13.xml").read_text(encoding="utf-8")


def test_lowres_rejects_a_bad_fps(tmp_path: Path) -> None:
    assert main(["lowres", "--fps", "0"], launch_env=env_for(World(), roblox_dir=tmp_path)) == 1


def test_logs_command_lists_disconnects(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    name = "0.7_20261021T120000Z_Player_ABC_last.log"
    (tmp_path / name).write_text(
        "[FLog::Network] Sending disconnect with reason: 277\n", encoding="utf-8"
    )
    assert main(["logs"], launch_env=env_for(World(), logs_dir=tmp_path)) == 0
    assert "disconnect reasons: [277]" in capsys.readouterr().out
    assert main(["logs"], launch_env=env_for(World(), logs_dir=tmp_path / "none")) == 1


def test_run_keepalive_can_be_turned_off_and_needs_windows_otherwise(
    vault: Vault, tmp_path: Path
) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    ticks: list[float] = []

    def sleep(seconds: float) -> None:
        ticks.append(seconds)
        if len(ticks) == 2:
            raise KeyboardInterrupt

    env = env_for(World(), sleep=sleep, input_backend=None)
    # Off Windows the real input backend can't be created, so a default run reports it...
    if sys.platform != "win32":
        assert run(["run", "1", "--place", "9"], vault, tmp_path, launch_env=env) == 1
    # ...but with keep-alive switched off no input backend is needed.
    ticks.clear()
    assert (
        run(
            ["run", "1", "--place", "9", "--keepalive-minutes", "0"],
            vault,
            tmp_path,
            launch_env=env,
        )
        == 0
    )


def test_probe_ticket_command_prints_a_report_and_stores_a_rotated_cookie(
    vault: Vault, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from unittest import mock

    from altdock.storage.accounts import AccountRepository
    from altdock.storage.db import connect

    add_account(vault, tmp_path, "Alt_One", "C1")
    seen: list[str] = []

    def fake_probe(cookie: Secret, emit: Callable[[str], None]) -> Secret:
        seen.append(cookie.reveal())
        emit("RESULT: the flow works.")
        return Secret("ROTATED")

    with mock.patch("altdock.__main__.probe_ticket", fake_probe):
        assert run(["probe-ticket", "1"], vault, tmp_path) == 0
    assert seen == ["C1"] and "RESULT: the flow works." in capsys.readouterr().out
    conn = connect(tmp_path / "t.db")
    stored = AccountRepository(conn, vault).get_cookie(1)
    conn.close()
    assert stored is not None and stored.reveal() == "ROTATED"
    assert run(["probe-ticket", "99"], vault, tmp_path) == 1


# ---- default command and single instance ---------------------------------------------------


def test_no_arguments_opens_the_ui() -> None:
    from unittest import mock

    with mock.patch("altdock.__main__._cmd_ui", return_value=0) as ui:
        assert main([]) == 0
    assert ui.call_count == 1 and ui.call_args.args[0].command == "ui"


def test_a_second_ui_launch_reopens_the_running_window_instead_of_starting_another(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    from unittest import mock

    with (
        mock.patch("altdock.__main__.data_dir", return_value=tmp_path),
        mock.patch("altdock.__main__.reopen_existing", return_value="http://127.0.0.1:5/?boot=x"),
        mock.patch("altdock.__main__.focus_ui_window", return_value=False),
        mock.patch("altdock.__main__.open_app_window") as opened,
        mock.patch("altdock.__main__.AppService") as app_service,
    ):
        assert main(["ui"]) == 0
    assert "reopening its window" in capsys.readouterr().out
    opened.assert_called_once()  # the window had been closed, so a new one is opened
    app_service.assert_not_called()  # no second server, so no second fight over Roblox's lock


def test_a_second_ui_launch_brings_the_open_window_to_the_front(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    from unittest import mock

    with (
        mock.patch("altdock.__main__.data_dir", return_value=tmp_path),
        mock.patch("altdock.__main__.reopen_existing", return_value="http://127.0.0.1:5/?boot=x"),
        mock.patch("altdock.__main__.focus_ui_window", return_value=True),
        mock.patch("altdock.__main__.open_app_window") as opened,
        mock.patch("altdock.__main__.AppService") as app_service,
    ):
        assert main(["ui"]) == 0
    assert "brought its window to the front" in capsys.readouterr().out
    opened.assert_not_called()  # no extra window
    app_service.assert_not_called()


def test_quit_asks_the_running_altdock_to_stop(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    from unittest import mock

    with mock.patch("altdock.__main__.data_dir", return_value=tmp_path):
        with mock.patch("altdock.__main__.quit_existing", return_value=True):
            assert main(["quit"]) == 0
        assert "shutting down" in capsys.readouterr().out
        with mock.patch("altdock.__main__.quit_existing", return_value=False):
            assert main(["quit"]) == 1
        assert "not running" in capsys.readouterr().out


def test_a_windowed_build_without_a_console_still_works() -> None:
    from altdock.__main__ import _ensure_standard_streams

    saved = sys.stdout, sys.stderr
    sys.stdout = sys.stderr = None  # type: ignore[assignment]
    try:
        assert _ensure_standard_streams() is True  # it had to provide them
        print("this would crash without a console")
        assert main(["running"], launch_env=env_for(World())) == 0
    finally:
        sys.stdout, sys.stderr = saved
    assert _ensure_standard_streams() is False  # a normal console needs no help


def test_run_defaults_are_the_pointer_proof_input_every_eight_minutes() -> None:
    from altdock.__main__ import _build_parser

    args = _build_parser().parse_args(["run", "1", "--place", "9"])
    assert args.keepalive_minutes == 8.0 and args.keepalive_key == "space"
    assert _build_parser().parse_args(["nudge"]).key == "space"
    assert (
        _build_parser()
        .parse_args(["run", "1", "--place", "9", "--keepalive-key", "X"])
        .keepalive_key
        == "x"
    )
    with pytest.raises(SystemExit):  # an unsupported key is refused up front
        _build_parser().parse_args(["nudge", "--key", "esc"])


def test_windows_command_arranges_every_running_client(capsys: pytest.CaptureFixture[str]) -> None:
    from tests.test_window_manager import FakeApi

    api = FakeApi({10: 100, 20: 200})
    env = env_for(World(), windows_api=api, list_pids=lambda: {20, 10})
    assert main(["windows", "tile"], launch_env=env) == 0
    assert "Tiled 2 of 2 window(s)." in capsys.readouterr().out
    assert main(["windows", "minimize"], launch_env=env) == 0
    assert api.minimized == {100, 200}
    assert main(["windows", "restore"], launch_env=env) == 0
    assert main(["windows", "next"], launch_env=env) == 0
    assert "pid 10 is in front." in capsys.readouterr().out


def test_windows_command_with_no_clients_fails_politely(capsys: pytest.CaptureFixture[str]) -> None:
    from tests.test_window_manager import FakeApi

    env = env_for(World(), windows_api=FakeApi({}), list_pids=lambda: set())
    assert main(["windows", "tile"], launch_env=env) == 1
    assert "No altdock clients" in capsys.readouterr().out


def test_autostart_command_reports_and_changes_the_setting(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from tests.test_autostart import FakeRegistry

    registry = FakeRegistry()
    env = env_for(World(), registry=registry)
    assert (
        main(["autostart"], launch_env=env) == 0
        and "Start with Windows: off" in capsys.readouterr().out
    )
    assert (
        main(["autostart", "on"], launch_env=env) == 0
        and "Start with Windows: on" in capsys.readouterr().out
    )
    assert "altdock" in registry.values
    assert main(["autostart", "off"], launch_env=env) == 0 and registry.values == {}


def test_a_background_start_while_already_running_does_nothing_quietly(tmp_path: Path) -> None:
    from unittest import mock

    with (
        mock.patch("altdock.__main__.data_dir", return_value=tmp_path),
        mock.patch("altdock.__main__.reopen_existing", return_value="http://127.0.0.1:5/?boot=x"),
        mock.patch("altdock.__main__.focus_ui_window") as focus,
        mock.patch("altdock.__main__.open_app_window") as opened,
        mock.patch("altdock.__main__.AppService") as app_service,
    ):
        assert main(["ui", "--background"]) == 0
    focus.assert_not_called() and opened.assert_not_called() and app_service.assert_not_called()


def test_run_with_a_private_server_joins_it(vault: Vault, tmp_path: Path) -> None:
    add_account(vault, tmp_path, "Alt_One", "C1")
    world = World()
    ticks: list[float] = []

    def sleep(seconds: float) -> None:
        ticks.append(seconds)
        if len(ticks) == 3:
            raise KeyboardInterrupt

    code = run(
        [
            "run",
            "1",
            "--place",
            "9",
            "--server-mode",
            "private",
            "--private-server",
            "0123456789abcdef",
        ],
        vault,
        tmp_path,
        launch_env=env_for(world, sleep=sleep),
    )
    assert (
        code == 0
        and "RequestPrivateGame" in world.opened[0]
        and "linkCode%3D0123456789abcdef" in world.opened[0]
    )
    assert (
        run(
            ["run", "1", "--place", "9", "--server-mode", "private", "--private-server", "nope"],
            vault,
            tmp_path,
            launch_env=env_for(World()),
        )
        == 1
    )  # a bad link is refused up front


def test_run_resolves_a_share_link_for_a_private_server(vault: Vault, tmp_path: Path) -> None:
    import json as _json

    from altdock.auth.roblox_api import FetchResult

    add_account(vault, tmp_path, "Alt_One", "C1")
    invite = {
        "privateServerInviteData": {
            "status": "Valid",
            "placeId": 777,
            "linkCode": "feedface12345678",
        }
    }
    world = World()
    ticks: list[float] = []

    def sleep(seconds: float) -> None:
        ticks.append(seconds)
        if len(ticks) == 3:
            raise KeyboardInterrupt

    env = env_for(
        world,
        sleep=sleep,
        post_json=lambda url, headers, body: FetchResult(200, _json.dumps(invite).encode(), (), ()),
    )
    link = "https://www.roblox.com/share?code=5706bd423bc9fd4db1be47001c603e57&type=Server"
    assert (
        run(
            ["run", "1", "--place", "9", "--server-mode", "private", "--private-server", link],
            vault,
            tmp_path,
            launch_env=env,
        )
        == 0
    )
    assert "RequestPrivateGame%26placeId%3D777%26linkCode%3Dfeedface12345678" in world.opened[0]
