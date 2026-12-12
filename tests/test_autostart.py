from pathlib import Path

import pytest

from altdock.autostart import VALUE_NAME, Autostart, Win32Registry, startup_command
from altdock.errors import UnsupportedPlatformError, ValidationError


class FakeRegistry:
    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values = dict(values or {})

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, value: str) -> None:
        self.values[name] = value

    def delete(self, name: str) -> None:
        self.values.pop(name, None)


def test_the_exe_is_started_directly_in_the_background() -> None:
    assert (
        startup_command(frozen=True, executable=r"C:\Apps\altdock.exe")
        == r'"C:\Apps\altdock.exe" ui --background'
    )


def test_python_is_started_without_a_console_window_when_pythonw_exists(tmp_path: Path) -> None:
    (tmp_path / "python.exe").write_text("")
    (tmp_path / "pythonw.exe").write_text("")
    command = startup_command(frozen=False, executable=str(tmp_path / "python.exe"))
    assert command == f'"{tmp_path / "pythonw.exe"}" -m altdock ui --background'
    (tmp_path / "pythonw.exe").unlink()
    assert startup_command(frozen=False, executable=str(tmp_path / "python.exe")).startswith(
        f'"{tmp_path / "python.exe"}"'
    )


def test_a_path_with_a_quote_is_refused() -> None:
    with pytest.raises(ValidationError):
        startup_command(frozen=True, executable='C:\\bad"path\\altdock.exe')


def test_enabling_disabling_and_spotting_a_stale_entry() -> None:
    registry = FakeRegistry()
    auto = Autostart(registry, '"A" ui --background')
    assert not auto.enabled() and not auto.stale()
    auto.enable()
    assert (
        registry.values == {VALUE_NAME: '"A" ui --background'}
        and auto.enabled()
        and not auto.stale()
    )
    registry.values[VALUE_NAME] = '"OTHER" ui --background'  # altdock was moved or reinstalled
    assert auto.enabled() and auto.stale()
    auto.enable()  # re-enabling fixes it
    assert not auto.stale()
    auto.disable()
    auto.disable()  # twice is harmless
    assert registry.values == {} and not auto.enabled()


def test_the_registry_is_unavailable_off_windows() -> None:
    import sys

    if sys.platform != "win32":
        with pytest.raises(UnsupportedPlatformError):
            Win32Registry()
