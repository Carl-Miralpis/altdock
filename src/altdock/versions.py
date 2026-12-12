"""Roblox's version folders: which one is current, which are stale, is an install progressing.

Roblox never updates a client in place. Every release is installed into a fresh
``%LOCALAPPDATA%\\Roblox\\Versions\\version-<hash>`` folder, Windows is pointed at it (the
``roblox-player:`` link handler), and the old folder is deleted later, but only if nothing is
still running from it. A long-running altdock keeps clients open for days, so old folders pile
up, and Roblox Studio keeps its own ``version-*`` folders in the very same place.

This module only *reads* that layout, plus one careful clean-up: removing player folders that
are no longer current. It never touches Studio folders, never touches a folder that is
(or might be) the current one, and does nothing while a Roblox client or installer is running.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from altdock.settings import PLAYER_EXE, roblox_directory

# Real folders are ``version-`` plus 16 hex digits; only plain alphanumerics are ever accepted,
# so a crafted name can never reach outside the Versions folder.
_VERSION_NAME = re.compile(r"version-[0-9A-Za-z]+")
_COMMAND_VERSION = re.compile(r"[\\/]Versions[\\/](version-[0-9A-Za-z]+)[\\/]", re.IGNORECASE)
_MAX_WALK = 100_000  # stop counting files after this many (a safety net, never reached normally)


def versions_dir(roblox_dir: Path | None = None) -> Path:
    return (roblox_dir or roblox_directory()) / "Versions"


def _is_link(path: Path) -> bool:
    return path.is_symlink() or os.path.isjunction(path)


def player_versions(roblox_dir: Path | None = None) -> list[Path]:
    """Complete Roblox Player folders (they hold the player exe), oldest first."""
    root = versions_dir(roblox_dir)
    if not root.is_dir():
        return []
    found = [
        d
        for d in root.glob("version-*")
        if _VERSION_NAME.fullmatch(d.name)
        and d.is_dir()
        and not _is_link(d)
        and (d / PLAYER_EXE).is_file()
    ]
    return sorted(found, key=_installed_at)


def _installed_at(folder: Path) -> tuple[float, str]:
    try:
        return ((folder / PLAYER_EXE).stat().st_mtime, folder.name)
    except OSError:
        return (0.0, folder.name)


def registered_version(command: str | None) -> str | None:
    """The version folder name inside the ``roblox-player:`` handler command, if there is one.

    Roblox re-registers the handler to the new folder on every update, so this is the folder
    Windows will launch. A third-party launcher (Bloxstrap, Fishstrap...) registers its own
    path instead, which returns ``None`` here.
    """
    if not command:
        return None
    match = _COMMAND_VERSION.search(command)
    return match.group(1) if match else None


def read_protocol_command() -> str | None:
    """The command Windows runs for ``roblox-player:`` links (``None`` off Windows)."""
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"roblox-player\shell\open\command") as key:
            value, _kind = winreg.QueryValueEx(key, "")
    except OSError:
        return None
    return value if isinstance(value, str) else None


def stale_player_versions(roblox_dir: Path | None = None, command: str | None = None) -> list[Path]:
    """Player folders that are safe to delete: every complete one except the current ones.

    "Current" means the folder the link handler points at *and* the newest installed folder
    (they differ for a moment while an update is registering). If the handler does not point
    into this Versions folder, nothing is stale: altdock cannot tell what is current.
    """
    current = registered_version(command)
    folders = player_versions(roblox_dir)
    if current is None or current not in {d.name for d in folders}:
        return []
    keep = {current, folders[-1].name}
    return [d for d in folders if d.name not in keep]


def _make_writable_and_retry(func: Callable[[str], object], path: str, _exc: BaseException) -> None:
    os.chmod(path, stat.S_IWRITE)  # Windows refuses to delete read-only files
    func(path)


def _remove_tree(path: Path) -> None:
    shutil.rmtree(path, onexc=_make_writable_and_retry)


def clean_old_versions(
    *,
    list_pids: Callable[[], set[int]],
    installer_running: Callable[[], bool],
    roblox_dir: Path | None = None,
    command: str | None = None,
    remove: Callable[[Path], None] = _remove_tree,
) -> list[str]:
    """Delete stale player folders and return their names.

    Does nothing while any Roblox client or installer is running: files in use cannot be
    deleted, and an installer may be about to make one of these folders current. A folder
    that cannot be removed is skipped (Roblox will clean it up itself later).
    """
    if list_pids() or installer_running():
        return []
    removed: list[str] = []
    for folder in stale_player_versions(roblox_dir, command):
        try:
            remove(folder)
        except OSError:
            continue
        removed.append(folder.name)
    return removed


def _shallow(folder: Path) -> tuple[object, ...]:
    """Names of a folder's entries, plus the size and time of its files: changes as files come
    and go or grow, and is identical between two looks when nothing happens.

    Files are measured with ``os.stat``, not the directory listing's own copy: on Windows that
    copy is refreshed lazily, so it can lag behind a file that is still being written and make
    two looks at an idle folder differ. A folder's own time is left out for the same reason.
    """
    found: list[tuple[object, ...]] = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        found.append((entry.name,))
                    else:
                        st = os.stat(entry.path)
                        found.append((entry.name, st.st_size, st.st_mtime_ns))
                except OSError:
                    continue  # it vanished while we looked
    except OSError:
        return ()
    return tuple(sorted(found, key=lambda item: str(item[0])))


def _deep(folder: Path) -> tuple[int, int]:
    """(file count, total bytes) under a folder: changes while an installer extracts into it."""
    count = total = 0
    for current, _dirs, names in os.walk(folder):
        for name in names:
            try:
                total += os.stat(os.path.join(current, name)).st_size
            except OSError:
                continue
            count += 1
            if count >= _MAX_WALK:
                return count, total
    return count, total


def install_activity(roblox_dir: Path | None = None, temp_dir: Path | None = None) -> object:
    """A cheap fingerprint of what Roblox's installer is doing right now.

    It changes while an install is downloading or extracting (growing package files, new
    version folders, files appearing in the newest folder) and stays identical while the
    installer is idle, which is what a stuck installer looks like (typically an error window
    waiting for someone to click OK). Compare two fingerprints with ``==``.
    """
    root = roblox_dir or roblox_directory()
    scratch = temp_dir or Path(tempfile.gettempdir()) / "Roblox"
    versions = root / "Versions"
    parts: list[object] = [_shallow(root / "Downloads"), _shallow(scratch), _shallow(versions)]
    try:
        newest = max(
            (d for d in versions.glob("version-*") if d.is_dir() and not _is_link(d)),
            key=lambda d: d.stat().st_mtime,
            default=None,
        )
    except OSError:
        newest = None
    if newest is not None:
        parts.append(_deep(newest))
    return tuple(parts)
