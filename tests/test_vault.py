import pytest

from altdock.errors import VaultError
from altdock.security.vault import Vault
from tests.conftest import FAKE_COOKIE, FakeProtector


def test_seal_open_round_trip(vault: Vault) -> None:
    assert vault.open(vault.seal(FAKE_COOKIE)).reveal() == FAKE_COOKIE


def test_blob_does_not_contain_plaintext(vault: Vault) -> None:
    blob = vault.seal(FAKE_COOKIE)
    assert b"FAKEFAKEFAKE123456" not in blob
    assert blob.startswith(b"AD1:")


def test_unicode_round_trip(vault: Vault) -> None:
    assert vault.open(vault.seal("pässwörd-🔒")).reveal() == "pässwörd-🔒"


def test_empty_secret_is_rejected(vault: Vault) -> None:
    with pytest.raises(VaultError):
        vault.seal("")


def test_unknown_format_is_rejected(vault: Vault) -> None:
    with pytest.raises(VaultError, match="Unrecognised"):
        vault.open(b"not-a-vault-blob")


def test_wrong_entropy_cannot_open() -> None:
    blob = Vault(FakeProtector(), entropy=b"one").seal("secret")
    with pytest.raises(VaultError, match="Could not decrypt"):
        Vault(FakeProtector(), entropy=b"two").open(blob)


def test_corrupted_blob_is_rejected(vault: Vault) -> None:
    blob = vault.seal("secret")
    with pytest.raises(VaultError):
        vault.open(blob[:4] + b"garbage")
