from altdock.auth.capture import CapturedLogin
from altdock.auth.roblox_api import RobloxUser
from altdock.security.secret import Secret
from altdock.services import save_login
from altdock.storage.accounts import AccountRepository


def login(
    cookie: str, user_id: int = 7, name: str = "Alt_One", display: str = "One"
) -> CapturedLogin:
    return CapturedLogin(cookie=Secret(cookie), user=RobloxUser(user_id, name, display))


def test_new_login_creates_an_account(accounts: AccountRepository) -> None:
    account, created = save_login(accounts, login("c1"))
    assert created
    assert (account.username, account.roblox_user_id, account.display_name) == ("Alt_One", 7, "One")
    cookie = accounts.get_cookie(account.id)
    assert cookie is not None and cookie.reveal() == "c1"


def test_relogin_updates_the_cookie_instead_of_duplicating(accounts: AccountRepository) -> None:
    first, _ = save_login(accounts, login("c1"))
    second, created = save_login(accounts, login("c2", display="Renamed Display"))
    assert not created
    assert second.id == first.id
    assert len(accounts.list_all()) == 1
    cookie = accounts.get_cookie(first.id)
    assert cookie is not None and cookie.reveal() == "c2"
    assert second.display_name == "Renamed Display"


def test_a_renamed_roblox_account_is_matched_by_user_id(accounts: AccountRepository) -> None:
    first, _ = save_login(accounts, login("c1", user_id=7, name="Old_Name"))
    second, created = save_login(accounts, login("c2", user_id=7, name="New_Name"))
    assert not created and second.id == first.id
    assert len(accounts.list_all()) == 1


def test_existing_account_without_user_id_is_matched_by_username(
    accounts: AccountRepository,
) -> None:
    manual = accounts.add("Alt_One")
    account, created = save_login(accounts, login("c1"))
    assert not created and account.id == manual.id
    assert account.roblox_user_id == 7
