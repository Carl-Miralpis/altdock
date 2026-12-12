from collections.abc import Mapping

import pytest

from altdock.auth.roblox_api import FetchResult
from altdock.errors import LaunchError, MultiInstanceBlockedError
from altdock.multi_instance import MultiInstanceStatus
from altdock.security.secret import Secret
from altdock.services import launch_batch
from altdock.storage.accounts import AccountRepository

OWNED = MultiInstanceStatus(running=True, owned=True)


class World:
    """A fake machine: tracks running Roblox PIDs and launch URIs."""

    def __init__(
        self,
        *,
        existing: set[int] | None = None,
        start_ok: bool = True,
        kill_older: bool = False,
    ) -> None:
        self.kill_older = kill_older  # simulate Roblox closing the previous client
        self.pids: set[int] = set(existing or set())
        self.next_pid = 1001
        self.opened: list[str] = []
        self.start_ok = start_ok
        self.sleeps: list[float] = []
        self.now = 0.0

    def list_pids(self) -> set[int]:
        return set(self.pids)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def clock(self) -> float:
        return self.now


class FakeLauncher:
    def __init__(self, world: World, error: BaseException | None = None) -> None:
        self.world, self.error = world, error

    def launch(self, uri: Secret) -> None:
        if self.error is not None:
            raise self.error
        self.world.opened.append(uri.reveal())
        if self.world.start_ok:
            if self.world.kill_older:
                self.world.pids.clear()
            self.world.pids.add(self.world.next_pid)
            self.world.next_pid += 1


class FakeMulti:
    def __init__(self, status: MultiInstanceStatus = OWNED) -> None:
        self.status = status
        self.enabled = 0
        self.disabled = 0

    def enable(self, timeout: float = 5.0) -> MultiInstanceStatus:
        self.enabled += 1
        return self.status

    def disable(self) -> None:
        self.disabled += 1


def post_ok(_url: str, headers: Mapping[str, str]) -> FetchResult:
    who = headers["Cookie"].split("=", 1)[1]
    return FetchResult(200, b"", (), (("rbx-authentication-ticket", f"TICKET_{who}"),))


def run(accounts: AccountRepository, ids: list[int], world: World, multi: FakeMulti, **kw: object):  # type: ignore[no-untyped-def]
    lines: list[str] = []
    kwargs: dict[str, object] = {
        "multi": multi,
        "list_pids": world.list_pids,
        "post": post_ok,
        "launcher": FakeLauncher(world),
        "sleep": world.sleep,
        "clock": world.clock,
        "emit": lines.append,
    }
    kwargs.update(kw)
    results = launch_batch(accounts, ids, 777, **kwargs)  # type: ignore[arg-type]
    return results, lines


def test_two_accounts_get_their_own_clients(accounts: AccountRepository) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    b = accounts.add("Alt_Two", cookie="C2")
    world, multi = World(), FakeMulti()
    results, lines = run(accounts, [a.id, b.id], world, multi)
    assert [(r.username, r.pid) for r in results] == [("Alt_One", 1001), ("Alt_Two", 1002)]
    assert all(r.ok for r in results)
    assert "gameinfo:TICKET_C1" in world.opened[0] and "gameinfo:TICKET_C2" in world.opened[1]
    assert multi.enabled == 1 and multi.disabled == 1
    assert sum(world.sleeps) == 15.0 and max(world.sleeps) <= 1.0  # 5s delay + 10s settle
    assert any("Launching Alt_One" in line for line in lines)


def test_a_client_that_was_already_running_is_not_mistaken_for_the_new_one(
    accounts: AccountRepository,
) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    world = World(existing={500})
    results, _ = run(accounts, [a.id], world, FakeMulti())
    assert results[0].pid == 1001


def test_blocked_when_another_client_owns_the_lock(accounts: AccountRepository) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    world, multi = World(), FakeMulti(MultiInstanceStatus(running=True, waiting=True))
    with pytest.raises(MultiInstanceBlockedError, match="Close every Roblox"):
        run(accounts, [a.id], world, multi)
    assert world.opened == [] and multi.disabled == 1


def test_multi_instance_failure_is_reported(accounts: AccountRepository) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    multi = FakeMulti(MultiInstanceStatus(error="boom"))
    with pytest.raises(LaunchError, match="boom"):
        run(accounts, [a.id], World(), multi)
    assert multi.disabled == 1


def test_an_expired_session_does_not_stop_the_other_accounts(accounts: AccountRepository) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    b = accounts.add("Alt_Two", cookie="C2")

    def post(url: str, headers: Mapping[str, str]) -> FetchResult:
        if headers["Cookie"].endswith("C1"):
            return FetchResult(401, b"")
        return post_ok(url, headers)

    world = World()
    results, _ = run(accounts, [a.id, b.id], world, FakeMulti(), post=post)
    assert not results[0].ok and "expired" in (results[0].error or "")
    assert results[1].ok and results[1].pid == 1001
    assert len(world.opened) == 1


def test_roblox_that_never_starts_is_reported(accounts: AccountRepository) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    world = World(start_ok=False)
    results, _ = run(accounts, [a.id], world, FakeMulti(), start_timeout=2.0)
    assert results[0].pid is None and "did not start within 2s" in (results[0].error or "")
    assert 1.0 not in world.sleeps  # no settle period (1s steps) when nothing started


def test_unknown_account_ids_are_reported(accounts: AccountRepository) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    results, _ = run(accounts, [999, a.id], World(), FakeMulti())
    assert not results[0].ok and "No account with id 999" in (results[0].error or "")
    assert results[1].ok


def test_account_without_a_session_is_reported(accounts: AccountRepository) -> None:
    a = accounts.add("NoCookie")
    results, _ = run(accounts, [a.id], World(), FakeMulti())
    assert "no stored session" in (results[0].error or "")


def test_multi_instance_is_released_even_on_ctrl_c(accounts: AccountRepository) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    world, multi = World(), FakeMulti()
    with pytest.raises(KeyboardInterrupt):
        run(accounts, [a.id], world, multi, launcher=FakeLauncher(world, KeyboardInterrupt()))
    assert multi.disabled == 1


def test_zero_delay_and_settle_means_no_sleeping(accounts: AccountRepository) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    b = accounts.add("Alt_Two", cookie="C2")
    world = World()
    run(accounts, [a.id, b.id], world, FakeMulti(), delay=0, settle=0)
    assert world.sleeps == []


def test_a_client_that_stops_running_is_reported_with_a_timestamp(
    accounts: AccountRepository,
) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    b = accounts.add("Alt_Two", cookie="C2")
    world = World(kill_older=True)  # launching the second client closes the first
    results, lines = run(accounts, [a.id, b.id], world, FakeMulti())
    assert results[0].ok and results[0].exited_after is not None
    assert results[1].ok and results[1].exited_after is None
    assert any("Alt_One (pid 1001) is no longer running" in line for line in lines)
    assert not any("Alt_Two" in line and "no longer running" in line for line in lines)


def test_multi_instance_status_is_announced(accounts: AccountRepository) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    status = MultiInstanceStatus(running=True, owned=True, held=("mutex", "event"))
    _, lines = run(accounts, [a.id], World(), FakeMulti(status))
    assert lines[0] == "Multi-instance active, holding: mutex, event."


def test_hold_runs_instead_of_the_settle_period_and_releases_afterwards(
    accounts: AccountRepository,
) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    world, multi = World(), FakeMulti()
    seen: list[dict[int, str]] = []

    def hold(monitor: object) -> None:
        seen.append(monitor.tracked)  # type: ignore[attr-defined]
        assert multi.disabled == 0  # still held while holding

    results, _ = run(accounts, [a.id], world, multi, hold=hold)
    assert seen == [{1001: "Alt_One"}]
    assert results[0].ok
    assert 1.0 not in world.sleeps  # no settle period
    assert multi.disabled == 1


def test_hold_is_skipped_when_nothing_started(accounts: AccountRepository) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    called: list[bool] = []
    run(
        accounts,
        [a.id],
        World(start_ok=False),
        FakeMulti(),
        start_timeout=1.0,
        hold=lambda m: called.append(True),
    )
    assert called == []


def test_multi_instance_is_released_if_hold_is_interrupted(accounts: AccountRepository) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    multi = FakeMulti()

    def hold(_monitor: object) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(accounts, [a.id], World(), multi, hold=hold)
    assert multi.disabled == 1


def test_clients_are_closed_while_the_lock_is_still_held(accounts: AccountRepository) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    b = accounts.add("Alt_Two", cookie="C2")
    world, multi = World(), FakeMulti()
    closed: list[list[int]] = []
    lock_held_during_close: list[bool] = []

    def close(pids: object) -> None:
        closed.append(sorted(pids))  # type: ignore[call-overload]
        lock_held_during_close.append(multi.disabled == 0)
        world.pids.clear()

    results, lines = run(accounts, [a.id, b.id], world, multi, hold=lambda m: None, close=close)
    assert closed == [[1001, 1002]]
    assert lock_held_during_close == [True]  # closed first, released afterwards
    assert all(r.closed and r.exited_after is None for r in results)
    assert not any("no longer running" in line for line in lines)
    assert multi.disabled == 1


def test_nothing_is_closed_without_a_hold_or_when_clients_already_exited(
    accounts: AccountRepository,
) -> None:
    a = accounts.add("Alt_One", cookie="C1")
    called: list[bool] = []
    world = World()
    run(accounts, [a.id], world, FakeMulti(), close=lambda p: called.append(True))  # no hold
    assert called == []

    world2 = World()

    def hold(_monitor: object) -> None:
        world2.pids.clear()  # the user closed Roblox themselves

    run(accounts, [a.id], world2, FakeMulti(), hold=hold, close=lambda p: called.append(True))
    assert called == []
