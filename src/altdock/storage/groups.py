"""Persistence for account groups."""

from __future__ import annotations

import sqlite3

from altdock.errors import DuplicateGroupError, GroupNotFoundError, ValidationError
from altdock.models import Group

_MAX_NAME = 40


def _clean_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise ValidationError("Group name cannot be empty.")
    if len(name) > _MAX_NAME:
        raise ValidationError(f"Group name must be at most {_MAX_NAME} characters.")
    return name


def _to_group(row: sqlite3.Row) -> Group:
    return Group(id=row["id"], name=row["name"], color=row["color"], position=row["position"])


class GroupRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def add(self, name: str, *, color: str | None = None) -> Group:
        name = _clean_name(name)
        try:
            with self._conn:
                position = self._conn.execute(
                    "SELECT COALESCE(MAX(position), -1) + 1 FROM groups"
                ).fetchone()[0]
                cur = self._conn.execute(
                    "INSERT INTO groups (name, color, position) VALUES (?, ?, ?)",
                    (name, color, position),
                )
        except sqlite3.IntegrityError as exc:
            raise DuplicateGroupError(f"A group named {name!r} already exists.") from exc
        return self.get(int(cur.lastrowid or 0))

    def get(self, group_id: int) -> Group:
        row = self._conn.execute(
            "SELECT id, name, color, position FROM groups WHERE id = ?", (group_id,)
        ).fetchone()
        if row is None:
            raise GroupNotFoundError(f"No group with id {group_id}.")
        return _to_group(row)

    def list_all(self) -> list[Group]:
        rows = self._conn.execute(
            "SELECT id, name, color, position FROM groups ORDER BY position, id"
        ).fetchall()
        return [_to_group(r) for r in rows]

    def rename(self, group_id: int, name: str) -> Group:
        name = _clean_name(name)
        self.get(group_id)
        try:
            with self._conn:
                self._conn.execute("UPDATE groups SET name = ? WHERE id = ?", (name, group_id))
        except sqlite3.IntegrityError as exc:
            raise DuplicateGroupError(f"A group named {name!r} already exists.") from exc
        return self.get(group_id)

    def delete(self, group_id: int) -> None:
        """Delete a group. Its accounts are kept and become ungrouped."""
        with self._conn:
            cur = self._conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))
        if cur.rowcount == 0:
            raise GroupNotFoundError(f"No group with id {group_id}.")
