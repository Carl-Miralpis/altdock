"""What Roblox's disconnect codes mean, and what to do about them.

Not every disconnect should be answered with a relaunch. If another device signs in to the same
account (273), or a game kicks you (267), relaunching would just fight you or get kicked again.
``prefer_new_server`` says whether the server is probably gone or unreachable (so the next
attempt should take a *new* server) rather than still there (so rejoining the same one is fine).
The catalog follows the Astro Account Manager. A code that isn't listed is retried, because that
is the safer way to stay online; the log still shows its number.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DisconnectReason:
    code: int | None
    label: str
    category: str
    retryable: bool
    prefer_new_server: bool = False


# code: (label, category, retryable, prefer a new server)
_NETWORK = ("Lost connection to the game server", "network", True, True)
_CATALOG: dict[int, tuple[str, str, bool, bool]] = {
    256: ("The game server is shutting down", "shutdown", True, True),
    260: _NETWORK,
    264: ("This account joined from another device", "duplicate", False, False),
    266: ("Lost connection after a network timeout", "network", True, True),
    267: ("Kicked by the game", "kicked", False, False),
    268: ("The client was asked to rejoin", "rejoin", True, True),
    269: ("Disconnected by the client", "client", True, False),
    270: ("Disconnected by the security policy", "security", False, False),
    271: ("The server shut down after every player left", "shutdown", True, True),
    272: ("The client could not finish loading the place", "client", True, False),
    273: ("This account joined from another device", "duplicate", False, False),
    274: ("The game server shut down", "shutdown", True, True),
    275: _NETWORK,
    276: _NETWORK,
    277: _NETWORK,
    278: ("Disconnected for being idle too long", "idle", True, False),
    279: ("The connection attempt failed", "join", True, True),
    280: ("The place could not be joined", "join", True, True),
    281: _NETWORK,
    282: _NETWORK,
    284: ("The teleport failed", "teleport", True, True),
    285: ("The teleport target could not be reached", "teleport", True, True),
    286: ("This place is restricted for this account", "restricted", False, False),
}


def classify_disconnect(code: int | None) -> DisconnectReason:
    """Describe a disconnect code and say whether (and where) rejoining makes sense."""
    if code is None:
        label = "The session ended without a disconnect code"
        return DisconnectReason(None, label, "unknown", True)
    entry = _CATALOG.get(code)
    if entry is None:
        return DisconnectReason(code, f"Disconnect code {code} is not documented", "unknown", True)
    label, category, retryable, prefer_new = entry
    return DisconnectReason(code, label, category, retryable, prefer_new)
