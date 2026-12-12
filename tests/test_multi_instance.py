import sys
import threading
import time
from collections.abc import Callable

import pytest

from altdock.errors import UnsupportedPlatformError
from altdock.multi_instance import (
    EVENT_NAME,
    MUTEX_NAME,
    WAIT_FAILED,
    WAIT_TIMEOUT,
    MultiInstance,
)

MUTEX, EVENT = 101, 102


class FakeKernel:
    """Models the Windows mutex rules that matter: the acquiring thread must be the releaser."""

    def __init__(self, *, other_owns: bool = False, existed: bool = False) -> None:
        self.other_owns = other_owns
        self.existed = existed
        self.fail_mutex = False
        self.fail_event = False
        self.wait_override: int | None = None
        self.created: list[str] = []
        self.owner_thread: int | None = None
        self.release_thread: int | None = None
        self.releases = 0
        self.closed: list[int] = []
        self.wait_calls = 0

    def create_mutex(self, name: str) -> tuple[int, bool] | None:
        self.created.append(name)
        return None if self.fail_mutex else (MUTEX, self.existed)

    def create_event(self, name: str) -> tuple[int, bool] | None:
        self.created.append(name)
        return None if self.fail_event else (EVENT, False)

    def wait(self, handle: int, timeout_ms: int) -> int:
        self.wait_calls += 1
        if self.wait_override is not None:
            return self.wait_override
        if self.other_owns:
            time.sleep(min(timeout_ms, 5) / 1000)
            return WAIT_TIMEOUT
        self.owner_thread = threading.get_ident()
        return 0

    def release_mutex(self, handle: int) -> bool:
        self.releases += 1
        self.release_thread = threading.get_ident()
        return True

    def close(self, handle: int) -> bool:
        self.closed.append(handle)
        return True

    def last_error(self) -> int:
        return 1234


def wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def test_owns_the_roblox_mutex_and_releases_it_on_the_same_thread() -> None:
    api = FakeKernel()
    multi = MultiInstance(api, poll_ms=5)
    status = multi.enable()
    assert status.running and status.owned and not status.waiting and status.error is None
    assert api.created == [MUTEX_NAME, EVENT_NAME]
    multi.disable()
    assert api.releases == 1
    assert api.release_thread == api.owner_thread  # a Windows requirement
    assert api.owner_thread != threading.get_ident()  # held on the dedicated thread
    assert sorted(api.closed) == [MUTEX, EVENT]
    assert not multi.status.running and not multi.status.owned


def test_holding_the_mutex_does_not_poll() -> None:
    api = FakeKernel()
    multi = MultiInstance(api, poll_ms=5)
    multi.enable()
    time.sleep(0.15)
    assert api.wait_calls == 1  # one acquire, then a blocking wait on a flag: no busy loop
    multi.disable()


def test_reports_waiting_when_a_roblox_client_owns_the_mutex() -> None:
    api = FakeKernel(other_owns=True)
    multi = MultiInstance(api, poll_ms=5)
    status = multi.enable()
    assert status.waiting and not status.owned
    multi.disable()
    assert api.releases == 0  # never owned it, so never released it
    assert sorted(api.closed) == [MUTEX, EVENT]


def test_takes_over_when_the_other_client_exits() -> None:
    api = FakeKernel(other_owns=True)
    multi = MultiInstance(api, poll_ms=5)
    assert multi.enable().waiting
    api.other_owns = False  # the running Roblox client closes
    assert wait_until(lambda: multi.status.owned)
    assert not multi.status.waiting
    multi.disable()
    assert api.release_thread == api.owner_thread


def test_failure_to_create_the_mutex_is_reported() -> None:
    api = FakeKernel()
    api.fail_mutex = True
    multi = MultiInstance(api, poll_ms=5)
    status = multi.enable()
    assert status.error is not None and "refused" in status.error
    assert not status.owned
    assert wait_until(lambda: not multi.status.running)


def test_wait_failure_is_reported_and_cleaned_up() -> None:
    api = FakeKernel()
    api.wait_override = WAIT_FAILED
    multi = MultiInstance(api, poll_ms=5)
    status = multi.enable()
    assert status.error is not None and "1234" in status.error
    assert wait_until(lambda: sorted(api.closed) == [MUTEX, EVENT])


def test_the_event_is_optional() -> None:
    api = FakeKernel()
    api.fail_event = True
    multi = MultiInstance(api, poll_ms=5)
    assert multi.enable().owned
    multi.disable()
    assert api.closed == [MUTEX]


def test_adopting_existing_objects_is_reported() -> None:
    api = FakeKernel(existed=True)
    multi = MultiInstance(api, poll_ms=5)
    assert multi.enable().adopted_existing
    multi.disable()


def test_enable_and_disable_are_idempotent_and_restartable() -> None:
    api = FakeKernel()
    multi = MultiInstance(api, poll_ms=5)
    first = multi.enable()
    assert multi.enable() == first
    multi.disable()
    multi.disable()
    assert multi.enable().owned  # can be enabled again
    multi.disable()
    assert api.releases == 2


def test_context_manager_releases_on_exit() -> None:
    api = FakeKernel()
    with MultiInstance(api, poll_ms=5) as multi:
        assert multi.status.owned
    assert api.releases == 1


@pytest.mark.skipif(sys.platform == "win32", reason="only meaningful off Windows")
def test_unavailable_off_windows() -> None:
    with pytest.raises(UnsupportedPlatformError):
        MultiInstance().enable()


def test_default_holds_both_objects() -> None:
    multi = MultiInstance(FakeKernel(), poll_ms=5)
    assert multi.enable().held == ("mutex", "event")
    multi.disable()


def test_mutex_only_mode() -> None:
    api = FakeKernel()
    multi = MultiInstance(api, poll_ms=5, objects=["mutex"])
    status = multi.enable()
    assert status.owned and status.held == ("mutex",)
    assert api.created == [MUTEX_NAME]
    multi.disable()
    assert api.releases == 1 and api.closed == [MUTEX]


def test_event_only_mode_holds_the_event_without_touching_the_mutex() -> None:
    api = FakeKernel()
    multi = MultiInstance(api, poll_ms=5, objects=["event"])
    status = multi.enable()
    assert status.owned and status.held == ("event",)
    assert api.created == [EVENT_NAME] and api.wait_calls == 0
    multi.disable()
    assert api.releases == 0 and api.closed == [EVENT]


def test_event_only_mode_reports_a_creation_failure() -> None:
    api = FakeKernel()
    api.fail_event = True
    status = MultiInstance(api, poll_ms=5, objects=["event"]).enable()
    assert status.error is not None and "event" in status.error and not status.owned


@pytest.mark.parametrize("objects", [[], ["bogus"], ["mutex", "bogus"]])
def test_invalid_object_choices_are_rejected(objects: list[str]) -> None:
    with pytest.raises(ValueError):
        MultiInstance(FakeKernel(), objects=objects)
