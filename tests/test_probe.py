import json
from collections.abc import Mapping

from altdock.auth.probe import probe_ticket
from altdock.auth.roblox_api import FetchResult
from altdock.security.secret import Secret

COOKIE = "SECRETCOOKIEVALUE"
ASSERTION = json.dumps({"clientAssertion": "ASSERTIONSECRETVALUE", "ttl": 30}).encode()


def run(get: FetchResult, *posts: FetchResult) -> tuple[list[str], Secret | None]:
    lines: list[str] = []
    queue = list(posts)

    def request(method: str, url: str, headers: dict[str, str]) -> FetchResult:
        return get

    def post(url: str, headers: Mapping[str, str]) -> FetchResult:
        return queue.pop(0)

    rotated = probe_ticket(Secret(COOKIE), lines.append, request=request, post=post)
    return lines, rotated


def no_secrets(lines: list[str]) -> None:
    text = "\n".join(lines)
    for secret in (COOKIE, "ASSERTIONSECRETVALUE", "TICKETSECRET", "tok+en/abc="):
        assert secret not in text


def test_a_working_flow_is_reported_without_printing_any_secret() -> None:
    lines, rotated = run(
        FetchResult(200, ASSERTION, (), (("content-type", "application/json"),)),
        FetchResult(
            403, b"", (), (("x-csrf-token", "tok+en/abc="), ("x-altdock-assertion", "used"))
        ),
        FetchResult(200, b"", (), (("rbx-authentication-ticket", "TICKETSECRET"),)),
    )
    text = "\n".join(lines)
    assert "clientAssertion: str(20)" in text and "ttl: int" in text  # shape only
    assert "client assertion sent: used" in text
    assert "non-alphanumeric characters: ['+', '/', '=']" in text and "length 11" in text
    assert "rbx-authentication-ticket: present (length 12)" in text
    assert lines[-1] == "RESULT: the flow works." and rotated is None
    no_secrets(lines)


def test_a_missing_csrf_token_is_called_out() -> None:
    lines, _ = run(FetchResult(404, b""), FetchResult(403, b"", (), (("server", "edge"),)))
    text = "\n".join(lines)
    assert "x-csrf-token: ABSENT" in text and "server: edge" in text
    assert lines[-1].startswith("RESULT: Roblox did not hand out a CSRF token")


def test_roblox_error_messages_and_odd_bodies_are_shown_safely() -> None:
    errors = json.dumps({"errors": [{"code": 0, "message": "Challenge is required"}]}).encode()
    lines, _ = run(FetchResult(403, b"<html>blocked</html>"), FetchResult(403, errors))
    text = "\n".join(lines)
    assert "not JSON, 20 bytes, starts: '<html>blocked</html>'" in text
    assert "JSON errors: HTTP 403 (Challenge is required)" in text


def test_a_ticket_without_csrf_is_recognised() -> None:
    lines, _ = run(
        FetchResult(200, ASSERTION),
        FetchResult(200, b"", (), (("rbx-authentication-ticket", "TICKETSECRET"),)),
    )
    assert any("ticket was issued without needing a CSRF token" in line for line in lines)
    no_secrets(lines)


def test_a_refused_final_request_is_reported() -> None:
    lines, _ = run(
        FetchResult(200, ASSERTION),
        FetchResult(403, b"", (), (("x-csrf-token", "tok+en/abc="),)),
        FetchResult(403, b""),
    )
    assert "rbx-authentication-ticket: ABSENT" in "\n".join(lines)
    assert lines[-1] == "RESULT: Roblox refused the final request."


def test_a_rotated_cookie_is_returned_so_it_can_be_stored() -> None:
    lines, rotated = run(
        FetchResult(200, ASSERTION, (".ROBLOSECURITY=BRANDNEW; Path=/",)),
        FetchResult(403, b""),
    )
    assert rotated is not None and rotated.reveal() == "BRANDNEW"
    assert "BRANDNEW" not in "\n".join(lines)
