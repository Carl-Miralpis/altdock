"""Persistence for accounts. Cookies and passwords only ever touch the DB sealed."""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, datetime

from altdock.errors import (
    AccountNotFoundError,
    DuplicateAccountError,
    GroupNotFoundError,
    ValidationError,
)
from altdock.models import Account
from altdock.security.secret import Secret
from altdock.security.vault import Vault

# Roblox usernames: 3-20 characters, letters, digits and underscores.
_USERNAME = re.compile(r"^[A-Za-z0-9_]{3,20}$")
_COLUMNS = (
    "id, username, display_name, roblox_user_id, group_id, notes, "
    "cookie_enc IS NOT NULL AS has_cookie, password_enc IS NOT NULL AS has_password, "
    "created_at, updated_at"
)


class _Unset:
    """Sentinel type: distinguishes 'leave unchanged' from an explicit ``None``."""

    def __repr__(self) -> str:
        return "UNSET"


UNSET = _Unset()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _to_account(row: sqlite3.Row) -> Account:
    return Account(
        id=row["id"],
        username=row["username"],
        display_name=row["display_name"],
        roblox_user_id=row["roblox_user_id"],
        group_id=row["group_id"],
        notes=row["notes"],
        has_cookie=bool(row["has_cookie"]),
        has_password=bool(row["has_password"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _clean_secret(value: str | None, label: str) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        raise ValidationError(f"{label} cannot be empty.")
    return value


class AccountRepository:
    def __init__(self, conn: sqlite3.Connection, vault: Vault) -> None:
        self._conn = conn
        self._vault = vault

    # -- create / read ---------------------------------------------------

    def add(
        self,
        username: str,
        *,
        cookie: str | None = None,
        password: str | None = None,
        display_name: str | None = None,
        roblox_user_id: int | None = None,
        group_id: int | None = None,
        notes: str = "",
    ) -> Account:
        username = username.strip()
        if not _USERNAME.match(username):
            raise ValidationError(
                "Username must be 3-20 characters: letters, digits and underscores only."
            )
        cookie = _clean_secret(cookie, "Cookie")
        password = _clean_secret(password, "Password")
        self._require_group(group_id)

        now = _now()
        try:
            with self._conn:
                cur = self._conn.execute(
                    "INSERT INTO accounts (username, display_name, roblox_user_id, group_id, "
                    "notes, cookie_enc, password_enc, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        username,
                        display_name,
                        roblox_user_id,
                        group_id,
                        notes,
                        self._vault.seal(cookie) if cookie else None,
                        self._vault.seal(password) if password else None,
                        now,
                        now,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise DuplicateAccountError(f"Account {username!r} already exists.") from exc
        return self.get(int(cur.lastrowid or 0))

    def get(self, account_id: int) -> Account:
        row = self._conn.execute(
            f"SELECT {_COLUMNS} FROM accounts WHERE id = ?",  # noqa: S608 - constant columns
            (account_id,),
        ).fetchone()
        if row is None:
            raise AccountNotFoundError(f"No account with id {account_id}.")
        return _to_account(row)

    def find_by_username(self, username: str) -> Account | None:
        row = self._conn.execute(
            f"SELECT {_COLUMNS} FROM accounts WHERE username = ?",  # noqa: S608
            (username,),
        ).fetchone()
        return None if row is None else _to_account(row)

    def find_by_roblox_user_id(self, roblox_user_id: int) -> Account | None:
        row = self._conn.execute(
            f"SELECT {_COLUMNS} FROM accounts WHERE roblox_user_id = ?",  # noqa: S608
            (roblox_user_id,),
        ).fetchone()
        return None if row is None else _to_account(row)

    def list_all(self, *, group_id: int | None = None) -> list[Account]:
        if group_id is None:
            rows = self._conn.execute(
                f"SELECT {_COLUMNS} FROM accounts ORDER BY username COLLATE NOCASE"  # noqa: S608
            ).fetchall()
        else:
            rows = self._conn.execute(
                f"SELECT {_COLUMNS} FROM accounts WHERE group_id = ? "  # noqa: S608
                "ORDER BY username COLLATE NOCASE",
                (group_id,),
            ).fetchall()
        return [_to_account(r) for r in rows]

    # -- update / delete -------------------------------------------------

    def update(
        self,
        account_id: int,
        *,
        display_name: str | None | _Unset = UNSET,
        roblox_user_id: int | None | _Unset = UNSET,
        group_id: int | None | _Unset = UNSET,
        notes: str | _Unset = UNSET,
    ) -> Account:
        current = self.get(account_id)
        new_display = current.display_name if isinstance(display_name, _Unset) else display_name
        new_user_id = (
            current.roblox_user_id if isinstance(roblox_user_id, _Unset) else roblox_user_id
        )
        new_group = current.group_id if isinstance(group_id, _Unset) else group_id
        new_notes = current.notes if isinstance(notes, _Unset) else notes
        self._require_group(new_group)
        with self._conn:
            self._conn.execute(
                "UPDATE accounts SET display_name = ?, roblox_user_id = ?, group_id = ?, "
                "notes = ?, updated_at = ? WHERE id = ?",
                (new_display, new_user_id, new_group, new_notes, _now(), account_id),
            )
        return self.get(account_id)

    def delete(self, account_id: int) -> None:
        with self._conn:
            cur = self._conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        if cur.rowcount == 0:
            raise AccountNotFoundError(f"No account with id {account_id}.")

    # -- secrets ---------------------------------------------------------

    def set_cookie(self, account_id: int, cookie: str) -> None:
        cleaned = _clean_secret(cookie, "Cookie")
        assert cleaned is not None  # noqa: S101 - _clean_secret only returns None for None
        self._store_secret(account_id, "cookie_enc", self._vault.seal(cleaned))

    def set_password(self, account_id: int, password: str) -> None:
        cleaned = _clean_secret(password, "Password")
        assert cleaned is not None  # noqa: S101
        self._store_secret(account_id, "password_enc", self._vault.seal(cleaned))

    def clear_cookie(self, account_id: int) -> None:
        self._store_secret(account_id, "cookie_enc", None)

    def clear_password(self, account_id: int) -> None:
        self._store_secret(account_id, "password_enc", None)

    def get_cookie(self, account_id: int) -> Secret | None:
        blob = self._fetch_blob(account_id, "cookie_enc")
        return None if blob is None else self._vault.open(blob)

    def get_password(self, account_id: int) -> Secret | None:
        blob = self._fetch_blob(account_id, "password_enc")
        return None if blob is None else self._vault.open(blob)

    # -- internals -------------------------------------------------------

    def _require_group(self, group_id: int | None) -> None:
        if group_id is None:
            return
        row = self._conn.execute("SELECT 1 FROM groups WHERE id = ?", (group_id,)).fetchone()
        if row is None:
            raise GroupNotFoundError(f"No group with id {group_id}.")

    # Column names below come from a fixed internal allow-list, never from user input.
    _SECRET_COLUMNS = frozenset({"cookie_enc", "password_enc"})

    def _store_secret(self, account_id: int, column: str, blob: bytes | None) -> None:
        if column not in self._SECRET_COLUMNS:
            raise ValueError(f"Unknown secret column {column!r}")
        self.get(account_id)  # raises AccountNotFoundError
        with self._conn:
            self._conn.execute(
                f"UPDATE accounts SET {column} = ?, updated_at = ? WHERE id = ?",  # noqa: S608
                (blob, _now(), account_id),
            )

    def _fetch_blob(self, account_id: int, column: str) -> bytes | None:
        if column not in self._SECRET_COLUMNS:
            raise ValueError(f"Unknown secret column {column!r}")
        row = self._conn.execute(
            f"SELECT {column} FROM accounts WHERE id = ?",  # noqa: S608
            (account_id,),
        ).fetchone()
        if row is None:
            raise AccountNotFoundError(f"No account with id {account_id}.")
        value = row[0]
        return None if value is None else bytes(value)
