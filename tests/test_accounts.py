from pathlib import Path

import pytest

from altdock.errors import (
    AccountNotFoundError,
    DuplicateAccountError,
    GroupNotFoundError,
    ValidationError,
)
from altdock.security.vault import Vault
from altdock.storage.accounts import AccountRepository
from altdock.storage.db import connect
from altdock.storage.groups import GroupRepository
from tests.conftest import FAKE_COOKIE


def test_add_and_get(accounts: AccountRepository) -> None:
    acc = accounts.add("Alt_One", cookie=FAKE_COOKIE, password="pw123", notes="main alt")
    assert acc.username == "Alt_One"
    assert acc.has_cookie and acc.has_password
    assert accounts.get(acc.id) == acc


def test_account_model_never_contains_secrets(accounts: AccountRepository) -> None:
    acc = accounts.add("Alt_One", cookie=FAKE_COOKIE, password="pw123")
    assert FAKE_COOKIE not in repr(acc)
    assert "pw123" not in repr(acc)


def test_secrets_round_trip_as_secret_objects(accounts: AccountRepository) -> None:
    acc = accounts.add("Alt_One", cookie=FAKE_COOKIE, password="pw123")
    cookie = accounts.get_cookie(acc.id)
    assert cookie is not None and cookie.reveal() == FAKE_COOKIE
    assert "FAKEFAKE" not in repr(cookie)
    password = accounts.get_password(acc.id)
    assert password is not None and password.reveal() == "pw123"


def test_account_without_secrets(accounts: AccountRepository) -> None:
    acc = accounts.add("NoSecrets")
    assert not acc.has_cookie and not acc.has_password
    assert accounts.get_cookie(acc.id) is None
    assert accounts.get_password(acc.id) is None


def test_set_and_clear_secrets(accounts: AccountRepository) -> None:
    acc = accounts.add("Alt_One")
    accounts.set_cookie(acc.id, FAKE_COOKIE)
    assert accounts.get(acc.id).has_cookie
    accounts.clear_cookie(acc.id)
    assert not accounts.get(acc.id).has_cookie
    accounts.set_password(acc.id, "pw")
    assert accounts.get(acc.id).has_password
    accounts.clear_password(acc.id)
    assert accounts.get_password(acc.id) is None


def test_usernames_are_unique_case_insensitively(accounts: AccountRepository) -> None:
    accounts.add("Alt_One")
    with pytest.raises(DuplicateAccountError):
        accounts.add("alt_one")


@pytest.mark.parametrize("bad", ["ab", "x" * 21, "has space", "dash-ed", "émoji", ""])
def test_invalid_usernames_are_rejected(accounts: AccountRepository, bad: str) -> None:
    with pytest.raises(ValidationError):
        accounts.add(bad)


def test_blank_secrets_are_rejected(accounts: AccountRepository) -> None:
    with pytest.raises(ValidationError):
        accounts.add("Alt_One", cookie="   ")
    acc = accounts.add("Alt_Two")
    with pytest.raises(ValidationError):
        accounts.set_password(acc.id, "")


def test_list_all_and_filter_by_group(accounts: AccountRepository, groups: GroupRepository) -> None:
    farm = groups.add("Farm")
    accounts.add("zeta_acc", group_id=farm.id)
    accounts.add("Alpha_acc")
    assert [a.username for a in accounts.list_all()] == ["Alpha_acc", "zeta_acc"]
    assert [a.username for a in accounts.list_all(group_id=farm.id)] == ["zeta_acc"]


def test_add_with_unknown_group_fails(accounts: AccountRepository) -> None:
    with pytest.raises(GroupNotFoundError):
        accounts.add("Alt_One", group_id=999)


def test_update_changes_only_given_fields(
    accounts: AccountRepository, groups: GroupRepository
) -> None:
    farm = groups.add("Farm")
    acc = accounts.add("Alt_One", display_name="One", notes="keep me", group_id=farm.id)
    updated = accounts.update(acc.id, notes="changed")
    assert updated.notes == "changed"
    assert updated.display_name == "One"
    assert updated.group_id == farm.id


def test_update_can_clear_fields_with_none(
    accounts: AccountRepository, groups: GroupRepository
) -> None:
    farm = groups.add("Farm")
    acc = accounts.add("Alt_One", display_name="One", group_id=farm.id)
    updated = accounts.update(acc.id, display_name=None, group_id=None)
    assert updated.display_name is None and updated.group_id is None


def test_deleting_a_group_keeps_its_accounts(
    accounts: AccountRepository, groups: GroupRepository
) -> None:
    farm = groups.add("Farm")
    acc = accounts.add("Alt_One", group_id=farm.id)
    groups.delete(farm.id)
    assert accounts.get(acc.id).group_id is None


def test_delete_account(accounts: AccountRepository) -> None:
    acc = accounts.add("Alt_One")
    accounts.delete(acc.id)
    with pytest.raises(AccountNotFoundError):
        accounts.get(acc.id)
    with pytest.raises(AccountNotFoundError):
        accounts.delete(acc.id)


def test_missing_account_errors(accounts: AccountRepository) -> None:
    for call in (
        lambda: accounts.get(42),
        lambda: accounts.update(42, notes="x"),
        lambda: accounts.set_cookie(42, "c"),
        lambda: accounts.get_cookie(42),
        lambda: accounts.get_password(42),
    ):
        with pytest.raises(AccountNotFoundError):
            call()


def test_secrets_are_never_written_to_disk_in_plaintext(tmp_path: Path, vault: Vault) -> None:
    path = tmp_path / "altdock.db"
    conn = connect(path)
    repo = AccountRepository(conn, vault)
    repo.add("Alt_One", cookie=FAKE_COOKIE, password="super-secret-password-42")
    conn.commit()
    conn.close()

    raw = b"".join(p.read_bytes() for p in tmp_path.iterdir() if p.name.startswith("altdock.db"))
    assert b"FAKEFAKEFAKE123456" not in raw
    assert b"DO-NOT-SHARE-THIS" not in raw
    assert b"super-secret-password-42" not in raw
