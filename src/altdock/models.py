"""Plain data objects. Secrets are deliberately NOT part of these models."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Group:
    id: int
    name: str
    color: str | None
    position: int


@dataclass(frozen=True, slots=True)
class Account:
    """An account's public data. Cookie and password stay in the vault."""

    id: int
    username: str
    display_name: str | None
    roblox_user_id: int | None
    group_id: int | None
    notes: str
    has_cookie: bool
    has_password: bool
    created_at: str
    updated_at: str
