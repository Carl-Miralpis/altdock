"""A cheap "is the internet up?" check, so a Wi-Fi blip is not treated as a crash loop.

It only opens a TCP connection to Roblox's login host and closes it again: nothing is sent.
"""

from __future__ import annotations

import socket
from collections.abc import Callable
from typing import Any

HOST = "auth.roblox.com"
PORT = 443


def internet_available(
    timeout: float = 3.0, *, connect: Callable[..., Any] = socket.create_connection
) -> bool:
    try:
        with connect((HOST, PORT), timeout=timeout):
            return True
    except OSError:
        return False
