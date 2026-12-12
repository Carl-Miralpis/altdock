"""Where altdock keeps its local data."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "altdock"


def data_dir(*, create: bool = True) -> Path:
    """Return the per-user data directory.

    ``ALTDOCK_HOME`` overrides the default, which is ``%APPDATA%\\altdock`` on
    Windows and ``$XDG_DATA_HOME/altdock`` (or ``~/.local/share/altdock``) elsewhere.
    """
    override = os.environ.get("ALTDOCK_HOME")
    if override:
        base = Path(override)
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        root = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        base = root / APP_NAME
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        root = Path(xdg) if xdg else Path.home() / ".local" / "share"
        base = root / APP_NAME
    if create:
        base.mkdir(parents=True, exist_ok=True)
    return base


def database_path(*, create: bool = True) -> Path:
    """Return the path of the SQLite database file."""
    return data_dir(create=create) / "altdock.db"
