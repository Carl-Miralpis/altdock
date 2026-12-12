import json
from collections.abc import Mapping

import pytest

from altdock import __version__
from altdock.auth import roblox_api
from altdock.auth.roblox_api import (
    ALLOWED_HOSTS,
    RobloxUser,
    _check_url,
    fetch_authenticated_user,
)
from altdock.errors import InvalidSessionError, RobloxApiError, ValidationError
from altdock.security.secret import Secret


def _ok(_url: str, _headers: Mapping[str, str]) -> tuple[int, bytes]:
    return 200, json.dumps({"id": 42, "name": "Alt_One", "displayName": "One"}).encode()


def test_returns_the_authenticated_user() -> None:
    assert fetch_authenticated_user(Secret("cookie"), fetch=_ok) == RobloxUser(42, "Alt_One", "One")


def test_display_name_falls_back_to_username() -> None:
    def fetch(_u: str, _h: Mapping[str, str]) -> tuple[int, bytes]:
        return 200, json.dumps({"id": 1, "name": "Alt_One"}).encode()

    assert fetch_authenticated_user(Secret("c"), fetch=fetch).display_name == "Alt_One"


def test_request_carries_cookie_and_fixed_url() -> None:
    seen: dict[str, object] = {}

    def fetch(url: str, headers: Mapping[str, str]) -> tuple[int, bytes]:
        seen["url"], seen["headers"] = url, dict(headers)
        return _ok(url, headers)

    fetch_authenticated_user(Secret("my-cookie"), fetch=fetch)
    assert seen["url"] == "https://users.roblox.com/v1/users/authenticated"
    headers = seen["headers"]
    assert isinstance(headers, dict)
    assert headers["Cookie"] == ".ROBLOSECURITY=my-cookie"
    assert headers["User-Agent"] == f"altdock/{__version__}"


def test_401_means_invalid_session() -> None:
    with pytest.raises(InvalidSessionError):
        fetch_authenticated_user(Secret("c"), fetch=lambda *_: (401, b""))


@pytest.mark.parametrize("status", [403, 429, 500, 302])
def test_other_statuses_are_api_errors(status: int) -> None:
    with pytest.raises(RobloxApiError) as info:
        fetch_authenticated_user(Secret("c"), fetch=lambda *_: (status, b""))
    assert not isinstance(info.value, InvalidSessionError)


@pytest.mark.parametrize(
    "body", [b"not json", b"[]", b'{"name": "x"}', b'{"id": "abc", "name": "x"}']
)
def test_malformed_bodies_are_api_errors(body: bytes) -> None:
    with pytest.raises(RobloxApiError):
        fetch_authenticated_user(Secret("c"), fetch=lambda *_: (200, body))


@pytest.mark.parametrize("bad", ["", "a\r\nX-Evil: 1", "line\nbreak"])
def test_header_injection_and_empty_cookies_are_rejected(bad: str) -> None:
    with pytest.raises(ValidationError):
        fetch_authenticated_user(Secret(bad), fetch=_ok)


def test_errors_never_contain_the_cookie() -> None:
    secret = "SUPER-SECRET-COOKIE-VALUE"
    for status in (401, 500):
        with pytest.raises(RobloxApiError) as info:
            fetch_authenticated_user(Secret(secret), fetch=lambda *_, s=status: (s, b""))
        assert secret not in str(info.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://users.roblox.com/v1/users/authenticated",  # not https
        "https://evil.com/v1/users/authenticated",
        "https://users.roblox.com.evil.com/x",  # look-alike host
        "https://roblox.com/x",  # not on the allow-list
        "https://users.roblox.com:8443/x",  # odd port
        "ftp://users.roblox.com/x",
    ],
)
def test_check_url_blocks_everything_but_allowed_https_hosts(url: str) -> None:
    with pytest.raises(RobloxApiError):
        _check_url(url)


def test_check_url_allows_the_users_endpoint() -> None:
    _check_url("https://users.roblox.com/v1/users/authenticated")


def test_allow_list_only_contains_roblox_hosts() -> None:
    assert ALLOWED_HOSTS
    assert all(host.endswith(".roblox.com") for host in ALLOWED_HOSTS)


def test_default_fetch_refuses_disallowed_urls_without_any_network() -> None:
    with pytest.raises(RobloxApiError):
        roblox_api.default_fetch("https://evil.example/x", {"Cookie": "a=b"})


# ---- cookie rotation (Set-Cookie) ----------------------------------------------------

from altdock.auth.roblox_api import (  # noqa: E402
    FetchResult,
    fetch_authenticated_session,
    parse_cookie_update,
)

_USER_JSON = json.dumps({"id": 42, "name": "Alt_One", "displayName": "One"}).encode()


def test_parse_cookie_update_reads_the_new_value() -> None:
    update = parse_cookie_update(
        ["other=1; Path=/", ".ROBLOSECURITY=NEWVALUE; Domain=.roblox.com; Secure; HttpOnly"]
    )
    assert update is not None and update.reveal() == "NEWVALUE"


def test_parse_cookie_update_ignores_clears_and_noise() -> None:
    assert parse_cookie_update([]) is None
    assert parse_cookie_update(["session=abc"]) is None
    assert parse_cookie_update([".ROBLOSECURITY=; Max-Age=0"]) is None  # cookie being cleared
    assert parse_cookie_update([".ROBLOSECURITY"]) is None


def test_parse_cookie_update_takes_the_last_value_and_is_case_insensitive() -> None:
    update = parse_cookie_update([".roblosecurity=first; Path=/", ".ROBLOSECURITY=second"])
    assert update is not None and update.reveal() == "second"


def test_session_check_reports_rotation_and_returns_the_new_cookie() -> None:
    def fetch(_u: str, _h: Mapping[str, str]) -> FetchResult:
        return FetchResult(200, _USER_JSON, (".ROBLOSECURITY=ROTATED; Path=/",))

    result = fetch_authenticated_session(Secret("OLD"), fetch=fetch)
    assert result.rotated
    assert result.cookie.reveal() == "ROTATED"
    assert result.user.name == "Alt_One"
    assert "ROTATED" not in repr(result)


def test_session_check_without_set_cookie_keeps_the_original() -> None:
    result = fetch_authenticated_session(
        Secret("SAME"), fetch=lambda *_: FetchResult(200, _USER_JSON)
    )
    assert not result.rotated and result.cookie.reveal() == "SAME"


def test_resent_identical_cookie_is_not_a_rotation() -> None:
    def fetch(_u: str, _h: Mapping[str, str]) -> FetchResult:
        return FetchResult(200, _USER_JSON, (".ROBLOSECURITY=SAME; Path=/",))

    assert not fetch_authenticated_session(Secret("SAME"), fetch=fetch).rotated


# ---- exact-endpoint allow-list ---------------------------------------------------------

from altdock.auth.roblox_api import ALLOWED_ENDPOINTS, default_post  # noqa: E402


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("POST", "https://auth.roblox.com/v2/logout"),  # would log the account out
        ("POST", "https://auth.roblox.com/v1/logout"),
        ("GET", "https://auth.roblox.com/v1/authentication-ticket"),  # wrong method
        ("POST", "https://users.roblox.com/v1/users/authenticated"),  # wrong method
        ("GET", "https://users.roblox.com/v1/users/12345"),  # not on the list
        ("POST", "https://auth.roblox.com/v1/authentication-ticket?x=1"),  # query string
        ("POST", "https://auth.roblox.com/v1/authentication-ticket/"),  # exact path only
        ("POST", "http://auth.roblox.com/v1/authentication-ticket"),
        ("POST", "https://auth.roblox.com.evil.com/v1/authentication-ticket"),
    ],
)
def test_requests_outside_the_exact_endpoint_list_are_blocked(method: str, url: str) -> None:
    with pytest.raises(RobloxApiError):
        _check_url(url, method)


def test_the_two_expected_endpoints_are_allowed() -> None:
    _check_url("https://users.roblox.com/v1/users/authenticated", "GET")
    _check_url("https://auth.roblox.com/v1/authentication-ticket", "POST")


def test_no_allowed_endpoint_is_a_logout_or_account_changing_path() -> None:
    for _method, _host, path in ALLOWED_ENDPOINTS:
        assert "logout" not in path


def test_default_post_refuses_logout_without_touching_the_network() -> None:
    with pytest.raises(RobloxApiError):
        default_post("https://auth.roblox.com/v2/logout", {"Cookie": "a=b"})


# ---- request format (HTTP 415 regression) ----------------------------------------------

from altdock.auth.roblox_api import (  # noqa: E402
    POST_BODY,
    _build_request,
    build_ticket_headers,
)


def test_ticket_request_declares_a_json_content_type() -> None:
    headers = build_ticket_headers(Secret("COOKIE"))
    assert headers["Content-Type"] == "application/json"


def test_post_requests_carry_an_empty_json_object_body() -> None:
    assert POST_BODY == b"{}"
    request = _build_request(
        "POST",
        "https://auth.roblox.com/v1/authentication-ticket",
        build_ticket_headers(Secret("COOKIE")),
        POST_BODY,
    )
    assert request.get_method() == "POST"
    assert request.data == b"{}"
    assert request.get_header("Content-type") == "application/json"


def test_get_requests_have_no_body() -> None:
    request = _build_request(
        "GET", "https://users.roblox.com/v1/users/authenticated", {"Cookie": "a=b"}, None
    )
    assert request.get_method() == "GET" and request.data is None


def test_build_request_still_enforces_the_allow_list() -> None:
    with pytest.raises(RobloxApiError):
        _build_request("POST", "https://auth.roblox.com/v2/logout", {}, POST_BODY)


# ---- client assertion + failure diagnostics ---------------------------------------------

from unittest import mock  # noqa: E402

from altdock.auth.roblox_api import (  # noqa: E402
    AUTH_TICKET_URL,
    CLIENT_ASSERTION_URL,
    describe_failure,
)
from altdock.auth.roblox_api import default_post as real_default_post  # noqa: E402


class FakeNetwork:
    """Stands in for the HTTP layer: records (method, url, headers, body) and plays responses."""

    def __init__(self, *responses: FetchResult) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str, dict[str, str], bytes | None]] = []

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None = None
    ) -> FetchResult:
        self.calls.append((method, url, dict(headers), body))
        return self.responses.pop(0)


def post_with(net: FakeNetwork, headers: Mapping[str, str] | None = None) -> FetchResult:
    sent = headers or {"Cookie": ".ROBLOSECURITY=C", "x-csrf-token": "tok"}
    with mock.patch("altdock.auth.roblox_api._request", net):
        return real_default_post(AUTH_TICKET_URL, sent)


def test_the_ticket_request_carries_a_fresh_client_assertion() -> None:
    net = FakeNetwork(
        FetchResult(200, b'{"clientAssertion": "abc", "n": 1}'), FetchResult(200, b"")
    )
    post_with(net)
    (get_method, get_url, get_headers, _), (post_method, post_url, post_headers, body) = net.calls
    assert (get_method, get_url) == ("GET", CLIENT_ASSERTION_URL)
    assert "x-csrf-token" not in get_headers  # the GET doesn't need (or send) the CSRF token
    assert (post_method, post_url) == ("POST", AUTH_TICKET_URL)
    assert post_headers["x-csrf-token"] == "tok"  # the POST keeps it
    assert json.loads(body or b"") == {"clientAssertion": "abc", "n": 1}


def test_without_a_client_assertion_endpoint_the_classic_empty_body_is_used() -> None:
    net = FakeNetwork(FetchResult(404, b""), FetchResult(404, b""), FetchResult(200, b""))
    post_with(net)
    assert [c[1] for c in net.calls[:2]] == [CLIENT_ASSERTION_URL, CLIENT_ASSERTION_URL.rstrip("/")]
    assert net.calls[2][0] == "POST" and net.calls[2][3] == b"{}"


def test_an_error_fetching_the_assertion_is_returned_without_posting() -> None:
    net = FakeNetwork(FetchResult(401, b""))
    result = post_with(net)
    assert result.status == 401 and [c[0] for c in net.calls] == ["GET"]


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]", b'"text"', b"x" * 20000])
def test_an_unusable_client_assertion_is_an_error(body: bytes) -> None:
    with pytest.raises(RobloxApiError):
        post_with(FakeNetwork(FetchResult(200, body)))


def test_a_cookie_rotated_while_fetching_the_assertion_is_not_lost() -> None:
    net = FakeNetwork(
        FetchResult(200, b"{}", (".ROBLOSECURITY=FROM_GET; Path=/",)),
        FetchResult(200, b"", (".ROBLOSECURITY=FROM_POST; Path=/",)),
    )
    result = post_with(net)
    assert result.set_cookies == (
        ".ROBLOSECURITY=FROM_GET; Path=/",
        ".ROBLOSECURITY=FROM_POST; Path=/",
    )


def test_other_urls_never_trigger_an_assertion_fetch() -> None:
    net = FakeNetwork(FetchResult(200, b""))
    with mock.patch("altdock.auth.roblox_api._request", net):
        real_default_post("https://auth.roblox.com/v1/something-else", {"Cookie": "a=b"})
    assert [c[0] for c in net.calls] == ["POST"] and net.calls[0][3] == b"{}"


def test_the_assertion_endpoint_is_get_only() -> None:
    _check_url(CLIENT_ASSERTION_URL, "GET")
    with pytest.raises(RobloxApiError):
        _check_url(CLIENT_ASSERTION_URL, "POST")


def test_describe_failure_reports_roblox_own_message_and_challenge_info() -> None:
    body = json.dumps({"errors": [{"code": 0, "message": "Challenge is required"}]}).encode()
    result = FetchResult(403, body, (), (("rblx-challenge-type", "captcha"), ("retry-after", "30")))
    assert describe_failure(result) == (
        "HTTP 403 (Challenge is required; challenge: captcha; retry after 30s)"
    )


def test_describe_failure_with_no_body_is_just_the_status() -> None:
    assert describe_failure(FetchResult(500, b"")) == "HTTP 500"


@pytest.mark.parametrize("body", [b"garbage", b"[]", b'{"errors": []}', b'{"errors": [5]}'])
def test_describe_failure_shows_the_start_of_an_unexplained_body(body: bytes) -> None:
    text = describe_failure(FetchResult(500, body))
    assert text.startswith("HTTP 500 (body starts: ")


def test_describe_failure_notes_whether_a_client_assertion_was_sent() -> None:
    result = FetchResult(403, b"", (), (("x-altdock-assertion", "used"),))
    assert describe_failure(result) == "HTTP 403 (client assertion: used)"


def test_describe_failure_cleans_and_limits_what_roblox_says() -> None:
    nasty = {"errors": [{"message": "bad\x00\x1b[31m" + "y" * 500 + "\n"}]}
    text = describe_failure(FetchResult(403, json.dumps(nasty).encode()))
    assert "\x00" not in text and "\x1b" not in text and "\n" not in text and len(text) < 160


def test_describe_failure_redacts_credentials_that_roblox_echoes() -> None:
    echoed = {"errors": [{"message": "bad cookie=_|WARNING:-DO-NOT-SHARE-THIS.--FAKEFAKE"}]}
    assert "FAKEFAKE" not in describe_failure(FetchResult(403, json.dumps(echoed).encode()))


# ---- public avatar pictures ------------------------------------------------------------
PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"


def _avatar_world(state: str = "Completed", image: bytes = PNG, image_url: str | None = None):  # type: ignore[no-untyped-def]
    url = image_url or "https://tr.rbxcdn.com/abc/150/150/AvatarHeadshot/Png"
    asked: list[str] = []

    def get(target: str) -> roblox_api.FetchResult:
        asked.append(target)
        if "thumbnails.roblox.com" in target:
            body = json.dumps({"data": [{"state": state, "imageUrl": url}]}).encode()
            return roblox_api.FetchResult(200, body)
        return roblox_api.FetchResult(200, image)

    return get, asked


def test_an_avatar_is_looked_up_by_number_only_and_returned_as_png() -> None:
    get, asked = _avatar_world()
    assert roblox_api.fetch_avatar_png(123, get=get) == PNG
    assert asked[0].startswith(
        "https://thumbnails.roblox.com/v1/users/avatar-headshot?userIds=123&"
    )
    for bad in (0, -1, True, "12", 2**60):
        with pytest.raises(ValidationError):
            roblox_api.avatar_lookup_url(bad)  # type: ignore[arg-type]


def test_avatar_requests_are_limited_to_roblox_thumbnail_hosts() -> None:
    for url in (
        "http://thumbnails.roblox.com/v1/users/avatar-headshot",
        "https://thumbnails.roblox.com/v1/users/other",
        "https://evil.example/x.png",
        "https://tr.rbxcdn.com.evil.example/x.png",
        "https://rbxcdn.com/x.png",
        "https://user:pw@tr.rbxcdn.com/x.png",
        "https://tr.rbxcdn.com:8443/x.png",
    ):
        with pytest.raises(RobloxApiError):
            roblox_api._check_avatar_url(url)
    roblox_api._check_avatar_url("https://t5.rbxcdn.com/abc/150/150/AvatarHeadshot/Png")
    # the cookie-carrying guard is untouched: avatar hosts are not on its allow-list
    with pytest.raises(RobloxApiError):
        roblox_api.default_fetch("https://thumbnails.roblox.com/v1/users/avatar-headshot", {})


def test_a_pending_blocked_oversized_or_non_png_avatar_is_simply_none() -> None:
    assert roblox_api.fetch_avatar_png(5, get=_avatar_world(state="Pending")[0]) is None
    assert roblox_api.fetch_avatar_png(5, get=_avatar_world(state="Blocked")[0]) is None
    assert roblox_api.fetch_avatar_png(5, get=_avatar_world(image=b"<html>")[0]) is None
    big = PNG + b"x" * roblox_api.MAX_AVATAR_BYTES
    assert roblox_api.fetch_avatar_png(5, get=_avatar_world(image=big)[0]) is None
    off_host = _avatar_world(image_url="https://evil.example/a.png")[0]

    def guarded(target: str) -> roblox_api.FetchResult:
        roblox_api._check_avatar_url(target)
        return off_host(target)

    assert roblox_api.fetch_avatar_png(5, get=guarded) is None
