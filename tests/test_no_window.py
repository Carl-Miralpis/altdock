import ast
import sys
from pathlib import Path
from unittest import mock

from altdock.errors import AltDockError, HookError
from altdock.processes import NO_WINDOW, terminate_process

SRC = Path(__file__).resolve().parent.parent / "src" / "altdock"
LAUNCHERS = {"run", "Popen", "call", "check_call", "check_output"}


def test_every_process_altdock_starts_hides_its_console_window() -> None:
    """A program with no console of its own would flash a window for each console tool it runs."""
    offenders = []
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "subprocess"
                and node.func.attr in LAUNCHERS
                and not any(kw.arg == "creationflags" for kw in node.keywords)
            ):
                offenders.append(f"{path.relative_to(SRC)}:{node.lineno}")
    assert not offenders, f"subprocess calls without creationflags=NO_WINDOW: {offenders}"


def test_taskkill_is_started_with_the_no_window_flag() -> None:
    with (
        mock.patch.object(sys, "platform", "win32"),
        mock.patch("altdock.processes.subprocess.run") as run,
        mock.patch("altdock.processes.NO_WINDOW", 0x08000000),
    ):
        terminate_process(4321)
        terminate_process(4321, force=True)
    assert [c.kwargs["creationflags"] for c in run.call_args_list] == [0x08000000, 0x08000000]


def test_the_flag_is_zero_off_windows_where_it_does_not_exist() -> None:
    if sys.platform != "win32":
        assert NO_WINDOW == 0


def test_hook_error_is_an_altdock_error() -> None:
    assert issubclass(HookError, AltDockError)
    assert HookError("hook failed").args == ("hook failed",)
