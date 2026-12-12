from altdock.keepalive import KeepAlivePolicy, KeepAliveScheduler

POLICY = KeepAlivePolicy(interval=100.0, jitter=0.2, max_defer=30.0, defer_step=10.0)


def scheduler(rng: float = 0.5) -> KeepAliveScheduler:
    return KeepAliveScheduler(POLICY, rng=lambda: rng)


def test_first_nudge_is_due_after_the_interval_with_jitter() -> None:
    for rng, expected in [(0.0, 80.0), (0.5, 100.0), (1.0, 120.0)]:
        s = scheduler(rng)
        s.register(1, now=0.0)
        assert s.due(expected - 0.1) is None
        assert s.due(expected) == 1


def test_only_the_most_overdue_client_is_returned() -> None:
    s = scheduler()
    s.register(1, now=10.0)
    s.register(2, now=0.0)
    assert s.due(500.0) == 2
    s.done(2, 500.0, ok=True)
    assert s.due(500.0) == 1


def test_success_reschedules_a_full_interval_and_failure_retries_soon() -> None:
    s = scheduler()
    s.register(1, now=0.0)
    s.done(1, 100.0, ok=True)
    assert s.due(199.9) is None and s.due(200.0) == 1
    s.done(1, 200.0, ok=False)
    assert s.due(259.9) is None and s.due(260.0) == 1  # retry_after_failure = 60s


def test_an_active_user_defers_the_nudge_but_not_forever() -> None:
    s = scheduler()
    s.register(1, now=0.0)
    now = 100.0
    postponed = 0
    while s.user_is_active(1, now, idle_seconds=1.0):
        postponed += 1
        assert s.due(now) is None  # pushed back
        now += POLICY.defer_step
    assert postponed == 3  # 30s of deferral, then it goes ahead anyway


def test_an_idle_user_is_never_deferred() -> None:
    s = scheduler()
    s.register(1, now=0.0)
    assert not s.user_is_active(1, 100.0, idle_seconds=60.0)


def test_unregister_forgets_the_client() -> None:
    s = scheduler()
    s.register(1, now=0.0)
    s.unregister(1)
    assert s.due(10_000.0) is None
