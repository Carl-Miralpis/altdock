from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from altdock.auth.roblox_api import FetchResult
from altdock.errors import MultiInstanceBlockedError
from altdock.keepalive import KeepAlivePolicy
from altdock.multi_instance import MultiInstanceStatus
from altdock.roblox_logs import LogEvent
from altdock.security.secret import Secret
from altdock.servers import PrivateServer
from altdock.storage.accounts import AccountRepository
from altdock.supervisor import (
    CLOSED,
    EXPIRED,
    FAILED,
    RESTARTING,
    RUNNING,
    STOPPED,
    ClientState,
    RestartPolicy,
    ServerPolicy,
    Supervisor,
)

OWNED = MultiInstanceStatus(running=True, owned=True, held=("mutex", "event"))


class Sim:
    """A fake machine with a simulated clock and scheduled events (crashes, etc.)."""

    def __init__(self) -> None:
        self.now = 0.0
        self.pids: set[int] = set()
        self.next_pid = 1000
        self.events: list[tuple[float, Callable[[], None]]] = []
        self.launch_times: list[float] = []
        self.uris: list[str] = []
        self.start_flags: list[bool] = []  # per launch: does Roblox actually start?
        self.expired = False
        self.on_launch: Callable[[int], None] | None = None
        self.interrupt_at: float | None = None

    def clock(self) -> float:
        return self.now

    def list_pids(self) -> set[int]:
        return set(self.pids)

    def at(self, when: float, action: Callable[[], None]) -> None:
        self.events.append((when, action))

    def sleep(self, seconds: float) -> None:
        if self.interrupt_at is not None and self.now + seconds >= self.interrupt_at:
            self.interrupt_at = None
            raise KeyboardInterrupt
        self.now += seconds
        due = sorted((e for e in self.events if e[0] <= self.now), key=lambda e: e[0])
        self.events = [e for e in self.events if e[0] > self.now]
        for _, action in due:
            action()

    def post(self, _url: str, _headers: Mapping[str, str]) -> FetchResult:
        if self.expired:
            return FetchResult(401, b"")
        return FetchResult(200, b"", (), (("rbx-authentication-ticket", "TICKET_1"),))


class FakeLauncher:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim

    def launch(self, uri: Secret) -> None:
        sim = self.sim
        sim.launch_times.append(sim.now)
        sim.uris.append(uri.reveal())
        starts = sim.start_flags.pop(0) if sim.start_flags else True
        if starts:
            pid = sim.next_pid
            sim.next_pid += 1
            sim.pids.add(pid)
            if sim.on_launch is not None:
                sim.on_launch(pid)


class FakeMulti:
    def __init__(self, status: MultiInstanceStatus = OWNED) -> None:
        self.status = status
        self.disabled = 0

    def enable(self, timeout: float = 5.0) -> MultiInstanceStatus:
        return self.status

    def disable(self) -> None:
        self.disabled += 1


def build(
    accounts: AccountRepository,
    names: list[str],
    sim: Sim,
    multi: FakeMulti | None = None,
    close: Callable[..., None] | None = None,
    extra: dict[str, object] | None = None,
    **policy: object,
) -> tuple[Supervisor, list[str], FakeMulti, list[int]]:
    ids = [accounts.add(name, cookie=f"C_{name}").id for name in names]
    lines: list[str] = []
    multi = multi or FakeMulti()
    extras = dict(extra or {})
    launcher = extras.pop("launcher", None) or FakeLauncher(sim)
    supervisor = Supervisor(
        accounts,
        ids,
        777,
        multi=multi,
        list_pids=sim.list_pids,
        post=sim.post,
        launcher=launcher,  # type: ignore[arg-type]
        policy=RestartPolicy(**policy),  # type: ignore[arg-type]
        tick=2.0,
        start_timeout=5.0,
        sleep=sim.sleep,
        clock=sim.clock,
        emit=lines.append,
        close=close,
        **extras,  # type: ignore[arg-type]
    )
    return supervisor, lines, multi, ids


def run_until(supervisor: Supervisor, sim: Sim, limit: float) -> dict[int, ClientState]:
    states = supervisor.run(should_stop=lambda: sim.now >= limit)
    return {s.account_id: s for s in states}


def test_launches_every_account_with_a_gap_between_launches(accounts: AccountRepository) -> None:
    sim = Sim()
    supervisor, lines, multi, ids = build(accounts, ["Alt_One", "Alt_Two"], sim)
    states = run_until(supervisor, sim, 10)
    assert [states[i].status for i in ids] == [RUNNING, RUNNING]
    assert [states[i].pid for i in ids] == [1000, 1001]
    assert sim.launch_times[1] - sim.launch_times[0] >= 5.0
    assert multi.disabled == 1
    assert lines[0].endswith("Multi-instance active, holding: mutex, event.")


def test_a_client_that_exits_is_relaunched_after_a_backoff(accounts: AccountRepository) -> None:
    sim = Sim()
    supervisor, lines, _, ids = build(accounts, ["Alt_One", "Alt_Two"], sim)
    sim.at(20, lambda: sim.pids.discard(1000))
    states = run_until(supervisor, sim, 60)
    one, two = states[ids[0]], states[ids[1]]
    assert one.status == RUNNING and one.total_restarts == 1
    assert one.pid not in (None, 1000)
    assert two.status == RUNNING and two.pid == 1001 and two.total_restarts == 0
    assert any("no longer running" in line for line in lines)
    assert any("Relaunching in 5s (restart 1/5)" in line for line in lines)
    assert sim.launch_times[-1] >= 25  # waited out the 5s backoff


def test_a_crash_loop_is_given_up_on(accounts: AccountRepository) -> None:
    sim = Sim()
    sim.on_launch = lambda pid: sim.at(sim.now + 3, lambda: sim.pids.discard(pid))
    supervisor, lines, _, ids = build(accounts, ["Alt_One"], sim, max_restarts=2)
    states = run_until(supervisor, sim, 2000)
    assert states[ids[0]].status == FAILED
    assert len(sim.launch_times) == 3  # the first launch plus two restarts
    assert any("Giving up after 2 restarts" in line for line in lines)
    assert lines[-1].endswith("Nothing left to supervise.")


def test_backoff_grows_with_repeated_failures(accounts: AccountRepository) -> None:
    sim = Sim()
    sim.on_launch = lambda pid: sim.at(sim.now + 3, lambda: sim.pids.discard(pid))
    supervisor, lines, _, _ = build(accounts, ["Alt_One"], sim, max_restarts=3)
    run_until(supervisor, sim, 2000)
    delays = [
        line.split("Relaunching in ")[1].split("s")[0] for line in lines if "Relaunching in" in line
    ]
    assert delays == ["5", "10", "20"]


def test_an_expired_session_is_not_retried(accounts: AccountRepository) -> None:
    sim = Sim()
    supervisor, lines, _, ids = build(accounts, ["Alt_One"], sim)
    sim.at(15, lambda: setattr(sim, "expired", True))
    sim.at(20, lambda: sim.pids.discard(1000))
    states = run_until(supervisor, sim, 500)
    assert states[ids[0]].status == EXPIRED
    assert len(sim.launch_times) == 1  # no relaunch attempt after the session expired...
    assert any("session expired" in line for line in lines)


def test_roblox_failing_to_start_is_retried(accounts: AccountRepository) -> None:
    sim = Sim()
    sim.start_flags = [False, True]  # the first launch never produces a client
    supervisor, lines, _, ids = build(accounts, ["Alt_One"], sim)
    states = run_until(supervisor, sim, 60)
    assert states[ids[0]].status == RUNNING and states[ids[0]].total_restarts == 1
    assert any("did not start within 5s" in line for line in lines)


def test_relaunching_can_be_turned_off(accounts: AccountRepository) -> None:
    sim = Sim()
    supervisor, lines, _, ids = build(accounts, ["Alt_One"], sim, enabled=False)
    sim.at(20, lambda: sim.pids.discard(1000))
    states = run_until(supervisor, sim, 500)
    assert states[ids[0]].status == STOPPED
    assert len(sim.launch_times) == 1
    assert lines[-1].endswith("Nothing left to supervise.")


def test_a_client_that_ran_for_a_long_time_gets_a_clean_slate(accounts: AccountRepository) -> None:
    sim = Sim()
    supervisor, _, _, ids = build(accounts, ["Alt_One"], sim, max_restarts=1, stable_after=30.0)
    sim.at(100, lambda: sim.pids.discard(1000))  # ran 100s: stable
    sim.at(200, lambda: sim.pids.discard(1001))  # ran ~90s: stable again
    states = run_until(supervisor, sim, 300)
    assert states[ids[0]].status == RUNNING
    assert states[ids[0]].total_restarts == 2  # would have failed at max_restarts=1 otherwise


def test_simultaneous_exits_are_relaunched_one_at_a_time(accounts: AccountRepository) -> None:
    sim = Sim()
    supervisor, _, _, ids = build(accounts, ["Alt_One", "Alt_Two"], sim)
    sim.at(30, lambda: sim.pids.clear())  # both clients die at once
    states = run_until(supervisor, sim, 120)
    assert all(states[i].status == RUNNING for i in ids)
    relaunches = [t for t in sim.launch_times if t >= 30]
    assert len(relaunches) == 2 and relaunches[1] - relaunches[0] >= 5.0


def test_ctrl_c_stops_cleanly_and_releases_the_lock(accounts: AccountRepository) -> None:
    sim = Sim()
    supervisor, lines, multi, ids = build(accounts, ["Alt_One"], sim)
    sim.interrupt_at = 40
    states = {s.account_id: s for s in supervisor.run()}
    assert states[ids[0]].status == RUNNING
    assert multi.disabled == 1
    assert any("Stopping" in line for line in lines)


def test_blocked_by_a_running_client(accounts: AccountRepository) -> None:
    sim = Sim()
    blocked = FakeMulti(MultiInstanceStatus(running=True, waiting=True))
    supervisor, _, multi, _ = build(accounts, ["Alt_One"], sim, multi=blocked)
    with pytest.raises(MultiInstanceBlockedError):
        supervisor.run()
    assert sim.launch_times == [] and multi.disabled == 1


def test_restarting_is_a_visible_state_between_attempts(accounts: AccountRepository) -> None:
    sim = Sim()
    supervisor, _, _, ids = build(accounts, ["Alt_One"], sim)
    sim.at(20, lambda: sim.pids.clear())
    states = run_until(supervisor, sim, 24)  # exit noticed, backoff not yet over
    assert states[ids[0]].status == RESTARTING


def test_stopping_closes_running_clients_before_releasing_the_lock(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    multi = FakeMulti()
    closed: list[tuple[list[int], bool]] = []

    def close(pids: object) -> None:
        closed.append((sorted(pids), multi.disabled == 0))  # type: ignore[call-overload]
        sim.pids.clear()

    supervisor, lines, _, ids = build(
        accounts, ["Alt_One", "Alt_Two"], sim, multi=multi, close=close
    )
    sim.interrupt_at = 40
    states = {s.account_id: s for s in supervisor.run()}
    assert closed == [([1000, 1001], True)]  # closed while the lock was still held
    assert all(states[i].status == CLOSED for i in ids)
    assert multi.disabled == 1
    assert any("Closing the Roblox clients altdock started" in line for line in lines)


def test_only_running_clients_are_closed(accounts: AccountRepository) -> None:
    sim = Sim()
    sim.start_flags = [True, False] + [False] * 20  # the second account never starts
    closed: list[list[int]] = []
    supervisor, _, _, ids = build(
        accounts, ["Alt_One", "Alt_Two"], sim, close=lambda pids: closed.append(sorted(pids))
    )
    sim.interrupt_at = 30
    supervisor.run()
    assert closed == [[1000]]


def test_without_a_close_function_clients_are_left_alone(accounts: AccountRepository) -> None:
    sim = Sim()
    supervisor, _, _, ids = build(accounts, ["Alt_One"], sim)
    sim.interrupt_at = 30
    states = {s.account_id: s for s in supervisor.run()}
    assert states[ids[0]].status == RUNNING


def test_a_second_ctrl_c_while_closing_still_releases_the_lock(accounts: AccountRepository) -> None:
    sim = Sim()

    def close(_pids: object) -> None:
        raise KeyboardInterrupt

    supervisor, lines, multi, _ = build(accounts, ["Alt_One"], sim, close=close)
    sim.interrupt_at = 30
    supervisor.run()
    assert multi.disabled == 1
    assert any("Interrupted while closing" in line for line in lines)


# ---- keep-alive ---------------------------------------------------------------------------


class FakeInput:
    def __init__(self, sim: Sim, *, idle: float = 1000.0, problem: str | None = None) -> None:
        self.sim, self.idle, self.problem = sim, idle, problem
        self.has_window = True
        self.nudges: list[tuple[float, int, str]] = []

    def find_window(self, pid: int) -> int | None:
        return pid + 100 if self.has_window else None

    def nudge(self, hwnd: int, action: str) -> str | None:
        self.nudges.append((self.sim.now, hwnd, action))
        return self.problem

    def idle_seconds(self) -> float:
        return self.idle


KA = KeepAlivePolicy(interval=100.0, jitter=0.0, max_defer=30.0, defer_step=10.0)


def ka_extra(fake: FakeInput, **more: object) -> dict[str, object]:
    return {"keepalive": KA, "input_backend": fake, "rng": lambda: 0.5, **more}


def test_each_client_is_nudged_about_once_per_interval(accounts: AccountRepository) -> None:
    sim = Sim()
    fake = FakeInput(sim)
    supervisor, lines, _, _ = build(accounts, ["Alt_One", "Alt_Two"], sim, extra=ka_extra(fake))
    run_until(supervisor, sim, 260)
    by_client: dict[int, list[float]] = {}
    for when, hwnd, _action in fake.nudges:
        by_client.setdefault(hwnd, []).append(when)
    assert sorted(by_client) == [1100, 1101] and all(len(t) == 2 for t in by_client.values())
    assert all(100 <= t[0] < 110 and 200 <= t[1] < 220 for t in by_client.values())
    assert any("keep-alive nudge sent" in line for line in lines)
    assert all(action == "space" for _, _, action in fake.nudges)


def test_an_exited_client_is_not_nudged_while_it_waits_to_relaunch(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    fake = FakeInput(sim)
    supervisor, _, _, _ = build(accounts, ["Alt_One"], sim, extra=ka_extra(fake))
    sim.at(50, lambda: sim.pids.discard(1000))
    run_until(supervisor, sim, 105)
    assert [hwnd for _, hwnd, _ in fake.nudges] == []  # the old pid was never nudged


def test_the_nudge_waits_while_you_are_active_but_not_forever(accounts: AccountRepository) -> None:
    sim = Sim()
    fake = FakeInput(sim, idle=1.0)  # the user is busy the whole time
    supervisor, _, _, _ = build(accounts, ["Alt_One"], sim, extra=ka_extra(fake))
    run_until(supervisor, sim, 200)
    assert len(fake.nudges) == 1
    assert fake.nudges[0][0] >= 130  # 100s interval + 30s of deferral


def test_a_failed_nudge_is_reported_and_retried(accounts: AccountRepository) -> None:
    sim = Sim()
    fake = FakeInput(sim, problem="could not bring the Roblox window to the front")
    supervisor, lines, _, _ = build(accounts, ["Alt_One"], sim, extra=ka_extra(fake))
    run_until(supervisor, sim, 200)
    assert len(fake.nudges) == 2 and fake.nudges[1][0] - fake.nudges[0][0] >= 60
    assert any("keep-alive failed (could not bring" in line for line in lines)


def test_a_missing_window_is_reported(accounts: AccountRepository) -> None:
    sim = Sim()
    fake = FakeInput(sim)
    fake.has_window = False
    supervisor, lines, _, _ = build(accounts, ["Alt_One"], sim, extra=ka_extra(fake))
    run_until(supervisor, sim, 110)
    assert fake.nudges == [] and any("no window found" in line for line in lines)


# ---- disconnect detection from logs -------------------------------------------------------


class FakeTailer:
    def __init__(self, *batches: list[LogEvent]) -> None:
        self.batches = list(batches)
        self.path = Path("0.7_20261021T100000Z_Player_FAKE1_last.log")

    def poll(self) -> list[LogEvent]:
        return self.batches.pop(0) if self.batches else []


class FakeLogs:
    def __init__(self, *tailers: FakeTailer | None) -> None:
        self.tailers = list(tailers)
        self.since_values: list[object] = []
        self.snapshots = 0

    def snapshot(self) -> frozenset[str]:
        self.snapshots += 1
        return frozenset()

    def claim(self, before: frozenset[str], since: object = None) -> FakeTailer | None:
        self.since_values.append(since)
        return self.tailers.pop(0) if self.tailers else None


def closer(sim: Sim, closed: list[int]) -> Callable[..., None]:
    def close(pids: object) -> None:
        for pid in pids:  # type: ignore[attr-defined]
            closed.append(pid)
            sim.pids.discard(pid)

    return close


def test_a_disconnected_client_is_closed_and_relaunched(accounts: AccountRepository) -> None:
    sim = Sim()
    closed: list[int] = []
    logs = FakeLogs(FakeTailer([], [], [LogEvent("disconnect", 277)]), FakeTailer())
    supervisor, lines, _, ids = build(
        accounts,
        ["Alt_One"],
        sim,
        close=closer(sim, closed),
        extra={"logs": logs, "log_interval": 2.0, "close_on_stop": False},
    )
    states = run_until(supervisor, sim, 100)
    assert closed == [1000]  # the stuck client was closed...
    assert states[ids[0]].status == RUNNING and states[ids[0]].pid == 1001  # ...and replaced
    assert states[ids[0]].total_restarts == 1
    assert any("disconnected from the game (reason 277: Lost connection" in line for line in lines)
    assert any("Disconnected (reason 277). Relaunching in 5s" in line for line in lines)


def test_ignored_disconnect_codes_do_not_trigger_a_relaunch(accounts: AccountRepository) -> None:
    sim = Sim()
    closed: list[int] = []
    logs = FakeLogs(FakeTailer([LogEvent("disconnect", 0)]))
    supervisor, _, _, ids = build(
        accounts,
        ["Alt_One"],
        sim,
        close=closer(sim, closed),
        extra={
            "logs": logs,
            "log_interval": 2.0,
            "ignore_codes": frozenset({0}),
            "close_on_stop": False,
        },
    )
    states = run_until(supervisor, sim, 60)
    assert closed == [] and states[ids[0]].pid == 1000


def test_a_missing_log_file_is_reported_once(accounts: AccountRepository) -> None:
    sim = Sim()
    supervisor, lines, _, _ = build(
        accounts, ["Alt_One"], sim, extra={"logs": FakeLogs(), "log_interval": 2.0}
    )
    run_until(supervisor, sim, 200)  # the search now lasts 120 s
    assert sum("no Roblox log file found" in line for line in lines) == 1


class LateLogs:
    """A client's Roblox log only appears ``appear_at`` seconds in (a busy machine)."""

    def __init__(self, sim: Sim, appear_at: float) -> None:
        self.sim, self.appear_at = sim, appear_at

    def snapshot(self) -> frozenset[str]:
        return frozenset()

    def claim(self, before: frozenset[str], since: object = None) -> FakeTailer | None:
        return FakeTailer([]) if self.sim.now >= self.appear_at else None


def test_a_log_that_appears_a_minute_late_is_still_found(accounts: AccountRepository) -> None:
    sim = Sim()
    supervisor, lines, _, ids = build(
        accounts,
        ["Alt_One"],
        sim,
        extra={"logs": LateLogs(sim, appear_at=70.0), "log_interval": 2.0},
    )
    states = run_until(supervisor, sim, 150)
    assert states[ids[0]].tailer is not None
    assert not any("no Roblox log file found" in line for line in lines)


def test_without_a_close_function_a_disconnect_is_only_reported(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    logs = FakeLogs(FakeTailer([LogEvent("disconnect", 277)]))
    supervisor, lines, _, ids = build(
        accounts, ["Alt_One"], sim, extra={"logs": logs, "log_interval": 2.0}
    )
    states = run_until(supervisor, sim, 60)
    assert states[ids[0]].pid == 1000 and states[ids[0]].status == RUNNING
    assert any("close that window by hand" in line for line in lines)


def test_close_on_stop_false_leaves_clients_running(accounts: AccountRepository) -> None:
    sim = Sim()
    closed: list[int] = []
    supervisor, _, _, ids = build(
        accounts, ["Alt_One"], sim, close=closer(sim, closed), extra={"close_on_stop": False}
    )
    sim.interrupt_at = 30
    states = {s.account_id: s for s in supervisor.run()}
    assert closed == [] and states[ids[0]].status == RUNNING


def test_each_client_watches_the_log_of_its_own_launch(accounts: AccountRepository) -> None:
    sim = Sim()
    logs = FakeLogs(FakeTailer(), FakeTailer(), FakeTailer())
    supervisor, lines, _, _ = build(
        accounts,
        ["Alt_One", "Alt_Two", "Alt_Three"],
        sim,
        extra={"logs": logs, "log_interval": 2.0},
    )
    run_until(supervisor, sim, 60)
    assert sum("watching 0.7_" in line for line in lines) == 3
    # Every claim carries that account's own launch time, which is what keeps them apart.
    launch_times = [v for v in logs.since_values if v is not None]
    assert len(set(launch_times)) >= 1 and all(hasattr(v, "year") for v in launch_times)


def test_the_logs_own_words_are_shown_when_a_client_disconnects(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    closed: list[int] = []
    event = LogEvent("disconnect", 277, ("Connection lost to server", "Server is shutting down"))
    logs = FakeLogs(FakeTailer([event]), FakeTailer())
    supervisor, lines, _, _ = build(
        accounts,
        ["Alt_One"],
        sim,
        close=closer(sim, closed),
        extra={"logs": logs, "log_interval": 2.0, "close_on_stop": False},
    )
    run_until(supervisor, sim, 40)
    assert any("log: Connection lost to server" in line for line in lines)
    assert any("log: Server is shutting down" in line for line in lines)


def test_a_client_that_ran_20_minutes_does_not_escalate_the_restart_delay(
    accounts: AccountRepository,
) -> None:
    """From a real log: disconnects exactly 20 min apart used to wait 10s, 30s, 60s, 120s..."""
    sim = Sim()
    closed: list[int] = []
    drop = LogEvent("disconnect", 285)
    # Each client's log is quiet for 599 polls (2 s apart, ~20 minutes), then reports a disconnect.
    logs = FakeLogs(*[FakeTailer(*([[]] * 599 + [[drop]])) for _ in range(4)])
    supervisor, lines, _, _ = build(
        accounts,
        ["Alt_One"],
        sim,
        close=closer(sim, closed),
        extra={"logs": logs, "log_interval": 2.0, "close_on_stop": False},
    )
    run_until(supervisor, sim, 1250 * 3 + 100)
    relaunches = [line for line in lines if "Relaunching in" in line]
    assert len(relaunches) == 3  # three 20-minute disconnects
    assert all("Relaunching in 5s (restart 1/5)" in line for line in relaunches)


def test_the_configured_keep_alive_action_is_what_gets_sent(accounts: AccountRepository) -> None:
    sim = Sim()
    fake = FakeInput(sim)
    policy = KeepAlivePolicy(interval=100.0, jitter=0.0, action="3")
    supervisor, _, _, _ = build(
        accounts,
        ["Alt_One"],
        sim,
        extra={"keepalive": policy, "input_backend": fake, "rng": lambda: 0.5},
    )
    run_until(supervisor, sim, 150)
    assert [key for _, _, key in fake.nudges] == ["3"]


def test_a_disconnect_that_should_not_be_answered_stops_the_client_instead_of_relaunching(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    closed: list[int] = []
    logs = FakeLogs(FakeTailer([LogEvent("disconnect", 273)]))  # "joined from another device"
    supervisor, lines, _, ids = build(
        accounts,
        ["Alt_One"],
        sim,
        close=closer(sim, closed),
        extra={"logs": logs, "log_interval": 2.0, "close_on_stop": False},
    )
    states = run_until(supervisor, sim, 200)
    assert states[ids[0]].status == STOPPED and "another device" in (states[ids[0]].error or "")
    assert (
        closed == [1000] and len(sim.launch_times) == 1
    )  # the error window is closed, no relaunch
    assert any("not relaunching" in line for line in lines)
    assert lines[-1].endswith("Nothing left to supervise.")


def test_undocumented_disconnect_codes_are_still_retried(accounts: AccountRepository) -> None:
    sim = Sim()
    closed: list[int] = []
    logs = FakeLogs(FakeTailer([LogEvent("disconnect", 999)]), FakeTailer())
    supervisor, lines, _, ids = build(
        accounts,
        ["Alt_One"],
        sim,
        close=closer(sim, closed),
        extra={"logs": logs, "log_interval": 2.0, "close_on_stop": False},
    )
    states = run_until(supervisor, sim, 100)
    assert states[ids[0]].status == RUNNING and len(sim.launch_times) == 2
    assert any("Disconnect code 999 is not documented" in line for line in lines)


# ---- internet outages --------------------------------------------------------------------


def test_an_outage_does_not_use_up_restarts_and_clients_return_when_it_ends(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    supervisor, lines, _, ids = build(
        accounts, ["Alt_One"], sim, extra={"online": lambda: not 15 <= sim.now < 100}
    )
    sim.at(20, lambda: sim.pids.clear())  # the Wi-Fi drop kills the client at t=20
    states = run_until(supervisor, sim, 200)
    assert sim.launch_times[0] == 0 and len(sim.launch_times) == 2 and sim.launch_times[1] >= 100
    assert (
        states[ids[0]].status == RUNNING and states[ids[0]].total_restarts == 1
    )  # the outage cost nothing
    assert sum("No internet connection" in line for line in lines) == 1
    assert sum("Internet connection is back" in line for line in lines) == 1


def test_a_start_with_no_internet_waits_instead_of_failing(accounts: AccountRepository) -> None:
    sim = Sim()
    supervisor, lines, _, ids = build(
        accounts, ["Alt_One"], sim, extra={"online": lambda: sim.now >= 30}
    )
    states = run_until(supervisor, sim, 80)
    assert sim.launch_times and sim.launch_times[0] >= 30
    assert states[ids[0]].status == RUNNING and states[ids[0]].total_restarts == 0
    assert not any("did not start" in line or "Giving up" in line for line in lines)


# ---- same server / private server --------------------------------------------------------

JOB = "0a1b2c3d-1111-2222-3333-444455556666"
JOINED = LogEvent("joined", 0, job_id=JOB, place_id=555)


def server_run(
    accounts: AccountRepository,
    sim: Sim,
    tailers: list[FakeTailer],
    policy: ServerPolicy,
    until: float = 300,
):  # type: ignore[no-untyped-def]
    closed: list[int] = []
    supervisor, lines, _, _ = build(
        accounts,
        ["Alt_One"],
        sim,
        close=closer(sim, closed),
        extra={
            "logs": FakeLogs(*tailers),
            "log_interval": 2.0,
            "close_on_stop": False,
            "server": policy,
        },
    )
    run_until(supervisor, sim, until)
    return lines


def test_after_an_idle_kick_the_client_rejoins_the_same_server(accounts: AccountRepository) -> None:
    sim = Sim()
    lines = server_run(
        accounts,
        sim,
        [FakeTailer([JOINED], [], [LogEvent("disconnect", 278)]), FakeTailer()],
        ServerPolicy(mode="same"),
    )
    assert f"gameId%3D{JOB}" not in sim.uris[0]  # the first launch lets Roblox pick
    assert f"RequestGame%26placeId%3D555%26gameId%3D{JOB}" in sim.uris[1]  # then the same server
    assert any("rejoining the same server (0a1b2c3d)" in line for line in lines)


def test_after_a_server_shutdown_it_takes_a_new_server(accounts: AccountRepository) -> None:
    sim = Sim()
    lines = server_run(
        accounts,
        sim,
        [FakeTailer([JOINED], [LogEvent("disconnect", 274)]), FakeTailer()],  # "server shut down"
        ServerPolicy(mode="same"),
    )
    assert "gameId" not in sim.uris[1]  # that server is gone, so a new one
    assert any("not available; joining a new one" in line for line in lines)


def test_it_gives_up_on_a_server_that_keeps_failing_after_two_tries(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    drop = LogEvent("disconnect", 278)
    server_run(
        accounts,
        sim,
        [FakeTailer([JOINED], [drop]), FakeTailer([drop]), FakeTailer([drop]), FakeTailer()],
        ServerPolicy(mode="same", change_after=2),
    )
    assert ["gameId" in uri for uri in sim.uris[:4]] == [False, True, True, False]


def test_a_private_server_is_used_for_every_launch(accounts: AccountRepository) -> None:
    sim = Sim()
    policy = ServerPolicy(mode="private", private=PrivateServer("0123456789abcdef", 888))
    server_run(accounts, sim, [FakeTailer([LogEvent("disconnect", 278)]), FakeTailer()], policy)
    assert len(sim.uris) >= 2
    assert all(
        "RequestPrivateGame%26placeId%3D888%26linkCode%3D0123456789abcdef" in u for u in sim.uris
    )


def test_the_default_mode_never_asks_for_a_specific_server(accounts: AccountRepository) -> None:
    sim = Sim()
    server_run(
        accounts,
        sim,
        [FakeTailer([JOINED], [LogEvent("disconnect", 278)]), FakeTailer()],
        ServerPolicy(),
    )
    assert len(sim.uris) >= 2 and not any("gameId" in u or "linkCode" in u for u in sim.uris)


# ---- alerts ----------------------------------------------------------------------------------


def alert_log(accounts: AccountRepository, sim: Sim, until: float, names=("Alt_One",), **kwargs):  # type: ignore[no-untyped-def]
    events: list[tuple[str, str]] = []
    extra = {"notify": lambda kind, text: events.append((kind, text)), **kwargs.pop("extra", {})}
    supervisor, _, _, _ = build(accounts, list(names), sim, extra=extra, **kwargs)
    run_until(supervisor, sim, until)
    return events


def test_an_expired_session_raises_an_alert(accounts: AccountRepository) -> None:
    sim = Sim()
    sim.at(15, lambda: setattr(sim, "expired", True))
    sim.at(20, lambda: sim.pids.discard(1000))
    events = alert_log(accounts, sim, 500)
    assert [k for k, _ in events] == ["relaunch", "expired"]
    assert "Alt_One's Roblox session expired" in events[1][1]


def test_giving_up_raises_an_alert_and_every_relaunch_is_reported(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    sim.on_launch = lambda pid: sim.at(sim.now + 3, lambda: sim.pids.discard(pid))
    events = alert_log(accounts, sim, 2000, max_restarts=2)
    assert [k for k, _ in events] == ["relaunch", "relaunch", "gave_up"]
    assert "gave up after 2 restarts" in events[-1][1]


def test_being_stopped_by_another_device_raises_an_alert(accounts: AccountRepository) -> None:
    sim = Sim()
    logs = FakeLogs(FakeTailer([LogEvent("disconnect", 273)]))
    events = alert_log(
        accounts,
        sim,
        200,
        close=closer(sim, []),
        extra={"logs": logs, "log_interval": 2.0, "close_on_stop": False},
    )
    expected = "Alt_One was stopped: This account joined from another device. "
    expected += "Start it again when ready."
    assert events == [("stopped", expected)]


def test_only_a_long_internet_outage_raises_an_alert(accounts: AccountRepository) -> None:
    def scenario(name: str, outage: int) -> list[tuple[str, str]]:
        sim = Sim()
        sim.at(20, lambda: sim.pids.clear())  # the drop that makes it try (and fail) to relaunch
        return alert_log(
            accounts,
            sim,
            1500,
            names=(name,),
            extra={"online": lambda: not 15 <= sim.now < 15 + outage},
        )

    long_outage = scenario("Alt_Long", 400)  # a real outage
    assert [k for k, _ in long_outage if k != "relaunch"] == ["internet"]
    assert "down for" in next(t for k, t in long_outage if k == "internet")
    assert [k for k, _ in scenario("Alt_Blip", 30) if k != "relaunch"] == []  # a blip is not news


# ---- Roblox updating: clients closed together, and the installer ------------------------------


def test_clients_closed_together_are_waited_for_not_counted_as_crashes(
    accounts: AccountRepository,
) -> None:
    """From a real log: four clients died in the same two seconds, then relaunched in 5 s, again."""
    sim = Sim()
    supervisor, lines, _, ids = build(accounts, ["Mass_A", "Mass_B", "Mass_C"], sim)
    sim.at(40, lambda: sim.pids.clear())  # Roblox closes everything at once (an update)
    states = run_until(supervisor, sim, 300)
    assert all(states[i].status == RUNNING and states[i].total_restarts == 0 for i in ids)
    relaunches = sim.launch_times[3:]
    assert len(relaunches) == 3 and min(relaunches) >= 70  # 40 s plus the 30 s cooldown
    assert any("closed 3 clients at once" in line for line in lines)


def test_a_single_client_closing_is_still_an_ordinary_crash(accounts: AccountRepository) -> None:
    sim = Sim()
    supervisor, lines, _, ids = build(accounts, ["Solo_A", "Solo_B"], sim)
    sim.at(40, lambda: sim.pids.discard(1000))  # only one of the two exits
    states = run_until(supervisor, sim, 200)
    assert states[ids[0]].total_restarts == 1 and states[ids[1]].total_restarts == 0
    assert not any("at once" in line for line in lines)


def test_repeated_mass_closures_pause_longer_and_raise_an_alert(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    events: list[tuple[str, str]] = []
    supervisor, lines, _, ids = build(
        accounts,
        ["Rep_A", "Rep_B"],
        sim,
        extra={"notify": lambda kind, text: events.append((kind, text))},
    )
    for when in (40, 120, 200):  # each after the previous batch has been relaunched
        sim.at(when, lambda: sim.pids.clear())
    states = run_until(supervisor, sim, 900)
    assert [kind for kind, _ in events] == ["update"] and "keeps closing every client" in events[0][
        1
    ]
    assert max(sim.launch_times) >= 500  # the third closure (about 200 s) pauses for 300 s
    assert all(states[i].status == RUNNING and states[i].total_restarts == 0 for i in ids)


def test_launches_wait_for_roblox_to_finish_installing(accounts: AccountRepository) -> None:
    sim = Sim()
    supervisor, lines, _, ids = build(
        accounts, ["Inst_A"], sim, extra={"updating": lambda: sim.now < 40}
    )
    states = run_until(supervisor, sim, 120)
    assert sim.launch_times[0] >= 40  # nothing was launched while the installer was open
    assert states[ids[0]].status == RUNNING and states[ids[0]].total_restarts == 0
    assert sum("installing an update" in line for line in lines) == 1  # said once, not every 5 s


def test_a_stuck_installer_is_waited_for_a_while_then_reported(accounts: AccountRepository) -> None:
    sim = Sim()
    events: list[tuple[str, str]] = []
    supervisor, _, _, _ = build(
        accounts,
        ["Stuck_A"],
        sim,
        extra={"updating": lambda: True, "notify": lambda kind, text: events.append((kind, text))},
    )
    run_until(supervisor, sim, 400)
    assert 240 <= sim.launch_times[0] < 320  # it waited about 4 minutes, then launched anyway
    assert [kind for kind, _ in events] == ["update"] and "error window" in events[0][1]


def test_a_stuck_installer_is_closed_after_four_minutes_and_launching_continues(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    events: list[tuple[str, str]] = []
    closed: list[int] = []
    installer_alive = [True]

    def close() -> list[int]:
        installer_alive[0] = False  # the stuck installer is gone
        closed.append(1)
        return [4321]

    supervisor, lines, _, ids = build(
        accounts,
        ["Kill_A"],
        sim,
        extra={
            "updating": lambda: installer_alive[0],
            "close_installer": close,
            "notify": lambda kind, text: events.append((kind, text)),
        },
    )
    states = run_until(supervisor, sim, 400)
    assert closed == [1]  # closed exactly once
    assert 240 <= sim.launch_times[0] < 320 and states[ids[0]].status == RUNNING
    assert any("Closed it (1 process(es))" in line for line in lines)
    assert [k for k, _ in events] == ["update"] and "closed it" in events[0][1]


def test_a_normal_update_is_never_interrupted(accounts: AccountRepository) -> None:
    sim = Sim()
    closed: list[int] = []
    supervisor, _, _, ids = build(
        accounts,
        ["Slow_A"],
        sim,
        extra={
            "updating": lambda: sim.now < 150,
            "close_installer": lambda: closed.append(1) or [],
        },
    )
    states = run_until(supervisor, sim, 300)
    assert closed == [] and sim.launch_times[0] >= 150  # it just waited for the update to finish
    assert states[ids[0]].status == RUNNING


# ---- Roblox updates: update first, then launch everything on the new version ------------------


class UpdatingLauncher(FakeLauncher):
    """The first launch makes Roblox install an update: its client only appears when the
    installer has finished. Later launches start straight away (the version is current)."""

    def __init__(self, sim: Sim, update_seconds: float, helper_only: bool = False) -> None:
        super().__init__(sim)
        self.update_seconds = update_seconds
        self.helper_only = helper_only  # the installer is just the short-lived launch helper
        self.installer_until = 0.0
        self.first = True

    def installer_running(self) -> bool:
        return self.sim.now < self.installer_until

    def launch(self, uri: Secret) -> None:
        sim = self.sim
        if not self.first:
            super().launch(uri)
            return
        self.first = False
        sim.launch_times.append(sim.now)
        sim.uris.append(uri.reveal())
        self.installer_until = sim.now + self.update_seconds
        pid = sim.next_pid
        sim.next_pid += 1
        sim.at(self.installer_until, lambda: sim.pids.add(pid))


def test_the_first_account_updates_roblox_and_the_others_launch_after_it(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    launcher = UpdatingLauncher(sim, update_seconds=90)
    refreshed: list[float] = []
    supervisor, lines, _, ids = build(
        accounts,
        ["Upd_A", "Upd_B", "Upd_C"],
        sim,
        extra={
            "launcher": launcher,
            "updating": launcher.installer_running,
            "after_update": lambda: refreshed.append(len(sim.launch_times)),
        },
    )
    states = run_until(supervisor, sim, 200)
    # Exactly one launch while the installer ran (start_timeout is only 5 s here): no relaunch
    # on top of it, no counted restart.
    assert sim.launch_times[0] == 0 and sim.launch_times[1] >= 90 + 8
    assert len(sim.launch_times) == 3
    assert all(states[i].status == RUNNING and states[i].total_restarts == 0 for i in ids)
    assert refreshed == [1]  # refreshed once, when only the first account had been launched
    assert any("updating to the latest version" in line for line in lines)
    assert any("Starting the other 2 account(s)" in line for line in lines)


def test_a_normal_launch_helper_is_not_mistaken_for_an_update(accounts: AccountRepository) -> None:
    sim = Sim()
    launcher = UpdatingLauncher(sim, update_seconds=4)  # gone in 4 s: just the launch helper
    refreshed: list[float] = []
    supervisor, lines, _, ids = build(
        accounts,
        ["Help_A", "Help_B"],
        sim,
        extra={
            "launcher": launcher,
            "updating": launcher.installer_running,
            "after_update": lambda: refreshed.append(sim.now),
        },
        post_start_watch=6.0,
    )
    states = run_until(supervisor, sim, 60)
    assert refreshed == [] and not any("updating to the latest" in line for line in lines)
    assert not any("switch" in line for line in lines)  # nothing was closed: not a switch
    assert sim.launch_times[1] - sim.launch_times[0] < 20  # no settling delay
    assert all(states[i].status == RUNNING for i in ids)


def test_a_slow_update_that_keeps_progressing_is_never_closed(accounts: AccountRepository) -> None:
    sim = Sim()
    launcher = UpdatingLauncher(sim, update_seconds=600)  # far longer than the 4 minute limit
    closed: list[int] = []
    supervisor, _, _, ids = build(
        accounts,
        ["Slow_U"],
        sim,
        extra={
            "launcher": launcher,
            "updating": launcher.installer_running,
            "progress": lambda: int(sim.now),  # something changes all the time: downloading
            "close_installer": lambda: closed.append(1) or [1],
        },
    )
    states = run_until(supervisor, sim, 700)
    assert closed == [] and states[ids[0]].status == RUNNING
    assert states[ids[0]].total_restarts == 0 and len(sim.launch_times) == 1


def test_an_installer_that_stops_progressing_is_closed_and_the_launch_retried(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    launcher = UpdatingLauncher(sim, update_seconds=10_000)  # an error window, nobody clicks OK
    events: list[tuple[str, str]] = []
    closed: list[int] = []

    def close() -> list[int]:
        closed.append(1)
        launcher.installer_until = 0.0  # the stuck installer is gone
        return [4321]

    supervisor, lines, _, ids = build(
        accounts,
        ["Frozen_A"],
        sim,
        extra={
            "launcher": launcher,
            "updating": launcher.installer_running,
            "progress": lambda: "unchanged",
            "close_installer": close,
            "notify": lambda kind, text: events.append((kind, text)),
        },
    )
    states = run_until(supervisor, sim, 400)
    assert closed == [1]
    assert states[ids[0]].status == RUNNING and len(sim.launch_times) == 2
    assert sim.launch_times[1] >= 240  # it waited the full no-progress time first
    assert any("Closed it (1 process(es))" in line for line in lines)
    assert any("installer got stuck" in line for line in lines)  # an honest reason, not a timeout
    assert [kind for kind, _ in events if kind == "update"] == ["update"]


def test_no_update_is_waited_for_longer_than_the_hard_limit(accounts: AccountRepository) -> None:
    sim = Sim()
    launcher = UpdatingLauncher(sim, update_seconds=10_000)
    closed: list[int] = []

    def close() -> list[int]:
        closed.append(1)
        launcher.installer_until = 0.0
        return [1]

    supervisor, _, _, _ = build(
        accounts,
        ["Cap_A"],
        sim,
        extra={
            "launcher": launcher,
            "updating": launcher.installer_running,
            "progress": lambda: int(sim.now),  # always "progressing", but it never ends
            "close_installer": close,
        },
        update_timeout=300.0,
    )
    run_until(supervisor, sim, 500)
    assert closed == [1] and 300 <= sim.launch_times[1] < 330


def test_stopping_works_in_the_middle_of_an_update(accounts: AccountRepository) -> None:
    sim = Sim()
    launcher = UpdatingLauncher(sim, update_seconds=10_000)
    supervisor, _, multi, _ = build(
        accounts,
        ["Stop_A", "Stop_B"],
        sim,
        extra={
            "launcher": launcher,
            "updating": launcher.installer_running,
            "progress": lambda: int(sim.now),
        },
    )
    run_until(supervisor, sim, 50)
    assert sim.now < 80 and multi.disabled == 1  # it did not wait out the update
    assert len(sim.launch_times) == 1  # and never started the second account


def test_progress_also_protects_an_update_that_was_already_running_before_launching(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    closed: list[int] = []
    supervisor, _, _, ids = build(
        accounts,
        ["Pre_A"],
        sim,
        extra={
            "updating": lambda: sim.now < 600,
            "progress": lambda: int(sim.now),
            "close_installer": lambda: closed.append(1) or [1],
        },
    )
    states = run_until(supervisor, sim, 700)
    assert closed == [] and sim.launch_times[0] >= 600 and states[ids[0]].status == RUNNING


def test_old_versions_are_cleaned_up_once_before_the_first_launch(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    calls: list[float] = []

    def prepare() -> list[str]:
        calls.append(sim.now)
        assert not sim.launch_times  # nothing launched yet
        return ["version-aaa", "version-bbb"]

    supervisor, lines, _, _ = build(accounts, ["Prep_A", "Prep_B"], sim, extra={"prepare": prepare})
    run_until(supervisor, sim, 20)
    assert calls == [0.0]
    assert any("Removed 2 old Roblox version folder(s)" in line for line in lines)


def test_a_failing_clean_up_never_stops_the_launch(accounts: AccountRepository) -> None:
    sim = Sim()

    def prepare() -> list[str]:
        raise OSError("access denied")

    supervisor, lines, _, ids = build(accounts, ["Prep_C"], sim, extra={"prepare": prepare})
    states = run_until(supervisor, sim, 20)
    assert states[ids[0]].status == RUNNING
    assert any("Could not remove old Roblox versions" in line for line in lines)


class SwitchingLauncher(FakeLauncher):
    """Launching certain accounts makes Roblox switch builds 5 s after their client started: its
    installer runs for 4 s and then every client is closed (what the log from a real machine shows).
    """

    def __init__(
        self,
        sim: Sim,
        lines: list[str],
        culprits: set[str],
        kills: bool = True,
        times: int = 99,
        relaunch: bool = False,
    ) -> None:
        super().__init__(sim)
        self.lines, self.culprits, self.kills, self.times_left = lines, culprits, kills, times
        self.relaunch = relaunch  # Roblox's updater restarts the account that started the update
        self.windows: list[tuple[float, float]] = []

    def installer_running(self) -> bool:
        return any(a <= self.sim.now < b for a, b in self.windows)

    def launch(self, uri: Secret) -> None:
        super().launch(uri)
        who = next(line for line in reversed(self.lines) if "Launching " in line)
        if self.times_left > 0 and any(f"Launching {name}..." in who for name in self.culprits):
            self.times_left -= 1
            start, end = self.sim.now + 5, self.sim.now + 9
            self.windows.append((start, end))
            if self.kills:
                self.sim.at(end, self.sim.pids.clear)
            if self.relaunch:
                self.sim.at(end + 3, self._restart_client)

    def _restart_client(self) -> None:
        self.sim.pids.add(self.sim.next_pid)
        self.relaunched = getattr(self, "relaunched", []) + [self.sim.next_pid]
        self.sim.next_pid += 1


def _switching(
    accounts: AccountRepository,
    culprits: set[str],
    names: list[str],
    kills: bool = True,
    times: int = 99,
    logs: object = None,
    relaunch: bool = False,
    **kw: object,
) -> tuple[Supervisor, list[str], Sim, list[int], list[tuple[str, str]]]:
    sim = Sim()
    launcher = SwitchingLauncher(sim, [], culprits, kills, times, relaunch)
    events: list[tuple[str, str]] = []
    extra: dict[str, object] = {
        "launcher": launcher,
        "updating": launcher.installer_running,
        "notify": lambda kind, text: events.append((kind, text)),
    }
    if logs is not None:
        extra["logs"] = logs
    supervisor, real_lines, _, ids = build(accounts, names, sim, extra=extra, **kw)
    launcher.lines = real_lines  # so the launcher can see which account "Launching X..." is for
    supervisor.test_launcher = launcher  # type: ignore[attr-defined]
    return supervisor, real_lines, sim, ids, events


def test_a_launch_that_makes_roblox_switch_builds_is_handled_not_a_pile_of_crashes(
    accounts: AccountRepository,
) -> None:
    names = ["Sw_Aaa", "Sw_Bbb", "Sw_Ccc"]
    supervisor, lines, sim, ids, events = _switching(accounts, {"Sw_Bbb"}, names, times=1)
    states = run_until(supervisor, sim, 300)
    # Everything ends up running, and none of it was counted as a crash.
    assert all(states[i].status == RUNNING and states[i].total_restarts == 0 for i in ids)
    assert any("made Roblox switch to a different version" in line for line in lines)
    assert not any("is no longer running" in line for line in lines)
    # The closed clients came back one at a time, and the account that caused it came back last.
    launched = [line.split("Launching ")[1][:6] for line in lines if "Launching " in line]
    # A, then B (which switches Roblox and closes both); A and B come straight back, B last,
    # before any new account (C) is started.
    assert launched == ["Sw_Aaa", "Sw_Bbb", "Sw_Aaa", "Sw_Bbb", "Sw_Ccc"]
    assert states[ids[1]].switch_triggers == 1 and states[ids[0]].switch_triggers == 0


def test_endless_switching_stops_launching_instead_of_looping(
    accounts: AccountRepository,
) -> None:
    names = ["Sw_Aaa", "Sw_Bbb", "Sw_Ccc"]
    supervisor, lines, sim, ids, events = _switching(accounts, {"Sw_Bbb"}, names)
    states = run_until(supervisor, sim, 2000)
    assert any("switched versions 8 times in a row" in line for line in lines)
    assert [k for k, _ in events if k == "stopped"] == ["stopped"]
    assert len([line for line in lines if "Launching " in line]) < 20  # bounded, not a loop
    # Accounts are never blamed individually: those not yet started are simply left stopped.
    assert all(states[i].status in (RUNNING, STOPPED) for i in ids)
    assert not any("will not be launched again" in line for line in lines)


def test_the_client_roblox_restarts_after_an_update_is_kept_not_launched_twice(
    accounts: AccountRepository,
) -> None:
    # Logs are looked at in this order: A, B (wrong build), the client Roblox restarted for B
    # (right build), then A again and C.
    logs = VerdictLogs(sequence=[True, False, True, True, True])
    names = ["Sw_Aaa", "Sw_Bbb", "Sw_Ccc"]
    supervisor, lines, sim, ids, _ = _switching(
        accounts, {"Sw_Bbb"}, names, times=1, relaunch=True, logs=logs
    )
    states = run_until(supervisor, sim, 300)
    launched = [line.split("Launching ")[1][:6] for line in lines if "Launching " in line]
    # B started the update and Roblox restarted B itself: B is launched once, not twice, and
    # only A (closed by the installer) comes back, before C.
    assert launched == ["Sw_Aaa", "Sw_Bbb", "Sw_Aaa", "Sw_Ccc"]
    restarted = supervisor.test_launcher.relaunched[0]  # type: ignore[attr-defined]
    assert states[ids[1]].pid == restarted and states[ids[1]].status == RUNNING
    assert any(
        "Roblox restarted this account on the new version by itself" in line for line in lines
    )
    assert all(states[i].status == RUNNING and states[i].total_restarts == 0 for i in ids)
    assert supervisor._switch_streak == 0
    assert logs.claims == 5
    # the kept client was checked, found current, and not mistaken for another wrong build
    assert sum("this client runs Roblox" in line for line in lines) == 1


def test_which_folder_windows_starts_roblox_from_is_logged_when_it_changes(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    folders = iter(["version-aaa", "version-aaa", "version-bbb"])
    supervisor, lines, _, _ = build(
        accounts,
        ["Han_Aaa", "Han_Bbb", "Han_Ccc"],
        sim,
        extra={"handler": lambda: next(folders)},
    )
    run_until(supervisor, sim, 30)
    notes = [line for line in lines if "Windows starts Roblox from" in line]
    assert [n.split("from ")[1] for n in notes] == ["version-aaa.", "version-bbb."]


def test_an_installer_that_closes_nothing_is_not_counted_against_the_account(
    accounts: AccountRepository,
) -> None:
    supervisor, lines, sim, ids, _ = _switching(
        accounts, {"Sw_Aaa"}, ["Sw_Aaa", "Sw_Bbb"], kills=False
    )
    states = run_until(supervisor, sim, 120)
    assert all(states[i].status == RUNNING and states[i].switch_triggers == 0 for i in ids)
    assert not any("switch to a different version" in line for line in lines)


def test_launches_can_ask_roblox_for_the_production_channel(accounts: AccountRepository) -> None:
    sim = Sim()
    supervisor, _, _, _ = build(
        accounts, ["Chan_A", "Chan_B"], sim, extra={"channel": "production"}
    )
    run_until(supervisor, sim, 20)
    assert len(sim.uris) == 2 and all(u.endswith("+channel:production") for u in sim.uris)
    other = Sim()
    supervisor, _, _, _ = build(accounts, ["Chan_C"], other)
    run_until(supervisor, other, 10)
    assert "channel:" not in other.uris[0]  # off by default: the old behaviour


class ClueTailer:
    path = Path("0.748.685.7480021_20261119T164543Z_Player_AB12C_last.log")

    def poll(self) -> list[object]:
        return []

    def version_clues(self) -> list[str]:
        return ["[FLog::Network] RccVersion 0.748.0.7481526 differs from the client's"]


class ClueLogs:
    def snapshot(self) -> frozenset[str]:
        return frozenset()

    def claim(self, before: frozenset[str], since: object = None) -> ClueTailer:
        return ClueTailer()


def test_a_switch_shows_what_the_closed_client_wrote_about_versions(
    accounts: AccountRepository,
) -> None:
    supervisor, lines, sim, ids, _ = _switching(
        accounts, {"Sw_Aaa"}, ["Sw_Aaa", "Sw_Bbb"], times=1, logs=ClueLogs()
    )
    run_until(supervisor, sim, 200)
    assert any("that client was Roblox build 0.748.685.7480021" in line for line in lines)
    assert any("log: [FLog::Network] RccVersion 0.748.0.7481526" in line for line in lines)


class VerdictTailer:
    """A client log that says whether the client is on the build its channel wants."""

    def __init__(self, current: bool) -> None:
        self.current = current
        self.build = "0.748.685.7480021" if not current else "0.748.0.7481526"
        self.path = Path(f"{self.build}_20261120T081915Z_Player_8D082_last.log")

    def poll(self) -> list[object]:
        return []

    def is_current(self) -> bool:
        return self.current

    def version_response(self) -> str:
        return "0.748.0.7481526"

    def wanted_folder(self) -> str:
        return "version-2c6fd5e09aaf4cfa"

    def version_clues(self) -> list[str]:
        return ["[FLog::UpdateController] version response for channel production"]


class VerdictLogs:
    def __init__(self, sequence: list[bool] | None = None) -> None:
        self.next_current = True
        self.sequence = list(sequence or [])  # one verdict per claim, in order, if given
        self.claims = 0

    def snapshot(self) -> frozenset[str]:
        return frozenset()

    def claim(self, before: frozenset[str], since: object = None) -> VerdictTailer:
        self.claims += 1
        return VerdictTailer(self.sequence.pop(0) if self.sequence else self.next_current)


def test_a_client_whose_log_says_it_is_current_is_not_held_up(accounts: AccountRepository) -> None:
    sim, logs = Sim(), VerdictLogs()
    launcher = UpdatingLauncher(sim, update_seconds=0)
    supervisor, lines, _, ids = build(
        accounts,
        ["Cur_Aaa", "Cur_Bbb", "Cur_Ccc"],
        sim,
        extra={"launcher": launcher, "updating": launcher.installer_running, "logs": logs},
    )
    states = run_until(supervisor, sim, 40)
    # No 20 second watch per account: they start one gap (5 s) apart.
    assert sim.launch_times[2] - sim.launch_times[0] <= 12
    assert all(states[i].status == RUNNING and states[i].tailer is not None for i in ids)


def test_logs_are_found_while_launching_not_only_afterwards(accounts: AccountRepository) -> None:
    """Launching many accounts takes minutes; a client's log must be claimed at launch, or the
    30 second window closes and its disconnects are never noticed."""
    sim, logs = Sim(), VerdictLogs()
    names = [f"Many_{n:03d}" for n in range(8)]
    supervisor, lines, _, ids = build(
        accounts, names, sim, extra={"updating": lambda: False, "logs": logs}
    )
    states = run_until(supervisor, sim, 200)
    assert logs.claims == 8 and all(states[i].tailer is not None for i in ids)
    assert not any("no Roblox log file found" in line for line in lines)


def test_a_client_whose_log_says_a_switch_is_coming_is_announced_and_handled(
    accounts: AccountRepository,
) -> None:
    sim, logs = Sim(), VerdictLogs()
    lines: list[str] = []
    launcher = SwitchingLauncher(sim, lines, {"Sw_Bbb"}, times=1)
    original = launcher.launch

    def launch(uri: Secret) -> None:
        who = next(line for line in reversed(lines) if "Launching " in line)
        logs.next_current = not ("Sw_Bbb" in who and launcher.times_left > 0)
        original(uri)

    launcher.launch = launch  # type: ignore[method-assign]
    supervisor, real_lines, _, ids = build(
        accounts,
        ["Sw_Aaa", "Sw_Bbb", "Sw_Ccc"],
        sim,
        extra={"launcher": launcher, "updating": launcher.installer_running, "logs": logs},
    )
    lines.extend(real_lines)
    launcher.lines = real_lines
    lines = real_lines
    states = run_until(supervisor, sim, 300)
    assert any(
        "Sw_Bbb: this client runs Roblox 0.748.685.7480021 but its channel wants" in line
        for line in real_lines
    )
    assert all(states[i].status == RUNNING and states[i].total_restarts == 0 for i in ids)


def test_roblox_windows_altdock_is_not_tracking_are_reported_once(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    sim.pids.add(9999)  # a black window, or one started by hand
    supervisor, lines, _, _ = build(accounts, ["Str_Aaa", "Str_Bbb"], sim)
    run_until(supervisor, sim, 30)
    notes = [line for line in lines if "not tracking" in line]
    assert len(notes) == 1 and "pid 9999" in notes[0]


class FakeDirect:
    """Stands in for DirectLauncher: records what the supervisor tells it."""

    def __init__(self, active: bool = True) -> None:
        self._active = active
        self.targets: list[str | None] = []
        self.disabled = 0

    @property
    def active(self) -> bool:
        return self._active

    def set_target(self, folder: str | None) -> None:
        self.targets.append(folder)

    def disable(self) -> None:
        self.disabled += 1
        self._active = False

    def why_inactive(self) -> str | None:
        return None if self._active else "test reason"


def test_the_production_folder_is_learned_from_a_clients_own_log(
    accounts: AccountRepository,
) -> None:
    sim, direct, logs = Sim(), FakeDirect(), VerdictLogs()
    supervisor, lines, _, _ = build(
        accounts,
        ["Dir_Aaa", "Dir_Bbb"],
        sim,
        extra={"direct": direct, "logs": logs, "updating": lambda: False, "channel": "production"},
    )
    run_until(supervisor, sim, 30)
    assert direct.targets == ["version-2c6fd5e09aaf4cfa"]  # once, not per client
    assert any("Starting clients from it directly" in line for line in lines)


def test_nothing_is_learned_when_no_channel_is_pinned(accounts: AccountRepository) -> None:
    """Without the pin a client's log describes that account's own channel, not production."""
    sim, direct = Sim(), FakeDirect()
    supervisor, _, _, _ = build(
        accounts,
        ["Dir_Ccc"],
        sim,
        extra={"direct": direct, "logs": VerdictLogs(), "updating": lambda: False},
    )
    run_until(supervisor, sim, 20)
    assert direct.targets == []


def test_starting_directly_is_given_up_after_two_clients_still_run_the_wrong_build(
    accounts: AccountRepository,
) -> None:
    sim, direct = Sim(), FakeDirect()
    logs = VerdictLogs(sequence=[False] * 8)  # every client still reports the wrong build
    supervisor, lines, _, _ = build(
        accounts,
        ["Dir_Aaa", "Dir_Bbb", "Dir_Ccc", "Dir_Ddd"],
        sim,
        extra={"direct": direct, "logs": logs, "updating": lambda: False, "channel": "production"},
    )
    run_until(supervisor, sim, 200)
    assert direct.disabled == 1  # disabled once, after the second miss
    assert any("going back to Windows' own Roblox link" in line for line in lines)


def test_a_client_that_was_not_started_directly_does_not_count_against_it(
    accounts: AccountRepository,
) -> None:
    sim, direct = Sim(), FakeDirect(active=False)  # e.g. the target is not known yet
    logs = VerdictLogs(sequence=[False] * 4)
    supervisor, _, _, _ = build(
        accounts,
        ["Dir_Aaa", "Dir_Bbb", "Dir_Ccc"],
        sim,
        extra={"direct": direct, "logs": logs, "updating": lambda: False, "channel": "production"},
    )
    run_until(supervisor, sim, 100)
    assert direct.disabled == 0


def test_the_reason_direct_starting_is_off_is_logged_once_at_the_start(
    accounts: AccountRepository,
) -> None:
    sim, direct = Sim(), FakeDirect(active=False)
    supervisor, lines, _, _ = build(
        accounts, ["Why_Aaa", "Why_Bbb"], sim, extra={"direct": direct, "channel": "production"}
    )
    run_until(supervisor, sim, 30)
    notes = [line for line in lines if "Not starting Roblox from its production folder" in line]
    assert len(notes) == 1 and "test reason" in notes[0]


def test_nothing_is_said_about_direct_starting_when_it_is_working(
    accounts: AccountRepository,
) -> None:
    sim, direct = Sim(), FakeDirect(active=True)
    supervisor, lines, _, _ = build(
        accounts, ["Why_Ccc"], sim, extra={"direct": direct, "channel": "production"}
    )
    run_until(supervisor, sim, 20)
    assert not any("Not starting Roblox from its production folder" in line for line in lines)


PROD = "version-2c6fd5e09aaf4cfa"  # what VerdictTailer.wanted_folder() reports


def _held_run(
    accounts: AccountRepository,
    names: list[str],
    handler: Callable[[Sim], str],
    direct: FakeDirect | None = None,
    limit: float = 120.0,
    setup: Callable[[Sim], None] | None = None,
) -> tuple[Supervisor, list[str], Sim, list[int], list[tuple[str, str]]]:
    sim, events = Sim(), []  # type: ignore[var-annotated]
    if setup is not None:
        setup(sim)
    extra: dict[str, object] = {
        "logs": VerdictLogs(),
        "updating": lambda: False,
        "channel": "production",
        "handler": lambda: handler(sim),
        "notify": lambda kind, text: events.append((kind, text)),
    }
    if direct is not None:
        extra["direct"] = direct
    supervisor, lines, _, ids = build(accounts, names, sim, extra=extra)
    run_until(supervisor, sim, limit)
    return supervisor, lines, sim, ids, events


def test_launching_is_held_when_windows_link_flips_to_a_wrong_build(
    accounts: AccountRepository,
) -> None:
    names = [f"Hold_{n}" for n in "ABCDEF"]
    # Four launches see the right link, then Windows' link points at a test build.
    sup, lines, sim, ids, events = _held_run(
        accounts, names, lambda s: PROD if len(s.launch_times) < 4 else "version-bad"
    )
    states = sup.states
    assert len(sim.launch_times) == 4  # the other two are not started on the wrong build
    assert [states[i].status for i in ids[:4]] == [RUNNING] * 4
    assert all(states[i].status == RESTARTING for i in ids[4:])
    assert all(states[i].total_restarts == 0 for i in ids)  # holding is not failing
    assert sum("remaining launches are on hold" in line for line in lines) == 1
    assert [k for k, _ in events if k == "update"] == ["update"]


def test_launching_resumes_when_the_link_is_right_again(accounts: AccountRepository) -> None:
    names = [f"Hold_{n}" for n in "ABCDEF"]
    sup, lines, sim, ids, _ = _held_run(
        accounts,
        names,
        lambda s: "version-bad" if len(s.launch_times) >= 4 and s.now < 60 else PROD,
        limit=200,
    )
    assert all(sup.states[i].status == RUNNING for i in ids)
    assert any("is on the right build again" in line for line in lines)


def test_an_idle_machine_launches_even_when_the_link_is_wrong(
    accounts: AccountRepository,
) -> None:
    """A lone client crashes while the link is wrong: nothing else is running that a switch could
    close, and the switch puts the link right, so it is relaunched rather than held."""
    sup, lines, sim, ids, _ = _held_run(
        accounts,
        ["Hold_Solo"],
        lambda s: PROD if len(s.launch_times) < 1 else "version-bad",
        setup=lambda s: s.at(30, s.pids.clear),
        limit=120,
    )
    assert len(sim.launch_times) == 2 and sup.states[ids[0]].status == RUNNING
    assert not any("on hold" in line for line in lines)


def test_nothing_is_held_when_clients_start_directly_from_the_right_folder(
    accounts: AccountRepository,
) -> None:
    names = [f"Hold_{n}" for n in "ABCDEF"]
    sup, lines, sim, ids, _ = _held_run(
        accounts, names, lambda s: "version-bad", direct=FakeDirect(active=True)
    )
    assert all(sup.states[i].status == RUNNING for i in ids)
    assert not any("on hold" in line for line in lines)


# ---- teleports: a healthy one is left alone, a failed one is relaunched ------------------------


def teleport_run(accounts, sim, names, tailers, until, **policy):  # type: ignore[no-untyped-def]
    closed: list[int] = []
    supervisor, lines, _, ids = build(
        accounts,
        names,
        sim,
        close=closer(sim, closed),
        extra={"logs": FakeLogs(*tailers), "log_interval": 2.0, "close_on_stop": False},
        **policy,
    )
    states = run_until(supervisor, sim, until)
    return states, lines, closed, ids


def test_a_teleport_the_client_finishes_by_itself_is_left_alone(
    accounts: AccountRepository,
) -> None:
    """Roblox logs a teleport as: doTeleport, a disconnect (285), then the join of the new place."""
    sim = Sim()
    joined = LogEvent("joined", 0, job_id="J-1111", place_id=555)
    tailer = FakeTailer([LogEvent("teleport", 0)], [LogEvent("disconnect", 285)], [], [joined])
    states, lines, closed, ids = teleport_run(
        accounts, sim, ["Tele_A"], [tailer, FakeTailer()], 200
    )
    assert closed == [] and len(sim.launch_times) == 1  # the healthy client was never killed
    assert states[ids[0]].status == RUNNING and states[ids[0]].total_restarts == 0
    assert any("rejoined on its own (place 555)" in line for line in lines)


def test_a_failed_teleport_is_relaunched_after_the_grace_period(
    accounts: AccountRepository,
) -> None:
    """The reported problem: the client never rejoins and Roblox's
    Reconnect drops to the sign-in screen."""
    sim = Sim()
    tailer = FakeTailer([LogEvent("teleport", 0)], [LogEvent("disconnect", 285)])
    states, lines, closed, ids = teleport_run(
        accounts, sim, ["Tele_B"], [tailer, FakeTailer()], 300
    )
    assert (
        closed == [1000] and len(sim.launch_times) == 2
    )  # closed, then launched again with a fresh login
    assert sim.launch_times[1] >= 90  # only after waiting the full teleport grace (90 s)
    assert states[ids[0]].status == RUNNING
    assert any("Waiting up to 90s for it to rejoin on its own" in line for line in lines)
    assert any("it did not rejoin, so the teleport failed" in line for line in lines)


def test_a_bare_teleport_disconnect_waits_a_shorter_time(accounts: AccountRepository) -> None:
    sim = Sim()  # no teleport line was seen, only the 285 disconnect
    tailer = FakeTailer([LogEvent("disconnect", 285)])
    _, lines, closed, _ = teleport_run(accounts, sim, ["Tele_C"], [tailer, FakeTailer()], 200)
    assert closed == [1000] and 45 <= sim.launch_times[1] < 90
    assert any("Waiting up to 45s" in line for line in lines)


def test_an_ordinary_disconnect_is_still_handled_at_once(accounts: AccountRepository) -> None:
    sim = Sim()
    tailer = FakeTailer([LogEvent("disconnect", 277)])  # a network drop: no waiting
    _, _, closed, _ = teleport_run(accounts, sim, ["Tele_D"], [tailer, FakeTailer()], 60)
    assert closed == [1000] and sim.launch_times[1] < 20


# ---- a log file that turns up late is still found ---------------------------------------------


def test_a_log_file_that_appears_late_is_still_picked_up_and_watched(
    accounts: AccountRepository,
) -> None:
    sim = Sim()
    late = FakeTailer([], [LogEvent("disconnect", 277)])
    logs = [None] * 6 + [
        late,
        FakeTailer(),
    ]  # the log file only shows up after the 4 s search window
    _, lines, closed, _ = teleport_run(accounts, sim, ["Late_A"], logs, 200, log_wait=4.0)
    assert (
        sum("no Roblox log file found" in line for line in lines) == 1
    )  # said once, not every tick
    assert any("(found late)" in line for line in lines)
    assert closed == [1000]  # and the disconnect that followed was caught, not missed
