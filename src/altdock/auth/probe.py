"""A diagnostic that walks the launch-ticket flow and reports what Roblox answers.

Use it when launching stops working: it shows, step by step, the HTTP status, which headers
came back, the *shape* of each body (key names and types, never values) and the kind of
characters in the CSRF token. It prints no cookie, token, ticket or assertion value, so its
output is safe to paste into a bug report.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from altdock.auth import roblox_api
from altdock.auth.roblox_api import (
    AUTH_TICKET_URL,
    CLIENT_ASSERTION_URL,
    FetchResult,
    Poster,
    build_ticket_headers,
    default_post,
    describe_failure,
    parse_cookie_update,
    set_cookies_of,
)
from altdock.security.redact import redact
from altdock.security.secret import Secret

_CLEAN = re.compile(r"[^\x20-\x7e]")
_SAFE_VALUES = ("server", "content-type", "retry-after", "content-length")

Requester = Callable[[str, str, dict[str, str]], FetchResult]


def _names(result: FetchResult) -> str:
    names = sorted({k for k, _ in result.headers if not k.startswith("x-altdock")})
    return ", ".join(names) if names else "(none)"


def _safe_headers(result: FetchResult) -> str:
    shown = [
        f"{k}: {_CLEAN.sub('', result.header(k) or '')[:60]}"
        for k in _SAFE_VALUES
        if result.header(k)
    ]
    return " | ".join(shown) if shown else "(no common headers)"


def _shape(result: FetchResult) -> str:
    """Describe a body without revealing any of its values."""
    body = result.body
    if not body:
        return "empty body"
    try:
        data = json.loads(body)
    except ValueError:
        text = _CLEAN.sub("", body[:100].decode("utf-8", "replace")).strip()
        return redact(f"not JSON, {len(body)} bytes, starts: {text!r}")
    if isinstance(data, dict):
        if "errors" in data:
            return f"JSON errors: {describe_failure(result)}"
        fields = []
        for key, value in data.items():
            size = f"({len(value)})" if isinstance(value, str | list | dict) else ""
            fields.append(f"{_CLEAN.sub('', str(key))[:40]}: {type(value).__name__}{size}")
        return "JSON object {" + ", ".join(fields[:12]) + "}"
    return f"JSON {type(data).__name__}"


def _token_shape(token: str) -> str:
    others = sorted({c for c in token if not c.isalnum()})
    return f"length {len(token)}, non-alphanumeric characters: {others if others else 'none'}"


def probe_ticket(
    cookie: Secret,
    emit: Callable[[str], None],
    *,
    request: Requester | None = None,
    post: Poster = default_post,
) -> Secret | None:
    """Run the probe. Returns a rotated cookie if Roblox issued one (so it can be stored)."""
    send = request or (lambda method, url, headers: roblox_api._request(method, url, headers))
    headers = build_ticket_headers(cookie)
    newest: Secret | None = None

    def note_cookies(result: FetchResult) -> None:
        nonlocal newest
        update = parse_cookie_update(set_cookies_of(result))
        if update is not None and update.reveal() != cookie.reveal():
            newest = update
            emit("   (Roblox issued a replacement session cookie; it will be stored)")

    emit("Probing the launch-ticket flow. No secret values are printed.")
    emit("1. GET client-assertion")
    first = send("GET", CLIENT_ASSERTION_URL, headers)
    note_cookies(first)
    emit(f"   HTTP {first.status} | {_safe_headers(first)}")
    emit(f"   headers: {_names(first)}")
    emit(f"   body: {_shape(first)}")

    emit("2. POST authentication-ticket (no CSRF token yet)")
    second = post(AUTH_TICKET_URL, headers)
    note_cookies(second)
    emit(f"   HTTP {second.status} | {_safe_headers(second)}")
    emit(f"   headers: {_names(second)}")
    emit(f"   client assertion sent: {second.header('x-altdock-assertion') or 'n/a'}")
    emit(f"   body: {_shape(second)}")
    token = second.header("x-csrf-token")
    if second.status == 200 and second.header("rbx-authentication-ticket"):
        emit("   -> a ticket was issued without needing a CSRF token.")
        return newest
    if not token:
        emit("   x-csrf-token: ABSENT")
        emit("RESULT: Roblox did not hand out a CSRF token, so the flow cannot continue.")
        return newest
    emit(f"   x-csrf-token: present ({_token_shape(token)})")

    emit("3. POST authentication-ticket (with the CSRF token)")
    third = post(AUTH_TICKET_URL, {**headers, "x-csrf-token": token})
    note_cookies(third)
    emit(f"   HTTP {third.status} | {_safe_headers(third)}")
    emit(f"   headers: {_names(third)}")
    emit(f"   body: {_shape(third)}")
    ticket = third.header("rbx-authentication-ticket")
    if third.status == 200 and ticket:
        emit(f"   rbx-authentication-ticket: present (length {len(ticket)})")
        emit("RESULT: the flow works.")
    else:
        emit("   rbx-authentication-ticket: ABSENT")
        emit("RESULT: Roblox refused the final request.")
    return newest
