"""Launch Edge or Chrome with a throw-away profile and read cookies over DevTools.

The browser runs with a brand-new temporary user-data directory, so altdock never
touches your real browser profile, history or saved passwords. The directory is
deleted when the session ends.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import socket
import subprocess  # noqa: S404
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from altdock.auth.cdp import LOOPBACK, CdpConnection, connect_browser, fetch_browser_ws_path
from altdock.errors import AltDockError, BrowserError, BrowserNotFoundError
from altdock.processes import NO_WINDOW

LOGIN_URL = "https://www.roblox.com/login"

_EDGE = r"Microsoft\Edge\Application\msedge.exe"
_CHROME = r"Google\Chrome\Application\chrome.exe"


PROFILE_PREFIX = "altdock-login-"


def remove_stale_profiles(max_age: float = 3600.0) -> None:
    """Delete leftover login profiles (they can hold a live session) from a crashed run."""
    cutoff = time.time() - max_age
    for path in Path(tempfile.gettempdir()).glob(f"{PROFILE_PREFIX}*"):
        with contextlib.suppress(OSError):
            if path.is_dir() and path.stat().st_mtime < cutoff:
                shutil.rmtree(path, ignore_errors=True)


def candidate_paths() -> list[Path]:
    """Likely install locations, Edge first (it ships with Windows)."""
    roots = [os.environ.get(name) for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    existing = [Path(root) for root in roots if root]
    return [root / rel for rel in (_EDGE, _CHROME) for root in existing]


def find_browser(preferred: Path | None = None) -> Path:
    """Return the browser executable to use."""
    if preferred is not None:
        if preferred.is_file():
            return preferred
        raise BrowserNotFoundError(f"Browser not found at {preferred}.")
    for path in candidate_paths():
        if path.is_file():
            return path
    raise BrowserNotFoundError(
        "Could not find Microsoft Edge or Google Chrome. Pass the path with --browser."
    )


def free_loopback_port() -> int:
    """Ask the OS for an unused port on 127.0.0.1."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((LOOPBACK, 0))
        return int(sock.getsockname()[1])


def build_command(exe: Path, profile_dir: Path, port: int, url: str) -> list[str]:
    """The browser command line. DevTools is bound to loopback by Chromium itself."""
    return [
        str(exe),
        f"--user-data-dir={profile_dir}",
        f"--remote-debugging-port={port}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-sync",
        url,
    ]


class BrowserSession:
    """A running login browser. Use as a context manager so cleanup always happens."""

    def __init__(
        self,
        exe: Path,
        *,
        start_url: str = LOGIN_URL,
        startup_timeout: float = 20.0,
    ) -> None:
        self._exe = exe
        self._url = start_url
        self._startup_timeout = startup_timeout
        self._profile_dir: Path | None = None
        self._process: subprocess.Popen[bytes] | None = None
        self._port = 0
        self._cdp: CdpConnection | None = None

    def __enter__(self) -> BrowserSession:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # -- LoginSession protocol --------------------------------------------

    def is_alive(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def cookies(self) -> list[dict[str, Any]]:
        if self._cdp is None:
            self._cdp = connect_browser(self._port)
        result = self._cdp.call("Storage.getCookies")
        cookies = result.get("cookies", [])
        return [c for c in cookies if isinstance(c, dict)]

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        remove_stale_profiles()
        self._profile_dir = Path(tempfile.mkdtemp(prefix=PROFILE_PREFIX))
        self._port = free_loopback_port()
        command = build_command(self._exe, self._profile_dir, self._port, self._url)
        try:
            self._process = subprocess.Popen(  # noqa: S603
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=NO_WINDOW,
            )
        except OSError as exc:
            self.close()
            raise BrowserError(f"Could not start the browser: {exc}") from exc
        try:
            self._wait_until_ready()
        except BaseException:
            self.close()
            raise

    def _wait_until_ready(self) -> None:
        deadline = time.monotonic() + self._startup_timeout
        while time.monotonic() < deadline:
            if not self.is_alive():
                raise BrowserError("The browser exited right after starting.")
            try:
                fetch_browser_ws_path(self._port)
                return
            except AltDockError:
                time.sleep(0.25)
        raise BrowserError("The browser did not become ready in time.")

    def close(self) -> None:
        """Close the browser, wait for it to exit, and delete the temporary profile."""
        if self._cdp is not None:
            # the browser often drops the socket while closing
            with contextlib.suppress(AltDockError, OSError):
                self._cdp.call("Browser.close")
            self._cdp.close()
            self._cdp = None
        process, self._process = self._process, None
        if process is not None:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _kill_tree(process)
        if self._profile_dir is not None:
            _remove_dir(self._profile_dir)
            self._profile_dir = None


def _kill_tree(process: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"
        subprocess.run(  # noqa: S603
            [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
            capture_output=True,
            check=False,
            timeout=10,
            creationflags=NO_WINDOW,
        )
    else:
        process.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=5)


def _remove_dir(path: Path) -> None:
    """Delete a directory, retrying briefly because Windows can hold file locks."""
    for _ in range(10):
        try:
            shutil.rmtree(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            time.sleep(0.5)
    shutil.rmtree(path, ignore_errors=True)
