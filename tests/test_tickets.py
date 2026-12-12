from collections.abc import Mapping

import pytest

from altdock.auth.roblox_api import AUTH_TICKET_URL, FetchResult
from altdock.auth.tickets import request_auth_ticket
from altdock.errors import InvalidSessionError, RobloxApiError
from altdock.security.secret import Secret


class FakePost:
    """Plays back scripted responses and records every request."""

    def __init__(self, *responses: FetchResult) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: Mapping[str, str]) -> FetchResult:
        self.calls.append((url, dict(headers)))
        return self.responses[min(len(self.calls) - 1, len(self.responses) - 1)]


CSRF_403 = FetchResult(403, b"", (), (("x-csrf-token", "csrfTOKEN123"),))
TICKET_200 = FetchResult(200, b"", (), (("rbx-authentication-ticket", "TICKET_abc-123"),))


def test_csrf_handshake_then_ticket() -> None:
    post = FakePost(CSRF_403, TICKET_200)
    result = request_auth_ticket(Secret("COOKIE"), post=post)
    assert result.ticket.reveal() == "TICKET_abc-123"
    assert not result.rotated and result.cookie.reveal() == "COOKIE"
    assert len(post.calls) == 2
    assert "x-csrf-token" not in post.calls[0][1]
    assert post.calls[1][1]["x-csrf-token"] == "csrfTOKEN123"


def test_only_the_ticket_endpoint_is_ever_called() -> None:
    post = FakePost(CSRF_403, TICKET_200)
    request_auth_ticket(Secret("COOKIE"), post=post)
    assert {url for url, _ in post.calls} == {AUTH_TICKET_URL}
    assert not any("logout" in url for url, _ in post.calls)


def test_request_headers_include_cookie_and_roblox_origin() -> None:
    post = FakePost(TICKET_200)
    request_auth_ticket(Secret("COOKIE"), post=post)
    headers = post.calls[0][1]
    assert headers["Cookie"] == ".ROBLOSECURITY=COOKIE"
    assert headers["Referer"] == "https://www.roblox.com/"
    assert headers["Origin"] == "https://www.roblox.com"


def test_ticket_on_first_response_needs_no_second_call() -> None:
    post = FakePost(TICKET_200)
    assert request_auth_ticket(Secret("c"), post=post).ticket.reveal() == "TICKET_abc-123"
    assert len(post.calls) == 1


def test_rotated_cookie_is_returned() -> None:
    rotated = FetchResult(
        200, b"", (".ROBLOSECURITY=NEWCOOKIE; Path=/",), (("rbx-authentication-ticket", "T1"),)
    )
    result = request_auth_ticket(Secret("OLD"), post=FakePost(rotated))
    assert result.rotated and result.cookie.reveal() == "NEWCOOKIE"
    assert "NEWCOOKIE" not in repr(result) and "T1" not in repr(result)


def test_invalid_session_on_401() -> None:
    with pytest.raises(InvalidSessionError):
        request_auth_ticket(Secret("c"), post=FakePost(FetchResult(401, b"")))


def test_missing_ticket_header_is_an_error() -> None:
    with pytest.raises(RobloxApiError, match="did not return a launch ticket"):
        request_auth_ticket(Secret("c"), post=FakePost(FetchResult(200, b"")))


def test_403_without_a_csrf_token_is_an_error() -> None:
    with pytest.raises(RobloxApiError, match="CSRF"):
        request_auth_ticket(Secret("c"), post=FakePost(FetchResult(403, b"")))


def test_csrf_tokens_with_base64_punctuation_are_accepted() -> None:
    odd = FetchResult(403, b"", (), (("x-csrf-token", "ab+cd/ef=="),))
    result = request_auth_ticket(Secret("c"), post=FakePost(odd, TICKET_200))
    assert result.ticket.reveal() == "TICKET_abc-123"


def test_malformed_csrf_token_is_rejected() -> None:
    bad = FetchResult(403, b"", (), (("x-csrf-token", "bad token\r\nX: 1"),))
    with pytest.raises(RobloxApiError, match="CSRF"):
        request_auth_ticket(Secret("c"), post=FakePost(bad))


def test_second_403_does_not_loop_forever() -> None:
    post = FakePost(CSRF_403, CSRF_403)
    with pytest.raises(RobloxApiError, match="HTTP 403"):
        request_auth_ticket(Secret("c"), post=post)
    assert len(post.calls) == 2


@pytest.mark.parametrize("status", [400, 429, 500])
def test_other_statuses_are_errors_without_secrets(status: int) -> None:
    with pytest.raises(RobloxApiError) as info:
        request_auth_ticket(Secret("SECRETCOOKIE"), post=FakePost(FetchResult(status, b"")))
    assert "SECRETCOOKIE" not in str(info.value)


def test_failures_include_roblox_own_explanation() -> None:
    import json

    body = json.dumps({"errors": [{"code": 0, "message": "Challenge is required"}]}).encode()
    no_token = FetchResult(403, body, (), (("rblx-challenge-type", "captcha"),))
    with pytest.raises(
        RobloxApiError, match=r"CSRF.*HTTP 403 \(Challenge is required; challenge: captcha"
    ):
        request_auth_ticket(Secret("c"), post=FakePost(no_token))
    refused = FetchResult(400, body)
    with pytest.raises(RobloxApiError, match=r"HTTP 400 \(Challenge is required\)"):
        request_auth_ticket(Secret("c"), post=FakePost(CSRF_403, refused))
