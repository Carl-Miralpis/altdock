"""Turn a Roblox private server *share link* into a launchable private server.

New-style links (``roblox.com/share?code=...&type=Server``) hide the private server's real link
code. Roblox's site resolves them with one request, and so does altdock (the same call the
Astro Account Manager makes): ``POST apis.roblox.com/sharelinks/v1/resolve-link`` with
``{"linkId": <code>, "linkType": "Server"}``. It needs a signed-in session, so one of your own
accounts is used; the answer is the place and the private server's link code.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from altdock.auth.roblox_api import (
    SHARE_LINK_URL,
    JsonPoster,
    build_ticket_headers,
    default_post_json,
    describe_failure,
    parse_cookie_update,
)
from altdock.errors import InvalidSessionError, RobloxApiError, ValidationError
from altdock.security.secret import Secret
from altdock.servers import LINK_CODE_RE

MAX_RESPONSE_BYTES = 64 * 1024
_CSRF_RE = re.compile(r"[\x21-\x7e]{1,256}")  # visible ASCII, as for launch tickets
_CLEAN = re.compile(r"[^\x20-\x7e]")


@dataclass(frozen=True, slots=True)
class ResolvedLink:
    place_id: int
    link_code: str
    cookie: Secret = field(repr=False)  # the newest session cookie (Roblox may rotate it)
    rotated: bool


def _read_invite(body: bytes, cookie: Secret, original: Secret) -> ResolvedLink:
    if len(body) > MAX_RESPONSE_BYTES:
        raise RobloxApiError("Roblox returned an unexpectedly large share link response.")
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise RobloxApiError("Roblox returned an unreadable share link response.") from exc
    invite = data.get("privateServerInviteData") if isinstance(data, dict) else None
    if not isinstance(invite, dict):
        raise RobloxApiError("That share link is not an invite to a private server.")
    status = _CLEAN.sub("", str(invite.get("status", ""))).strip()[:30]
    if status.casefold() != "valid":
        state = status.lower() or "unknown"
        raise RobloxApiError(f"Roblox reports this private server link as {state}.")
    try:
        place_id = int(invite.get("placeId") or 0)
    except (TypeError, ValueError):
        place_id = 0
    if place_id <= 0:
        raise RobloxApiError("Roblox did not say which place that share link belongs to.")
    code = next(
        (
            invite[key]
            for key in ("linkCode", "inviteCode", "code")
            if isinstance(invite.get(key), str) and LINK_CODE_RE.fullmatch(invite[key])
        ),
        None,
    )
    if code is None:
        raise RobloxApiError("Roblox did not return a usable private server code.")
    return ResolvedLink(place_id, code, cookie, cookie.reveal() != original.reveal())


def resolve_share_link(
    cookie: Secret, code: str, *, post: JsonPoster = default_post_json
) -> ResolvedLink:
    """Resolve a share link code with one account's session (CSRF handshake included)."""
    if not LINK_CODE_RE.fullmatch(code):
        raise ValidationError("That share link code is invalid.")
    body = json.dumps({"linkId": code, "linkType": "Server"}, separators=(",", ":")).encode()
    base_headers = build_ticket_headers(cookie)  # Cookie, JSON content type, Referer, Origin
    newest, csrf = cookie, None
    for attempt in range(2):
        headers = dict(base_headers)
        if csrf is not None:
            headers["x-csrf-token"] = csrf
        result = post(SHARE_LINK_URL, headers, body)
        update = parse_cookie_update(result.set_cookies)
        if update is not None:
            newest = update
        if result.status == 200:
            return _read_invite(result.body, newest, cookie)
        if result.status == 401:
            raise InvalidSessionError("Roblox rejected this session (expired or logged out).")
        if result.status == 403 and attempt == 0:
            token = result.header("x-csrf-token")
            if not token or not _CSRF_RE.fullmatch(token):
                raise RobloxApiError(
                    f"Roblox did not provide a usable CSRF token ({describe_failure(result)})."
                )
            csrf = token
            continue
        raise RobloxApiError(
            f"Roblox refused to resolve that share link ({describe_failure(result)})."
        )
    raise RobloxApiError("Roblox refused to resolve that share link.")
