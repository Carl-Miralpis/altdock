"""Chrome DevTools Protocol helpers (loopback only)."""

from __future__ import annotations

import http.client
import json
from typing import Any
from urllib.parse import urlsplit

from altdock.auth.ws import WebSocket
from altdock.errors import CdpError

LOOPBACK = "127.0.0.1"


class CdpConnection:
    """Send CDP commands over a WebSocket and wait for the matching reply."""

    def __init__(self, ws: WebSocket) -> None:
        self._ws = ws
        self._next_id = 1

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        message_id = self._next_id
        self._next_id += 1
        self._ws.send_text(json.dumps({"id": message_id, "method": method, "params": params or {}}))
        while True:
            raw = self._ws.recv_text()
            try:
                message = json.loads(raw)
            except ValueError as exc:
                raise CdpError("The browser sent invalid JSON.") from exc
            if not isinstance(message, dict) or message.get("id") != message_id:
                continue  # an event, or a reply to something else
            error = message.get("error")
            if error is not None:
                detail = error.get("message", "unknown error") if isinstance(error, dict) else error
                raise CdpError(f"{method} failed: {detail}")
            result = message.get("result", {})
            return result if isinstance(result, dict) else {}

    def close(self) -> None:
        self._ws.close()


def fetch_browser_ws_path(port: int, *, timeout: float = 2.0) -> str:
    """Ask the debugging port for the browser-level WebSocket path."""
    conn = http.client.HTTPConnection(LOOPBACK, port, timeout=timeout)
    try:
        conn.request("GET", "/json/version")
        response = conn.getresponse()
        body = response.read()
        status = response.status
    except (OSError, http.client.HTTPException) as exc:
        raise CdpError(f"Browser debugging endpoint not ready: {exc}") from exc
    finally:
        conn.close()
    if status != 200:
        raise CdpError(f"Browser debugging endpoint returned HTTP {status}.")
    try:
        url = json.loads(body)["webSocketDebuggerUrl"]
        path = urlsplit(str(url)).path
    except (ValueError, KeyError, TypeError) as exc:
        raise CdpError("Browser debugging endpoint returned unexpected data.") from exc
    if not path.startswith("/devtools/"):
        raise CdpError("Browser debugging endpoint returned an unexpected path.")
    return path


def connect_browser(port: int, *, timeout: float = 10.0) -> CdpConnection:
    """Open a CDP connection to the browser listening on ``port``."""
    path = fetch_browser_ws_path(port)
    return CdpConnection(WebSocket(LOOPBACK, port, path, timeout=timeout))
