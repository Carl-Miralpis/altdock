"""Which server a launch should join: any, the same one as before, or a private server.

Formats follow the Astro Account Manager: a specific public server is ``RequestGame`` with a
``gameId`` (the server's job id), and a private server is ``RequestPrivateGame`` with a ``linkCode``
(the ``privateServerLinkCode`` from the private server's link).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from altdock.errors import ValidationError

SERVER_MODES = ("any", "same", "private")
LINK_CODE_RE = re.compile(r"[A-Za-z0-9_-]{8,128}")
JOB_ID_RE = re.compile(r"[A-Za-z0-9-]{1,128}")


@dataclass(frozen=True, slots=True)
class ServerTarget:
    """A specific server to join. ``place_id`` overrides the run's place when set."""

    kind: str  # "job" (a specific public server) or "private"
    place_id: int | None = None
    job_id: str | None = None
    link_code: str | None = None


@dataclass(frozen=True, slots=True)
class ShareLink:
    """A new-style ``roblox.com/share?code=...&type=Server`` link: needs resolving online."""

    code: str


@dataclass(frozen=True, slots=True)
class PrivateServer:
    link_code: str
    place_id: int | None  # taken from the link when it contains one


def parse_private_server(text: object) -> PrivateServer | ShareLink:
    """Accept a private server link (``privateServerLinkCode=``), a share link, or a link code."""
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("Paste the private server link (or just its link code).")
    text = text.strip()
    if LINK_CODE_RE.fullmatch(text):
        return PrivateServer(text, None)
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise ValidationError("That is not a valid link.") from exc
    host = (parts.hostname or "").casefold()
    on_roblox = host == "roblox.com" or host.endswith(".roblox.com")
    if parts.scheme not in ("http", "https") or not on_roblox:
        raise ValidationError("Paste a roblox.com private server link, or just its link code.")
    if parts.path.rstrip("/").endswith("/share"):
        query = parse_qs(parts.query)
        if (query.get("type") or [""])[0].casefold() != "server":
            raise ValidationError("That share link is not for a private server (type=Server).")
        share_code = (query.get("code") or [""])[0]
        if not LINK_CODE_RE.fullmatch(share_code):
            raise ValidationError("That share link has no valid code=... part.")
        return ShareLink(share_code)
    code = (parse_qs(parts.query).get("privateServerLinkCode") or [""])[0]
    if not LINK_CODE_RE.fullmatch(code):
        raise ValidationError("That link has no privateServerLinkCode=... part.")
    place = re.search(r"/games/(\d{1,16})", parts.path)
    return PrivateServer(code, int(place.group(1)) if place else None)
