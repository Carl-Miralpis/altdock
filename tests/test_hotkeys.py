import queue
import threading
import time

import pytest

from altdock.errors import UnsupportedPlatformError, ValidationError
from altdock.hotkeys import (
    DEFAULT_BINDINGS,
    HotkeyManager,
    normalize_hotkey,
    parse_hotkey,
)

CTRL, ALT, SHIFT, WIN = 0x2, 0x1, 0x4, 0x8


def test_parsing_and_normalising() -> None:
    assert parse_hotkey("Ctrl+Alt+T") == (CTRL | ALT, ord("T"))
    assert parse_hotkey("  alt + ctrl + t ") == (CTRL | ALT, ord("T"))
    assert parse_hotkey("Win+Shift+F5") == (WIN | SHIFT, 0x74)
    assert parse_hotkey("ctrl+9") == (CTRL, ord("9"))
    assert normalize_hotkey("alt+ctrl+t") == "Ctrl+Alt+T"
    assert normalize_hotkey("shift+win+f12") == "Shift+Win+F12"


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "T",
        "F5",
        "Ctrl",
        "Ctrl+",
        "Ctrl+Ctrl+T",
        "Ctrl+Alt+Tab",
        "Ctrl+Alt+F13",
        "Ctrl+Alt+",
        "Hyper+T",
        "Ctrl+Alt+!",
        "Ctrl+Alt+Enter",
    ],
)
def test_invalid_hotkeys_are_rejected(bad: str) -> None:
    with pytest.raises(ValidationError):
        parse_hotkey(bad)


def test_the_defaults_are_valid_and_distinct() -> None:
    keys = {parse_hotkey(text) for text in DEFAULT_BINDINGS.values()}
    assert len(keys) == len(DEFAULT_BINDINGS) == 6


class FakeHotkeyApi:
    """Models Windows: hotkeys registered by 'other programs' fail, events arrive on a queue."""

    def __init__(self, taken: set[tuple[int, int]] | None = None) -> None:
        self.events: queue.Queue[int | None] = queue.Queue()
        self.taken = taken or set()
        self.registered: dict[int, tuple[int, int]] = {}
        self.prepared_on: int | None = None
        self.fail_prepare = False

    def prepare(self) -> None:
        if self.fail_prepare:
            raise UnsupportedPlatformError("Global hotkeys need Windows.")
        self.prepared_on = threading.get_ident()

    def register(self, hotkey_id: int, modifiers: int, vk: int) -> bool:
        assert (
            threading.get_ident() == self.prepared_on
        )  # hotkeys belong to the message-loop thread
        if (modifiers, vk) in self.taken:
            return False
        self.registered[hotkey_id] = (modifiers, vk)
        return True

    def unregister(self, hotkey_id: int) -> None:
        assert threading.get_ident() == self.prepared_on
        self.registered.pop(hotkey_id, None)

    def wait(self) -> int | None:
        return self.events.get()

    def wake(self) -> None:
        self.events.put(0)

    def quit(self) -> None:
        self.events.put(None)


def started(api: FakeHotkeyApi, actions: list[str]) -> HotkeyManager:
    manager = HotkeyManager(api, actions.append)
    manager.start()
    return manager


def wait_for(predicate, timeout: float = 2.0) -> bool:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not predicate():
        time.sleep(0.005)
    return bool(predicate())


def test_registered_hotkeys_trigger_their_action() -> None:
    api, actions = FakeHotkeyApi(), []
    manager = started(api, actions)
    results = manager.apply(DEFAULT_BINDINGS)
    assert results == {name: None for name in DEFAULT_BINDINGS}
    ids = {
        action: hid
        for hid, key in api.registered.items()
        for action in DEFAULT_BINDINGS
        if parse_hotkey(DEFAULT_BINDINGS[action]) == key
    }
    api.events.put(ids["tile"])
    api.events.put(ids["next"])
    assert wait_for(lambda: actions == ["tile", "next"])
    manager.stop()
    assert api.registered == {}  # everything is released on the way out


def test_a_hotkey_taken_by_another_program_is_reported_and_the_rest_still_work() -> None:
    api, actions = FakeHotkeyApi(taken={parse_hotkey("Ctrl+Alt+M")}), []
    manager = started(api, actions)
    results = manager.apply(DEFAULT_BINDINGS)
    assert results["minimize"] == "Ctrl+Alt+M is already used by another program."
    assert results["tile"] is None and results["restore"] is None and results["next"] is None
    assert len(api.registered) == 5
    manager.stop()


def test_invalid_and_duplicate_bindings_are_reported_per_action() -> None:
    api, actions = FakeHotkeyApi(), []
    manager = started(api, actions)
    results = manager.apply(
        {"tile": "Ctrl+Alt+T", "minimize": "ctrl+alt+t", "restore": "T", "next": "Ctrl+Alt+N"}
    )
    assert results["tile"] is None and results["next"] is None
    assert "already used for tile" in (results["minimize"] or "")
    assert "at least one of Ctrl" in (results["restore"] or "")
    manager.stop()


def test_changing_the_bindings_replaces_the_old_ones() -> None:
    api, actions = FakeHotkeyApi(), []
    manager = started(api, actions)
    manager.apply({"tile": "Ctrl+Alt+T"})
    assert list(api.registered.values()) == [parse_hotkey("Ctrl+Alt+T")]
    manager.apply({"tile": "Ctrl+Shift+G"})
    assert list(api.registered.values()) == [parse_hotkey("Ctrl+Shift+G")]
    manager.apply({})
    assert api.registered == {}
    manager.stop()


def test_an_old_hotkey_id_stops_firing_after_it_is_replaced() -> None:
    api, actions = FakeHotkeyApi(), []
    manager = started(api, actions)
    manager.apply({"tile": "Ctrl+Alt+T"})
    manager.apply({"minimize": "Ctrl+Alt+M"})
    api.events.put(1)  # id 1 now means "minimize"
    assert wait_for(lambda: actions == ["minimize"])
    manager.stop()


def test_an_action_that_raises_does_not_kill_the_hotkeys() -> None:
    api = FakeHotkeyApi()
    seen: list[str] = []

    def on_action(name: str) -> None:
        seen.append(name)
        if name == "tile":
            raise RuntimeError("boom")

    manager = HotkeyManager(api, on_action)
    manager.start()
    manager.apply({"tile": "Ctrl+Alt+T", "next": "Ctrl+Alt+N"})
    api.events.put(1)
    api.events.put(2)
    assert wait_for(lambda: seen == ["tile", "next"])
    manager.stop()


def test_a_platform_without_hotkeys_is_reported_clearly() -> None:
    api = FakeHotkeyApi()
    api.fail_prepare = True
    with pytest.raises(UnsupportedPlatformError, match="need Windows"):
        HotkeyManager(api, lambda name: None).start()


def test_stopping_twice_is_harmless() -> None:
    manager = started(FakeHotkeyApi(), [])
    manager.stop()
    manager.stop()
