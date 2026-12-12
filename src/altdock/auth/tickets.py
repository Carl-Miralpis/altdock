"""Exchange a session cookie for a single-use Roblox launch ticket."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from altdock.auth.roblox_api import (
    AUTH_TICKET_URL,
    Poster,
    build_ticket_headers,
    default_post,
    describe_failure,
    parse_cookie_update,
)
from altdock.errors import InvalidSessionError, RobloxApiError
from altdock.security.secret import Secret

_CSRF_RE = re.compile(r"[\x21-\x7e]{1,256}")  # visible ASCII: no spaces, CR/LF or control chars


@dataclass(frozen=True, slots=True)
class TicketResult:
    """A launch ticket plus the newest session cookie.

    ``cookie`` is the value to store: the replacement Roblox sent via ``Set-Cookie`` if it
    rotated the session during this request, otherwise the cookie that was used.
    """

    ticket: Secret = field(repr=False)
    cookie: Secret = field(repr=False)
    rotated: bool


def request_auth_ticket(cookie: Secret, *, post: Poster = default_post) -> TicketResult:
    """Ask Roblox for a launch ticket.

    Roblox answers the first request with 403 and an ``x-csrf-token`` header; the request
    is then repeated with that token. Only the ticket endpoint is used, so no other
    account action can be triggered by this flow.
    """
    base_headers = build_ticket_headers(cookie)
    newest = cookie
    csrf: str | None = None
    for attempt in range(2):
        headers = dict(base_headers)
        if csrf is not None:
            headers["x-csrf-token"] = csrf
        result = post(AUTH_TICKET_URL, headers)

        update = parse_cookie_update(result.set_cookies)
        if update is not None:
            newest = update

        if result.status == 200:
            ticket = result.header("rbx-authentication-ticket")
            if not ticket:
                raise RobloxApiError("Roblox did not return a launch ticket.")
            return TicketResult(
                ticket=Secret(ticket),
                cookie=newest,
                rotated=newest.reveal() != cookie.reveal(),
            )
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
            f"Roblox refused the launch ticket request ({describe_failure(result)})."
        )
    raise RobloxApiError("Roblox refused the launch ticket request.")
