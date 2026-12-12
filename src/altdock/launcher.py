"""Build a Roblox launch URI and hand it to Windows.

altdock never builds a shell command or runs an executable path. It asks Windows to open a
``roblox-player:`` URI, which Windows routes to Roblox's own registered launcher. The URI is
validated with a strict pattern first, so nothing else can ever be opened this way.
"""

from __future__ import annotations

import os
import re
import subprocess  # noqa: S404 - only to start Roblox's own launcher, see DirectLauncher
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from altdock.errors import LaunchError, UnsupportedPlatformError, ValidationError
from altdock.processes import NO_WINDOW
from altdock.security.secret import Secret
from altdock.servers import JOB_ID_RE, LINK_CODE_RE, ServerTarget
from altdock.settings import PLAYER_EXE
from altdock.versions import read_protocol_command

_TICKET_RE = re.compile(r"[A-Za-z0-9_-]{1,4096}")
_CHANNEL_RE = re.compile(r"[A-Za-z0-9_-]{1,40}")
# Only letters, digits and _-+:%. may appear; no whitespace, quotes, slashes or shell characters.
_URI_RE = re.compile(r"roblox-player:1\+launchmode:play\+[A-Za-z0-9_+:%.-]+")
_PLACE_LAUNCHER = "https%3A%2F%2Fassetgame.roblox.com%2Fgame%2FPlaceLauncher.ashx%3Frequest%3D"


def build_launch_uri(
    ticket: Secret,
    place_id: int,
    *,
    now: Callable[[], float] = time.time,
    server: ServerTarget | None = None,
    channel: str = "",
) -> Secret:
    """Create the ``roblox-player:`` URI that starts ``place_id`` with ``ticket``.

    ``server`` picks a specific public server (by job id) or a private server (by link code);
    without it Roblox chooses a server. ``channel`` names the Roblox release channel to run
    (roblox.com's own Play button always sends one, ``production`` for normal accounts); left
    empty, the launcher is not told and decides by itself, which is not always the same build
    for every account.
    """
    if isinstance(place_id, bool) or not isinstance(place_id, int) or place_id <= 0:
        raise ValidationError("Place ID must be a positive number.")
    value = ticket.reveal()
    if not _TICKET_RE.fullmatch(value):
        raise ValidationError("Roblox returned a launch ticket in an unexpected format.")
    launch_time = int(now() * 1000)
    request, extra = "RequestGame", ""
    if server is not None:
        if server.place_id is not None:
            if isinstance(server.place_id, bool) or server.place_id <= 0:
                raise ValidationError("The server's place id must be a positive number.")
            place_id = server.place_id
        if server.kind == "job":
            if not server.job_id or not JOB_ID_RE.fullmatch(server.job_id):
                raise ValidationError("The server id is not valid.")
            extra = f"%26gameId%3D{server.job_id}"
        elif server.kind == "private":
            if not server.link_code or not LINK_CODE_RE.fullmatch(server.link_code):
                raise ValidationError("The private server link code is not valid.")
            request, extra = "RequestPrivateGame", f"%26linkCode%3D{server.link_code}"
        else:
            raise ValidationError(f"Unknown server kind {server.kind!r}.")
    if channel and not _CHANNEL_RE.fullmatch(channel):
        raise ValidationError("The Roblox channel may only contain letters, digits, - and _.")
    channel_part = f"+channel:{channel}" if channel else ""
    uri = (
        f"roblox-player:1+launchmode:play+gameinfo:{value}"
        f"+launchtime:{launch_time}+placelauncherurl:{_PLACE_LAUNCHER}{request}"
        f"%26placeId%3D{place_id}{extra}{channel_part}"
    )
    return Secret(uri)


def is_valid_launch_uri(uri: str) -> bool:
    return _URI_RE.fullmatch(uri) is not None


def roblox_protocol_registered() -> bool:
    """Whether Windows has a handler for ``roblox-player:`` (i.e. Roblox is installed)."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"roblox-player\shell\open\command"):
            return True
    except OSError:
        return False


class Launcher(Protocol):
    def launch(self, uri: Secret) -> None: ...


class WindowsLauncher:
    """Open a launch URI through Windows' registered Roblox protocol handler."""

    def launch(self, uri: Secret) -> None:
        if sys.platform != "win32":
            raise UnsupportedPlatformError("Launching Roblox is only supported on Windows.")
        value = uri.reveal()
        if not is_valid_launch_uri(value):
            raise ValidationError("Refusing to open an unexpected launch URI.")
        if not roblox_protocol_registered():
            raise LaunchError(
                "Roblox does not seem to be installed (no roblox-player handler is registered)."
            )
        try:
            os.startfile(value)  # noqa: S606 - validated roblox-player URI only
        except OSError as exc:
            raise LaunchError(f"Windows could not start Roblox: {exc}") from exc


# The program Windows runs for ``roblox-player:`` links is
# ``"<...>\\Versions\\version-<id>\\<exe>" %1`` where ``<exe>`` is Roblox's launcher or its game
# client, depending on the Roblox version. Direct launching only ever runs that same program (same
# file name, same Versions folder), from another version folder.
_HANDLER_COMMAND_RE = re.compile(
    r'^"?(?P<root>.+?)[\\/]Versions[\\/]version-[0-9A-Za-z]+[\\/]'
    r'(?P<exe>RobloxPlayer(?:Launcher|Beta)\.exe)"?(?:\s+"?%1"?)?\s*$',
    re.IGNORECASE,
)
_FOLDER_RE = re.compile(r"version-[0-9A-Za-z]+")
_USER_PATH_RE = re.compile(r"(?i)[A-Z]:[\\/]Users[\\/][^\\/]+")
_BEFORE_VERSIONS_RE = re.compile(r'^"?.*?[\\/](?=Versions[\\/])')


def _shape(command: str) -> str:
    """Windows' Roblox link without the user's name or the version ids, for the activity log."""
    text = _USER_PATH_RE.sub(lambda _m: "…", command.strip())
    text = _BEFORE_VERSIONS_RE.sub(lambda _m: "…\\", text)
    return re.sub(r"version-[0-9A-Za-z]+", "version-…", text)[:160] or "(none registered)"


class DirectControl(Protocol):
    @property
    def active(self) -> bool: ...

    def set_target(self, folder: str | None) -> None: ...

    def disable(self) -> None: ...

    def why_inactive(self) -> str | None: ...


class DirectLauncher:
    """Start Roblox's launcher from one chosen version folder instead of the one Windows' link
    points at.

    Roblox keeps one build per release channel on disk (production and any test channels an
    account was put in) and Windows' link points at whichever was registered last, not at the
    build an account's channel wants. A client started from the wrong build has to be replaced by
    Roblox's updater, which closes every other Roblox client. Starting the launcher of the right
    build avoids all of that.

    It runs the same program Windows would (``RobloxPlayerLauncher.exe`` with the validated
    launch link as its only argument, no shell), only from a different folder, and only when:
    Windows' link has exactly that shape, the target is a complete ``version-<id>`` player folder
    inside the same ``Versions`` folder, and neither is a link. Anything else falls back to the
    normal Windows launch.
    """

    def __init__(
        self,
        fallback: Launcher,
        *,
        command: Callable[[], str | None] = read_protocol_command,
        popen: Callable[..., Any] = subprocess.Popen,
    ) -> None:
        self._fallback = fallback
        self._command = command
        self._popen = popen
        self._target: str | None = None
        self._enabled = True

    def set_target(self, folder: str | None) -> None:
        self._target = folder if folder and _FOLDER_RE.fullmatch(folder) else None

    def disable(self) -> None:
        self._enabled = False

    @property
    def active(self) -> bool:
        return self._resolve()[0] is not None

    def why_inactive(self) -> str | None:
        """Why direct launching is not being used right now (``None`` when it is)."""
        return self._resolve()[1]

    @property
    def target(self) -> str | None:
        return self._target

    def _exe(self) -> Path | None:
        return self._resolve()[0]

    def _resolve(self) -> tuple[Path | None, str | None]:
        """The launcher to start, or the reason there is none."""
        if not self._enabled:
            return None, "it was switched off for this run"
        if not self._target:
            return None, "Roblox's production folder is not known yet"
        command = (self._command() or "").strip()
        match = _HANDLER_COMMAND_RE.match(command)
        if match is None:
            # Not Roblox's own link (Bloxstrap...) or a form altdock does not mirror.
            return None, f"Windows' Roblox link is not in Roblox's usual form: {_shape(command)}"
        versions = Path(match.group("root")) / "Versions"
        folder = versions / self._target
        exe = folder / match.group("exe")
        try:
            if not folder.is_dir():
                return None, f"{self._target} is not installed"
            if not exe.is_file():
                return None, f"{match.group('exe')} is missing from {self._target}"
            if not (folder / PLAYER_EXE).is_file():
                return None, f"{self._target} is incomplete (no {PLAYER_EXE})"
            if any(p.is_symlink() or os.path.isjunction(p) for p in (versions, folder, exe)):
                return None, "a folder on the way is a link or junction"
            if exe.resolve().parent != folder.resolve():
                return None, f"{self._target} resolves somewhere else"
            if folder.resolve().parent != versions.resolve():
                return None, f"{self._target} is not directly inside Roblox's Versions folder"
        except OSError as exc:
            return None, f"{self._target} could not be read ({exc.__class__.__name__})"
        return exe, None

    def launch(self, uri: Secret) -> None:
        value = uri.reveal()
        if not is_valid_launch_uri(value):
            raise ValidationError("Refusing to open an unexpected launch URI.")
        exe = self._resolve()[0]
        if exe is None:
            self._fallback.launch(uri)
            return
        try:
            self._popen(
                [str(exe), value],
                shell=False,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=NO_WINDOW,
            )
        except OSError as exc:
            raise LaunchError(f"Windows could not start Roblox: {exc}") from exc
