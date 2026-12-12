"""Start altdock when you sign in to Windows (opt-in), using the per-user "Run" registry key.

Only your own account's Run key (HKEY_CURRENT_USER) is touched: no administrator rights, and
nothing is installed. The registry is the source of truth, so removing altdock from Task Manager's
Startup tab is respected. It starts with ``ui --background``: the server runs and your accounts
resume without a window opening (use the shortcut to open the window whenever you want).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Protocol

from altdock.errors import UnsupportedPlatformError, ValidationError

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "altdock"


class RegistryApi(Protocol):
    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> None: ...


if sys.platform == "win32":
    import winreg

    class Win32Registry:
        """The current user's Run key."""

        def get(self, name: str) -> str | None:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                    value, _kind = winreg.QueryValueEx(key, name)
            except FileNotFoundError:
                return None
            return str(value)

        def set(self, name: str, value: str) -> None:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)

        def delete(self, name: str) -> None:
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
                ) as key:
                    winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass

else:

    class Win32Registry:
        """Placeholder so imports work off Windows; it cannot be instantiated."""

        def __init__(self) -> None:
            raise UnsupportedPlatformError("Starting with Windows needs Windows.")

        def get(self, name: str) -> str | None:
            raise UnsupportedPlatformError("Starting with Windows needs Windows.")

        def set(self, name: str, value: str) -> None:
            raise UnsupportedPlatformError("Starting with Windows needs Windows.")

        def delete(self, name: str) -> None:
            raise UnsupportedPlatformError("Starting with Windows needs Windows.")


def startup_command(*, frozen: bool | None = None, executable: str | None = None) -> str:
    """The command Windows runs at sign-in: this exe, or this Python without a console window."""
    exe = executable or sys.executable
    if '"' in exe:
        raise ValidationError("The program path contains a quote character; cannot register it.")
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if frozen:
        return f'"{exe}" ui --background'
    pythonw = Path(exe).with_name("pythonw.exe")  # pythonw = Python with no console window
    target = str(pythonw) if pythonw.exists() else exe
    return f'"{target}" -m altdock ui --background'


class Autostart:
    def __init__(self, registry: RegistryApi, command: str) -> None:
        self._registry = registry
        self._command = command

    def enabled(self) -> bool:
        return self._registry.get(VALUE_NAME) is not None

    def stale(self) -> bool:
        """Enabled, but pointing at a different copy of altdock than this one."""
        current = self._registry.get(VALUE_NAME)
        return current is not None and current != self._command

    def enable(self) -> None:
        self._registry.set(VALUE_NAME, self._command)

    def disable(self) -> None:
        self._registry.delete(VALUE_NAME)
