"""Make sure only one altdock UI runs at a time, and let a second launch reopen its window.

Two copies would fight over Roblox's singleton lock. The running server writes a small lock
file (its port plus a random reopen secret) in the user's data folder; a second ``altdock ui``
uses it to ask the running server for a fresh one-time link instead of starting another server.
A stale lock (the old process is gone) is detected because nothing answers on its port.
"""

from __future__ import annotations

import http.client
import json
import os
from dataclasses import dataclass
from pathlib import Path

LOCK_NAME = "ui.lock"
LOOPBACK = "127.0.0.1"


@dataclass(frozen=True, slots=True)
class InstanceInfo:
    port: int
    secret: str


def _lock_file(directory: Path) -> Path:
    return directory / LOCK_NAME


def write_lock(directory: Path, port: int, secret: str) -> None:
    path = _lock_file(directory)
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump({"port": port, "secret": secret}, handle)


def remove_lock(directory: Path) -> None:
    _lock_file(directory).unlink(missing_ok=True)


def read_lock(directory: Path) -> InstanceInfo | None:
    try:
        data = json.loads(_lock_file(directory).read_text(encoding="utf-8"))
        port, secret = data["port"], data["secret"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    port_ok = isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536
    secret_ok = isinstance(secret, str) and 8 <= len(secret) <= 200
    return InstanceInfo(port, secret) if port_ok and secret_ok else None


def quit_existing(directory: Path, *, timeout: float = 3.0) -> bool:
    """Ask a running altdock UI to shut down (closing the clients it started)."""
    info = read_lock(directory)
    if info is None:
        return False
    conn = http.client.HTTPConnection(LOOPBACK, info.port, timeout=timeout)
    try:
        conn.request("POST", "/quit", headers={"X-Altdock-Reopen": info.secret})
        response = conn.getresponse()
        response.read(1024)
        return response.status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def reopen_existing(directory: Path, *, timeout: float = 2.0) -> str | None:
    """Ask a running altdock UI for a fresh one-time link. ``None`` means none is running."""
    info = read_lock(directory)
    if info is None:
        return None
    conn = http.client.HTTPConnection(LOOPBACK, info.port, timeout=timeout)
    try:
        conn.request("POST", "/reopen", headers={"X-Altdock-Reopen": info.secret})
        response = conn.getresponse()
        body = response.read(4096)
        if response.status != 200:
            return None
        url = json.loads(body).get("url")
    except (OSError, http.client.HTTPException, ValueError, AttributeError):
        return None
    finally:
        conn.close()
    prefix = f"http://{LOOPBACK}:{info.port}/"
    return url if isinstance(url, str) and url.startswith(prefix) else None
