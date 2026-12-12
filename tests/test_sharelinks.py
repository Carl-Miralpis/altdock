import json

import pytest

from altdock.auth.roblox_api import SHARE_LINK_URL, FetchResult, RobloxApiError, _check_url
from altdock.auth.sharelinks import resolve_share_link
from altdock.errors import InvalidSessionError, ValidationError
from altdock.security.secret import Secret
from altdock.servers import PrivateServer, ShareLink
from altdock.services import resolve_private_server

CODE = "5706bd423bc9fd4db1be47001c603e57"
INVITE = {
    "privateServerInviteData": {"status": "Valid", "placeId": 1234, "linkCode": "abcdef0123456789"}
}


def ok(payload: object = INVITE, cookies: tuple[str, ...] = ()) -> FetchResult:
    return FetchResult(200, json.dumps(payload).encode(), cookies, ())


class Recorder:
    def __init__(self, *results: FetchResult) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, dict[str, str], bytes]] = []

    def __call__(self, url: str, headers: dict[str, str], body: bytes) -> FetchResult:
        self.calls.append((url, dict(headers), body))
        return self.results.pop(0)


def test_a_share_link_resolves_to_a_place_and_a_private_server_code() -> None:
    post = Recorder(ok())
    resolved = resolve_share_link(Secret("COOKIE"), CODE, post=post)
    assert (resolved.place_id, resolved.link_code, resolved.rotated) == (
        1234,
        "abcdef0123456789",
        False,
    )
    url, headers, body = post.calls[0]
    assert url == SHARE_LINK_URL and json.loads(body) == {"linkId": CODE, "linkType": "Server"}
    assert (
        headers["Cookie"] == ".ROBLOSECURITY=COOKIE"
        and headers["Content-Type"] == "application/json"
    )
    assert headers["Origin"] == "https://www.roblox.com"


def test_the_csrf_handshake_is_followed_once() -> None:
    post = Recorder(FetchResult(403, b"", (), (("x-csrf-token", "TOKEN123"),)), ok())
    assert resolve_share_link(Secret("C"), CODE, post=post).place_id == 1234
    assert "x-csrf-token" not in post.calls[0][1] and post.calls[1][1]["x-csrf-token"] == "TOKEN123"
    with pytest.raises(RobloxApiError, match="CSRF"):
        resolve_share_link(Secret("C"), CODE, post=Recorder(FetchResult(403, b"", (), ())))
    with pytest.raises(RobloxApiError, match="refused"):  # a second 403 is not retried forever
        resolve_share_link(
            Secret("C"),
            CODE,
            post=Recorder(
                FetchResult(403, b"", (), (("x-csrf-token", "T"),)), FetchResult(403, b"", (), ())
            ),
        )


def test_a_rotated_cookie_is_reported() -> None:
    post = Recorder(ok(cookies=(".ROBLOSECURITY=NEWVALUE; path=/; secure",)))
    resolved = resolve_share_link(Secret("OLD"), CODE, post=post)
    assert resolved.rotated and resolved.cookie.reveal() == "NEWVALUE"


@pytest.mark.parametrize(
    ("result", "error", "message"),
    [
        (FetchResult(401, b"", (), ()), InvalidSessionError, "expired or logged out"),
        (
            FetchResult(400, b'{"errors":[{"message":"Invalid link"}]}', (), ()),
            RobloxApiError,
            "refused.*Invalid link",
        ),
        (FetchResult(200, b"not json", (), ()), RobloxApiError, "unreadable"),
        (ok({"other": 1}), RobloxApiError, "not an invite to a private server"),
        (
            ok(
                {
                    "privateServerInviteData": {
                        "status": "Expired",
                        "placeId": 1,
                        "linkCode": "abcdef0123456789",
                    }
                }
            ),
            RobloxApiError,
            "reports this private server link as expired",
        ),
        (
            ok({"privateServerInviteData": {"status": "Valid", "linkCode": "abcdef0123456789"}}),
            RobloxApiError,
            "which place",
        ),
        (
            ok(
                {
                    "privateServerInviteData": {
                        "status": "Valid",
                        "placeId": "x",
                        "linkCode": "abcdef0123456789",
                    }
                }
            ),
            RobloxApiError,
            "which place",
        ),
        (
            ok(
                {
                    "privateServerInviteData": {
                        "status": "Valid",
                        "placeId": 5,
                        "linkCode": "bad code!",
                    }
                }
            ),
            RobloxApiError,
            "usable private server code",
        ),
        (FetchResult(200, b" " * 70000, (), ()), RobloxApiError, "unexpectedly large"),
    ],
)
def test_bad_responses_give_clear_errors(
    result: FetchResult, error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=message):
        resolve_share_link(Secret("C"), CODE, post=Recorder(result))


def test_an_alternative_code_field_is_accepted_and_a_bad_share_code_never_reaches_the_network() -> (
    None
):
    invite = {
        "privateServerInviteData": {
            "status": "valid",
            "placeId": 9,
            "inviteCode": "abcdef0123456789",
        }
    }
    assert (
        resolve_share_link(Secret("C"), CODE, post=Recorder(ok(invite))).link_code
        == "abcdef0123456789"
    )
    post = Recorder()
    with pytest.raises(ValidationError):
        resolve_share_link(Secret("C"), "no good!", post=post)
    assert post.calls == []


def test_only_the_one_resolve_endpoint_was_added_to_the_allow_list() -> None:
    _check_url(SHARE_LINK_URL, "POST")  # allowed
    for method, url in (
        ("GET", SHARE_LINK_URL),
        ("POST", "https://apis.roblox.com/sharelinks/v1/resolve-link?x=1"),
        ("POST", "https://apis.roblox.com/sharelinks/v1/other"),
        ("POST", "https://apis.roblox.com/v1/logout"),
        ("POST", "http://apis.roblox.com/sharelinks/v1/resolve-link"),
        ("POST", "https://evil.example/sharelinks/v1/resolve-link"),
    ):
        with pytest.raises(RobloxApiError, match="Blocked"):
            _check_url(url, method)


class FakeAccounts:
    def __init__(self, cookie: Secret | None) -> None:
        self.cookie, self.saved = cookie, []

    def get(self, account_id: int) -> object:
        return type("A", (), {"username": "Alt_One"})()

    def get_cookie(self, account_id: int) -> Secret | None:
        return self.cookie

    def set_cookie(self, account_id: int, value: str) -> None:
        self.saved.append(value)


def test_resolving_with_an_account_saves_a_rotated_cookie_and_passes_plain_codes_through() -> None:
    accounts = FakeAccounts(Secret("OLD"))
    post = Recorder(ok(cookies=(".ROBLOSECURITY=NEW; path=/",)))
    found = resolve_private_server(accounts, 1, ShareLink(CODE), post_json=post)  # type: ignore[arg-type]
    assert found == PrivateServer("abcdef0123456789", 1234) and accounts.saved == ["NEW"]
    plain = PrivateServer("0123456789abcdef", 5)
    assert (
        resolve_private_server(accounts, 1, plain) is plain
    )  # nothing to resolve: no request at all
    with pytest.raises(ValidationError, match="no stored session"):
        resolve_private_server(FakeAccounts(None), 1, ShareLink(CODE), post_json=Recorder())  # type: ignore[arg-type]
