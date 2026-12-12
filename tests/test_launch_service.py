from collections.abc import Mapping

import pytest

from altdock.auth.roblox_api import FetchResult
from altdock.errors import InvalidSessionError, ValidationError
from altdock.security.secret import Secret
from altdock.services import launch_account
from altdock.storage.accounts import AccountRepository

TICKET = FetchResult(200, b"", (), (("rbx-authentication-ticket", "TICKET_1"),))


class FakeLauncher:
    def __init__(self) -> None:
        self.opened: list[str] = []

    def launch(self, uri: Secret) -> None:
        self.opened.append(uri.reveal())


def post_ok(_url: str, _headers: Mapping[str, str]) -> FetchResult:
    return TICKET


def test_launch_builds_a_uri_and_hands_it_to_the_launcher(accounts: AccountRepository) -> None:
    acc = accounts.add("Alt_One", cookie="COOKIE")
    launcher = FakeLauncher()
    outcome = launch_account(accounts, acc.id, 777, post=post_ok, launcher=launcher)
    assert outcome.started and outcome.place_id == 777
    assert len(launcher.opened) == 1
    assert "gameinfo:TICKET_1" in launcher.opened[0] and launcher.opened[0].endswith(
        "placeId%3D777"
    )


def test_ticket_only_does_not_start_roblox(accounts: AccountRepository) -> None:
    acc = accounts.add("Alt_One", cookie="COOKIE")
    launcher = FakeLauncher()
    outcome = launch_account(accounts, acc.id, 1, post=post_ok, launcher=launcher, ticket_only=True)
    assert not outcome.started and launcher.opened == []


def test_a_rotated_cookie_is_stored(accounts: AccountRepository) -> None:
    acc = accounts.add("Alt_One", cookie="OLD")

    def post(_u: str, _h: Mapping[str, str]) -> FetchResult:
        return FetchResult(
            200, b"", (".ROBLOSECURITY=NEW; Path=/",), (("rbx-authentication-ticket", "T"),)
        )

    outcome = launch_account(accounts, acc.id, 1, post=post, launcher=FakeLauncher())
    assert outcome.session_refreshed
    stored = accounts.get_cookie(acc.id)
    assert stored is not None and stored.reveal() == "NEW"


def test_account_without_a_session_cannot_launch(accounts: AccountRepository) -> None:
    acc = accounts.add("Alt_One")
    with pytest.raises(ValidationError, match="no stored session"):
        launch_account(accounts, acc.id, 1, post=post_ok, launcher=FakeLauncher())


def test_expired_session_propagates_and_nothing_launches(accounts: AccountRepository) -> None:
    acc = accounts.add("Alt_One", cookie="COOKIE")
    launcher = FakeLauncher()
    with pytest.raises(InvalidSessionError):
        launch_account(
            accounts, acc.id, 1, post=lambda *_: FetchResult(401, b""), launcher=launcher
        )
    assert launcher.opened == []
