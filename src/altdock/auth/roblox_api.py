"""The one place altdock talks to Roblox's web API.

Every request goes through :func:`_check_url`, which allows only HTTPS requests to a fixed
list of exact (method, host, path) endpoints, and redirects are never followed, so a session
cookie can't be forwarded to any other host or reach an unexpected endpoint (such as logout).
Add an endpoint to ``ALLOWED_ENDPOINTS`` only when a feature needs it.

Roblox rotates ``.ROBLOSECURITY`` cookies: any response may carry a ``Set-Cookie`` header
with a replacement value, and the old value eventually stops working. Callers must store
the updated cookie (see :class:`SessionCheck`); Roblox documents this requirement on the
Developer Forum ("Upcoming .ROBLOSECURITY Cookie Format Changes").
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from altdock import __version__
from altdock.errors import InvalidSessionError, RobloxApiError, ValidationError
from altdock.security.redact import redact
from altdock.security.secret import Secret

AUTHENTICATED_USER_URL = "https://users.roblox.com/v1/users/authenticated"
AUTH_TICKET_URL = "https://auth.roblox.com/v1/authentication-ticket"
CLIENT_ASSERTION_URL = "https://auth.roblox.com/v1/client-assertion/"
SHARE_LINK_URL = "https://apis.roblox.com/sharelinks/v1/resolve-link"
MAX_ASSERTION_BYTES = 16 * 1024
# (method, host, path): the only requests altdock is allowed to make.
ALLOWED_ENDPOINTS: frozenset[tuple[str, str, str]] = frozenset(
    {
        ("GET", "users.roblox.com", "/v1/users/authenticated"),
        ("POST", "auth.roblox.com", "/v1/authentication-ticket"),
        # Roblox's own site fetches this "client assertion" and sends it with the ticket request.
        ("GET", "auth.roblox.com", "/v1/client-assertion/"),
        ("GET", "auth.roblox.com", "/v1/client-assertion"),
        # Turns a private server share link (roblox.com/share?code=...) into its real link code.
        ("POST", "apis.roblox.com", "/sharelinks/v1/resolve-link"),
    }
)
ALLOWED_HOSTS = frozenset(host for _method, host, _path in ALLOWED_ENDPOINTS)
REQUEST_TIMEOUT = 15.0
COOKIE_NAME = ".ROBLOSECURITY"

# Public avatar pictures. These requests carry no cookie and no account data: only a public
# user id goes out. They are kept apart from ALLOWED_ENDPOINTS (which guards every request
# that does carry a session) and are checked by their own, stricter functions below.
AVATAR_API_HOST = "thumbnails.roblox.com"
AVATAR_API_PATH = "/v1/users/avatar-headshot"
AVATAR_IMAGE_HOST_SUFFIX = ".rbxcdn.com"  # where Roblox serves thumbnail images from
AVATAR_SIZE = "150x150"
MAX_AVATAR_BYTES = 256 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class FetchResult(NamedTuple):
    """An HTTP response reduced to what altdock needs."""

    status: int
    body: bytes
    set_cookies: tuple[str, ...] = ()
    headers: tuple[tuple[str, str], ...] = ()

    def header(self, name: str) -> str | None:
        """Return a response header value (case-insensitive), if present."""
        wanted = name.lower()
        for key, value in self.headers:
            if key.lower() == wanted:
                return value
        return None


Fetcher = Callable[[str, Mapping[str, str]], FetchResult]
Poster = Callable[[str, Mapping[str, str]], FetchResult]
JsonPoster = Callable[[str, Mapping[str, str], bytes], FetchResult]


@dataclass(frozen=True, slots=True)
class RobloxUser:
    id: int
    name: str
    display_name: str


@dataclass(frozen=True, slots=True)
class SessionCheck:
    """Result of validating a session.

    ``cookie`` is the newest cookie value: the one Roblox sent via ``Set-Cookie`` if it
    rotated the session, otherwise the one that was checked. Always store this value.
    """

    user: RobloxUser
    cookie: Secret = field(repr=False)
    rotated: bool


def _check_url(url: str, method: str = "GET") -> None:
    parts = urlsplit(url)
    allowed = (
        parts.scheme == "https"
        and parts.port in (None, 443)
        and not parts.query
        and not parts.fragment
        and (method.upper(), parts.hostname or "", parts.path) in ALLOWED_ENDPOINTS
    )
    if not allowed:
        raise RobloxApiError("Blocked a request altdock is not allowed to make.")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


# The launch-ticket endpoint requires a JSON body (an empty object) and a JSON content type;
# without them Roblox answers HTTP 415. It is the only POST endpoint on the allow-list.
POST_BODY = b"{}"


def _build_request(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None
) -> urllib.request.Request:
    """Create the urllib request after checking it against the endpoint allow-list."""
    _check_url(url, method)
    return urllib.request.Request(  # noqa: S310
        url, data=body, headers=dict(headers), method=method
    )


def _request(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None = None
) -> FetchResult:
    request = _build_request(method, url, headers, body)
    opener = urllib.request.build_opener(_NoRedirect)

    def pairs(message: Any) -> tuple[tuple[str, str], ...]:
        return tuple((str(k).lower(), str(v)) for k, v in message.items())

    try:
        with opener.open(request, timeout=REQUEST_TIMEOUT) as response:  # noqa: S310
            cookies = tuple(response.headers.get_all("Set-Cookie") or ())
            return FetchResult(
                int(response.status), bytes(response.read()), cookies, pairs(response.headers)
            )
    except urllib.error.HTTPError as exc:
        try:
            error_body = exc.read(4096)
        except OSError:
            error_body = b""
        if exc.headers is None:
            return FetchResult(int(exc.code), error_body)
        cookies = tuple(exc.headers.get_all("Set-Cookie") or ())
        return FetchResult(int(exc.code), error_body, cookies, pairs(exc.headers))
    except (urllib.error.URLError, OSError) as exc:
        raise RobloxApiError(f"Could not reach Roblox: {exc.__class__.__name__}.") from exc


def default_fetch(url: str, headers: Mapping[str, str]) -> FetchResult:
    """GET ``url``. Redirects are not followed."""
    return _request("GET", url, headers)


def _client_assertion(headers: Mapping[str, str]) -> tuple[bytes, tuple[str, ...]] | FetchResult:
    """Fetch the client assertion roblox.com sends with the ticket request.

    Returns ``(json_body, set_cookie_headers)`` to POST, or a ``FetchResult`` (an error response
    such as 401) to hand straight back. If Roblox has no such endpoint the classic empty JSON
    object is used instead. The assertion is passed through unchanged, as a re-serialised JSON
    object; nothing in it is interpreted.
    """
    get_headers = {k: v for k, v in headers.items() if k.lower() != "x-csrf-token"}
    result = None
    for url in (CLIENT_ASSERTION_URL, CLIENT_ASSERTION_URL.rstrip("/")):
        result = _request("GET", url, get_headers)
        if result.status != 404:
            break
    else:
        return POST_BODY, ()  # the endpoint doesn't exist: use the classic body
    if result is None or result.status != 200:
        return result if result is not None else FetchResult(0, b"")
    if len(result.body) > MAX_ASSERTION_BYTES:
        raise RobloxApiError("Roblox returned an unexpectedly large client assertion.")
    try:
        data = json.loads(result.body)
    except ValueError as exc:
        raise RobloxApiError("Roblox returned an unreadable client assertion.") from exc
    if not isinstance(data, dict):
        raise RobloxApiError("Roblox returned an unexpected client assertion.")
    return json.dumps(data, separators=(",", ":")).encode("utf-8"), result.set_cookies


def default_post(url: str, headers: Mapping[str, str]) -> FetchResult:
    """POST ``url`` with a JSON body. Redirects are not followed.

    For the launch-ticket endpoint the body is a fresh client assertion (see above), fetched
    before every attempt; any cookie Roblox rotates while doing so is passed back to the caller.
    """
    body = POST_BODY
    inherited: tuple[str, ...] = ()
    if url == AUTH_TICKET_URL:
        prepared = _client_assertion(headers)
        if isinstance(prepared, FetchResult):
            return prepared
        body, inherited = prepared
    result = _request("POST", url, headers, body)
    if inherited:
        result = result._replace(set_cookies=inherited + result.set_cookies)
    if url == AUTH_TICKET_URL:  # remember which body style was sent, for diagnostics
        style = "used" if body != POST_BODY else "absent"
        result = result._replace(headers=(*result.headers, ("x-altdock-assertion", style)))
    return result


def default_post_json(url: str, headers: Mapping[str, str], body: bytes) -> FetchResult:
    """POST a JSON ``body`` to an allow-listed endpoint. Redirects are not followed."""
    return _request("POST", url, headers, body)


_MESSAGE_CLEAN = re.compile(r"[^\x20-\x7e]")


def describe_failure(result: FetchResult) -> str:
    """A short, safe explanation of a failed Roblox response (status plus Roblox's own message)."""
    parts = [f"HTTP {result.status}"]
    try:
        errors = json.loads(result.body).get("errors") if result.body else None
        first = errors[0] if isinstance(errors, list) and errors else None
        message = first.get("message") if isinstance(first, dict) else None
    except (ValueError, AttributeError):
        message = None
    if isinstance(message, str) and message:
        parts.append(_MESSAGE_CLEAN.sub("", message)[:120])
    elif result.body:
        snippet = _MESSAGE_CLEAN.sub("", result.body[:80].decode("utf-8", "replace")).strip()
        if snippet:
            parts.append(f"body starts: {snippet!r}")
    challenge = result.header("rblx-challenge-type")
    if challenge:
        parts.append("challenge: " + _MESSAGE_CLEAN.sub("", challenge)[:40])
    retry = result.header("retry-after")
    if retry:
        parts.append("retry after " + _MESSAGE_CLEAN.sub("", retry)[:10] + "s")
    assertion = result.header("x-altdock-assertion")
    if assertion:
        parts.append("client assertion: " + assertion)
    return redact(parts[0] + (" (" + "; ".join(parts[1:]) + ")" if len(parts) > 1 else ""))


def set_cookies_of(result: FetchResult) -> tuple[str, ...]:
    """The ``Set-Cookie`` headers of a response (plain ``(status, body)`` tuples have none)."""
    return result.set_cookies if isinstance(result, FetchResult) else ()


def parse_cookie_update(set_cookies: Iterable[str]) -> Secret | None:
    """Return the new ``.ROBLOSECURITY`` value from ``Set-Cookie`` headers, if any.

    Empty values (a cookie being cleared) and values with control characters are ignored.
    """
    latest: str | None = None
    for header in set_cookies:
        name, _, rest = header.partition("=")
        if name.strip().upper() != COOKIE_NAME:
            continue
        value = rest.split(";", 1)[0].strip()
        if value and "\r" not in value and "\n" not in value:
            latest = value
    return Secret(latest) if latest else None


def _cookie_header(cookie: Secret) -> str:
    value = cookie.reveal()
    if not value or "\r" in value or "\n" in value:
        raise ValidationError("The session cookie is empty or contains invalid characters.")
    return f"{COOKIE_NAME}={value}"


def build_authenticated_user_request(cookie: Secret) -> tuple[str, dict[str, str]]:
    """The URL and headers for the "who am I" request. Validates the cookie text."""
    header = _cookie_header(cookie)
    _check_url(AUTHENTICATED_USER_URL)
    return AUTHENTICATED_USER_URL, {
        "Cookie": header,
        "Accept": "application/json",
        "User-Agent": f"altdock/{__version__}",
    }


def build_ticket_headers(cookie: Secret) -> dict[str, str]:
    """Headers for the launch-ticket request (Roblox checks Referer/Origin on this endpoint)."""
    header = _cookie_header(cookie)
    return {
        "Cookie": header,
        "Content-Type": "application/json",
        "Referer": "https://www.roblox.com/",
        "Origin": "https://www.roblox.com",
        "Accept": "application/json",
        "User-Agent": f"altdock/{__version__}",
    }


def fetch_authenticated_session(cookie: Secret, *, fetch: Fetcher = default_fetch) -> SessionCheck:
    """Ask Roblox who this cookie belongs to, and pick up any cookie rotation."""
    url, headers = build_authenticated_user_request(cookie)
    result = fetch(url, headers)
    status, body = result[0], result[1]
    update = parse_cookie_update(set_cookies_of(result))
    if status == 401:
        raise InvalidSessionError("Roblox rejected this session (expired or logged out).")
    if status != 200:
        raise RobloxApiError(f"Unexpected response from Roblox (HTTP {status}).")
    try:
        data = json.loads(body)
        name = str(data["name"])
        user = RobloxUser(
            id=int(data["id"]),
            name=name,
            display_name=str(data.get("displayName") or name),
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise RobloxApiError("Roblox returned data in an unexpected format.") from exc
    rotated = update is not None and update.reveal() != cookie.reveal()
    return SessionCheck(user=user, cookie=update if update is not None else cookie, rotated=rotated)


def fetch_authenticated_user(cookie: Secret, *, fetch: Fetcher = default_fetch) -> RobloxUser:
    """Like :func:`fetch_authenticated_session` but returns only the user."""
    return fetch_authenticated_session(cookie, fetch=fetch).user


# -- public avatar pictures ---------------------------------------------------------------


def avatar_lookup_url(user_id: int) -> str:
    """The thumbnail API URL for one user's headshot. Only a plain number is ever inserted."""
    if isinstance(user_id, bool) or not isinstance(user_id, int) or not 0 < user_id < 2**53:
        raise ValidationError("Not a Roblox user id.")
    return (
        f"https://{AVATAR_API_HOST}{AVATAR_API_PATH}"
        f"?userIds={user_id}&size={AVATAR_SIZE}&format=Png&isCircular=false"
    )


def _check_avatar_url(url: str) -> None:
    parts = urlsplit(url)
    host = parts.hostname or ""
    api = host == AVATAR_API_HOST and parts.path == AVATAR_API_PATH
    image = host.endswith(AVATAR_IMAGE_HOST_SUFFIX) and len(host) > len(AVATAR_IMAGE_HOST_SUFFIX)
    if not (
        parts.scheme == "https"
        and parts.port in (None, 443)
        and parts.username is None
        and parts.password is None
        and not parts.fragment
        and (api or image)
    ):
        raise RobloxApiError("Blocked a request altdock is not allowed to make.")


def _public_get(url: str) -> FetchResult:
    """GET a public avatar URL: no cookies, no redirects, a size limit on the body."""
    _check_avatar_url(url)
    request = urllib.request.Request(  # noqa: S310
        url,
        headers={"Accept": "application/json, image/png", "User-Agent": f"altdock/{__version__}"},
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=REQUEST_TIMEOUT) as response:  # noqa: S310
            return FetchResult(int(response.status), bytes(response.read(MAX_AVATAR_BYTES + 1)))
    except urllib.error.HTTPError as exc:
        return FetchResult(int(exc.code), b"")
    except (urllib.error.URLError, OSError) as exc:
        raise RobloxApiError(f"Could not reach Roblox: {exc.__class__.__name__}.") from exc


def fetch_avatar_png(
    user_id: int, *, get: Callable[[str], FetchResult] = _public_get
) -> bytes | None:
    """The user's headshot as PNG bytes, or ``None`` when Roblox has none (yet) to give."""
    lookup = get(avatar_lookup_url(user_id))
    if lookup.status != 200 or len(lookup.body) > MAX_AVATAR_BYTES:
        return None
    try:
        entry = json.loads(lookup.body)["data"][0]
        state, image_url = entry["state"], entry["imageUrl"]
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    if state != "Completed" or not isinstance(image_url, str):
        return None
    try:
        image = get(image_url)
    except RobloxApiError:
        return None
    if image.status != 200 or len(image.body) > MAX_AVATAR_BYTES:
        return None
    return image.body if image.body.startswith(PNG_SIGNATURE) else None
