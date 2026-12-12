import socket
from pathlib import Path

import pytest

from altdock.auth.browser import build_command, find_browser, free_loopback_port
from altdock.errors import BrowserNotFoundError


def test_find_browser_accepts_an_existing_preferred_path(tmp_path: Path) -> None:
    exe = tmp_path / "msedge.exe"
    exe.write_text("")
    assert find_browser(exe) == exe


def test_find_browser_rejects_a_missing_preferred_path(tmp_path: Path) -> None:
    with pytest.raises(BrowserNotFoundError):
        find_browser(tmp_path / "nope.exe")


def test_free_loopback_port_is_bindable() -> None:
    port = free_loopback_port()
    assert 1024 <= port <= 65535
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))


def test_command_line_uses_a_private_profile_and_safe_flags(tmp_path: Path) -> None:
    command = build_command(
        Path("msedge.exe"), tmp_path / "profile", 9333, "https://www.roblox.com/login"
    )
    assert command[0] == "msedge.exe"
    assert f"--user-data-dir={tmp_path / 'profile'}" in command
    assert "--remote-debugging-port=9333" in command
    assert command[-1] == "https://www.roblox.com/login"
    # Never widen DevTools access to other origins or addresses.
    assert not any("remote-allow-origins" in arg for arg in command)
    assert not any("remote-debugging-address" in arg for arg in command)
