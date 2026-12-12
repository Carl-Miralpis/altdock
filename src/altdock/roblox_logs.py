"""Read Roblox's own log files to notice when a client has been disconnected.

A client can be kicked or lose its connection and still leave its window open on an error
screen, so watching the process alone misses it. Each client writes
``%LOCALAPPDATA%\\Roblox\\logs\\<version>_<time>_Player_<id>_last.log`` and logs a line like
``[FLog::Network] Sending disconnect with reason: 277``. Files are only ever read.
"""

from __future__ import annotations

import os
import re
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

DISCONNECT_RE = re.compile(r"\[FLog::Network\]\s*Sending disconnect with reason:\s*(?P<code>\d+)")
PLAYER_LOG_RE = re.compile(
    r"(?!.*CrashHandler)[A-Za-z0-9][A-Za-z0-9_.-]{0,255}_Player_[A-Za-z0-9_.-]{1,256}_last\.log"
)
JOIN_RE = re.compile(
    r"\[FLog::Output\]\s*!\s*Joining game\s+'(?P<job>[A-Za-z0-9-]{1,128})'\s+place\s+(?P<place>\d+)"
)
LOG_STAMP_RE = re.compile(r"_(\d{8}T\d{6}Z)_Player_")
# Lines worth showing as context when a client disconnects (Roblox's own words, no credentials).
TELEPORT_RE = re.compile(r"UgcExperienceController:\s*doTeleport\b")
# Roblox's teleport log line carries the login ticket ("ticket={...}"): never repeat it.
TICKET_RE = re.compile(r"(?i)((?:client|auth)?ticket\W{0,3}[:=]\s*)\S+")
CONTEXT_RE = re.compile(r"(?i)disconnect|kick|idle|shutdown|connection|lost|teleport|timeout|error")
CONTEXT_LINES = 6
# Lines that explain why a client switched Roblox versions (the server's version, the channel...).
CLUE_RE = re.compile(
    r"(?i)rcc|channel|client ?version|mismatch|out ?of ?date|outdated|newer|upgrad"
)
# ...but never anything that could hold a credential.
SECRET_RE = re.compile(r"(?i)ticket|cookie|token|roblosecurity|gameinfo|authenticat|password|key")
CLUE_LINES = 10
CHANNEL_SET_RE = re.compile(r"RobloxChannel has been set to (?P<channel>[A-Za-z0-9_-]{1,80})")
# The same updater line also names the version folder Roblox installs for that channel.
VERSION_FOLDER_RE = re.compile(
    r'version response:\s*\{[^}]*?"clientVersionUpload"\s*:\s*"(?P<folder>version-[0-9A-Za-z]+)"'
)
# The updater's answer, written within a second of a client starting: the build that is current
# for this client's channel. The client's own build is the first part of its log file name.
VERSION_RESPONSE_RE = re.compile(
    r'UpdateController\]\s*version response:\s*\{[^}]*?"version"\s*:\s*"(?P<version>[0-9.]+)"'
)
LAUNCH_TOLERANCE = timedelta(seconds=3)
MAX_READ_BYTES = 256 * 1024
MAX_LINE_BYTES = 8192
MAX_DIRECTORY_ENTRIES = 5000


def logs_directory() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / "AppData" / "Local"
    return root / "Roblox" / "logs"


def log_start_time(name: str) -> datetime | None:
    """When the client that wrote this log started (UTC), read from the file name."""
    match = LOG_STAMP_RE.search(name)
    if match is None:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class LogEvent:
    kind: str  # "disconnect", "joined" or "teleport"
    code: int
    context: tuple[str, ...] = field(default=(), compare=False)  # Roblox's lines just before it
    job_id: str = field(default="", compare=False)  # for "joined": the server's job id
    place_id: int = field(default=0, compare=False)  # for "joined": the place joined


class LogTailer:
    """Reads new lines from one log file and reports disconnects."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._offset = 0
        self._partial = b""
        self._recent: deque[str] = deque(maxlen=CONTEXT_LINES)

    def poll(self) -> list[LogEvent]:
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        if size < self._offset:  # the file was replaced or truncated: start over
            self._offset, self._partial = 0, b""
        if size == self._offset:
            return []
        try:
            with self.path.open("rb") as handle:
                handle.seek(self._offset)
                chunk = handle.read(min(size - self._offset, MAX_READ_BYTES))
        except OSError:
            return []
        self._offset += len(chunk)
        *lines, self._partial = (self._partial + chunk).split(b"\n")
        if len(self._partial) > MAX_LINE_BYTES:
            self._partial = b""
        events: list[LogEvent] = []
        for raw in lines:
            if len(raw) > MAX_LINE_BYTES:
                continue
            text = raw.decode("utf-8", "replace")
            if TELEPORT_RE.search(text):
                events.append(LogEvent("teleport", 0))  # the game is moving this client elsewhere
            joined = JOIN_RE.search(text)
            if joined:
                job, place = joined.group("job"), int(joined.group("place"))
                events.append(LogEvent("joined", 0, job_id=job, place_id=place))
            match = DISCONNECT_RE.search(text)
            if match:
                events.append(LogEvent("disconnect", int(match.group("code")), tuple(self._recent)))
            if CONTEXT_RE.search(text):
                clean = "".join(ch for ch in text if ch.isprintable()).strip()
                self._recent.append(TICKET_RE.sub(r"\1[hidden]", clean)[:200])
        return events

    @property
    def build(self) -> str:
        """The Roblox build this client runs (the first part of its log file name)."""
        return self.path.name.split("_")[0]

    def version_response(self) -> str | None:
        """The build Roblox's updater says is current for this client's channel, if logged yet."""
        try:
            with self.path.open("rb") as handle:
                data = handle.read(MAX_READ_BYTES)
        except OSError:
            return None
        found = VERSION_RESPONSE_RE.findall(data.decode("utf-8", "replace"))
        return found[-1] if found else None

    def is_current(self) -> bool | None:
        """Is this client already on the build its channel wants? ``False`` means Roblox is about
        to switch versions (and close every client); ``None`` means its log does not say yet."""
        response = self.version_response()
        return None if response is None else response == self.build

    def _text(self) -> str:
        try:
            with self.path.open("rb") as handle:
                return handle.read(MAX_READ_BYTES).decode("utf-8", "replace")
        except OSError:
            return ""

    def channel(self) -> str | None:
        """The Roblox channel this client was told to run (``production`` when pinned)."""
        found = CHANNEL_SET_RE.findall(self._text())
        return found[-1] if found else None

    def wanted_folder(self) -> str | None:
        """The version folder Roblox's updater names as current for this client's channel."""
        found = VERSION_FOLDER_RE.findall(self._text())
        return found[-1] if found else None

    def version_clues(self, limit: int = CLUE_LINES) -> list[str]:
        """Lines from this client's log that mention its version, channel or the server's version
        (read-only, credential-looking lines skipped, repeats dropped, each line shortened)."""
        try:
            with self.path.open("rb") as handle:
                data = handle.read(MAX_READ_BYTES)
        except OSError:
            return []
        found: list[str] = []
        for raw in data.split(b"\n"):
            if len(raw) > MAX_LINE_BYTES:
                continue
            text = "".join(ch for ch in raw.decode("utf-8", "replace") if ch.isprintable()).strip()
            if not CLUE_RE.search(text) or SECRET_RE.search(text):
                continue
            text = text[:220]
            if text not in found:
                found.append(text)
            if len(found) >= limit:
                break
        return found


class LogSource(Protocol):
    def snapshot(self) -> frozenset[str]: ...

    def claim(self, before: frozenset[str], since: datetime | None = None) -> LogTailer | None: ...


class RobloxLogs:
    """Finds the log file a newly launched client created."""

    def __init__(self, directory: Path | None = None) -> None:
        self._dir = directory or logs_directory()
        self._claimed: set[str] = set()

    def _player_logs(self) -> dict[str, float]:
        found: dict[str, float] = {}
        try:
            with os.scandir(self._dir) as entries:
                for count, entry in enumerate(entries):
                    if count >= MAX_DIRECTORY_ENTRIES:
                        break
                    name = entry.name
                    if PLAYER_LOG_RE.fullmatch(name) and "crashhandler" not in name.lower():
                        try:
                            found[entry.name] = entry.stat().st_mtime
                        except OSError:
                            continue
        except OSError:
            return {}
        return found

    def snapshot(self) -> frozenset[str]:
        return frozenset(self._player_logs())

    def files(self, limit: int = 5) -> list[Path]:
        """The newest player log files, newest first (for diagnostics)."""
        logs = self._player_logs()
        newest = sorted(logs, key=lambda n: logs[n], reverse=True)[:limit]
        return [self._dir / name for name in newest]

    def wanted_folder(self, channel: str, scan: int = 40) -> str | None:
        """The version folder Roblox last installed for ``channel``, from recent clients' logs.

        Every client logs its channel and the updater's answer a moment after it starts, so
        earlier runs already left the production folder's name on disk.
        """
        for path in self.files(limit=scan):
            tailer = LogTailer(path)
            folder = tailer.wanted_folder()
            if folder is not None and tailer.channel() == channel:
                return folder
        return None

    def claim(self, before: frozenset[str], since: datetime | None = None) -> LogTailer | None:
        """The log file that belongs to a launch that began at ``since`` (UTC).

        Several clients start a few seconds apart, so "the newest new file" would hand an early
        account a later account's log. Instead take the *earliest* unclaimed log created at or
        after the launch moment (read from the timestamp in its file name).
        """
        fresh = {
            name: mtime
            for name, mtime in self._player_logs().items()
            if name not in before and name not in self._claimed
        }
        if not fresh:
            return None
        if since is None:
            name = max(fresh, key=lambda n: fresh[n])
        else:
            cutoff = since - LAUNCH_TOLERANCE
            dated = [(t, n) for n in fresh if (t := log_start_time(n)) is not None and t >= cutoff]
            if not dated:
                return None  # nothing created since this launch yet; try again on the next tick
            name = min(dated)[1]
        self._claimed.add(name)
        return LogTailer(self._dir / name)
