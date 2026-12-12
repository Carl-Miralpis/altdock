from altdock.monitor import ClientMonitor


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_reports_an_exit_once_with_elapsed_time() -> None:
    pids = {1, 2}
    lines: list[str] = []
    clock = Clock()
    monitor = ClientMonitor(lambda: set(pids), emit=lines.append, clock=clock)
    monitor.track(1, "Alt_One")
    monitor.track(2, "Alt_Two")
    monitor.check()
    assert lines == []
    clock.now += 7.4
    pids.discard(1)
    monitor.check()
    monitor.check()  # not reported twice
    assert lines == ["[+7s] Alt_One (pid 1) is no longer running."]
    assert 7 <= monitor.exited[1] < 8


def test_only_tracked_processes_are_reported() -> None:
    lines: list[str] = []
    monitor = ClientMonitor(lambda: {1, 9}, emit=lines.append, clock=Clock())
    monitor.track(5, "Alt_One")
    monitor.check()
    assert len(lines) == 1 and "pid 5" in lines[0]  # pid 9 is running but untracked: ignored
    assert monitor.tracked == {5: "Alt_One"}


def test_all_gone_semantics() -> None:
    pids = {1, 2}
    lines: list[str] = []
    monitor = ClientMonitor(lambda: set(pids), emit=lines.append, clock=Clock())
    assert monitor.all_gone()  # nothing tracked
    monitor.track(1, "A")
    monitor.track(2, "B")
    assert not monitor.all_gone()
    pids.discard(1)
    monitor.check()
    assert not monitor.all_gone()
    pids.discard(2)
    monitor.check()
    assert monitor.all_gone()


def test_does_not_list_processes_when_nothing_is_tracked() -> None:
    calls: list[int] = []

    def list_pids() -> set[int]:
        calls.append(1)
        return set()

    ClientMonitor(list_pids, emit=lambda _l: None, clock=Clock()).check()
    assert calls == []


def test_watch_after_release_names_clients_that_close() -> None:
    from altdock.monitor import watch_after_release

    pids = {1, 2}
    steps: list[float] = []

    def sleep(seconds: float) -> None:
        steps.append(seconds)
        if len(steps) == 2:
            pids.discard(2)  # Roblox closes the second client

    closed = watch_after_release(
        {1: "Alt_One", 2: "Alt_Two"},
        list_pids=lambda: set(pids),
        sleep=sleep,
        clock=Clock(),
        seconds=4,
    )
    assert closed == ["Alt_Two"] and steps == [1.0] * 4


def test_watch_after_release_with_nothing_closing() -> None:
    from altdock.monitor import watch_after_release

    closed = watch_after_release(
        {1: "A"}, list_pids=lambda: {1}, sleep=lambda _s: None, clock=Clock(), seconds=3
    )
    assert closed == []


def test_clients_closed_on_purpose_are_not_reported_as_exits() -> None:
    pids = {1, 2}
    lines: list[str] = []
    monitor = ClientMonitor(lambda: set(pids), emit=lines.append, clock=Clock())
    monitor.track(1, "A")
    monitor.track(2, "B")
    monitor.mark_closed([1, 2])
    pids.clear()
    monitor.check()
    assert lines == [] and monitor.exited == {}
    assert monitor.all_gone()
