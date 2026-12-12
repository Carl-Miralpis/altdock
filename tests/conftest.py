from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator

import pytest

from altdock.errors import ProtectionError
from altdock.security.vault import Vault
from altdock.storage.accounts import AccountRepository
from altdock.storage.db import connect
from altdock.storage.groups import GroupRepository

# `check.bat` runs just these (about 20 tests, ~2 seconds); `check-full.bat` runs everything.
SMOKE = {
    "test_secret_hides_value_everywhere",
    "test_seal_open_round_trip",
    "test_default_vault_round_trip",
    "test_secrets_are_never_written_to_disk_in_plaintext",
    "test_full_cookie_value_is_redacted",
    "test_only_reviewed_modules_import_network_libraries",
    "test_the_two_expected_endpoints_are_allowed",
    "test_csrf_handshake_then_ticket",
    "test_uri_layout",
    "test_owns_the_roblox_mutex_and_releases_it_on_the_same_thread",
    "test_two_accounts_get_their_own_clients",
    "test_a_client_that_exits_is_relaunched_after_a_backoff",
    "test_a_disconnected_client_is_closed_and_relaunched",
    "test_a_disconnect_that_should_not_be_answered_stops_the_client_instead_of_relaunching",
    "test_each_client_is_nudged_about_once_per_interval",
    "test_each_launch_claims_its_own_log_even_if_later_logs_already_exist",
    "test_space_is_a_scan_coded_tap",
    "test_tile_arranges_windows_in_account_order",
    "test_registered_hotkeys_trigger_their_action",
    "test_start_and_stop_a_run_closes_the_clients",
    "test_the_bootstrap_code_works_once_and_sets_a_strict_httponly_cookie",
    "test_a_second_ui_launch_brings_the_open_window_to_the_front",
    "test_after_an_idle_kick_the_client_rejoins_the_same_server",
    "test_a_private_server_is_used_for_every_launch",
    "test_an_alert_is_a_plain_message_that_cannot_ping_anyone",
    "test_the_webhook_is_stored_sealed_and_never_given_back",
    "test_enabling_disabling_and_spotting_a_stale_entry",
    "test_an_outage_does_not_use_up_restarts_and_clients_return_when_it_ends",
    "test_every_supported_key_is_sent_by_scan_code_and_released",
}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        if item.name.split("[")[0] in SMOKE:
            item.add_marker(pytest.mark.smoke)


FAKE_COOKIE = (
    "_|WARNING:-DO-NOT-SHARE-THIS.--Sharing-this-will-allow-someone-to-log-in-as-you-"
    "and-to-steal-your-ROBUX-and-items.|_FAKEFAKEFAKE123456"
)


class FakeProtector:
    """Cross-platform stand-in for DPAPI: reversible, entropy-checked, never plaintext."""

    def protect(self, data: bytes, *, entropy: bytes = b"") -> bytes:
        tag = hashlib.sha256(entropy).digest()[:8]
        return b"FAKE" + tag + bytes(b ^ 0x5A for b in data)

    def unprotect(self, blob: bytes, *, entropy: bytes = b"") -> bytes:
        if not blob.startswith(b"FAKE") or blob[4:12] != hashlib.sha256(entropy).digest()[:8]:
            raise ProtectionError("fake protector: bad blob or wrong entropy")
        return bytes(b ^ 0x5A for b in blob[12:])


@pytest.fixture
def vault() -> Vault:
    return Vault(FakeProtector())


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    connection = connect(":memory:")
    yield connection
    connection.close()


@pytest.fixture
def groups(conn: sqlite3.Connection) -> GroupRepository:
    return GroupRepository(conn)


@pytest.fixture
def accounts(conn: sqlite3.Connection, vault: Vault) -> AccountRepository:
    return AccountRepository(conn, vault)
