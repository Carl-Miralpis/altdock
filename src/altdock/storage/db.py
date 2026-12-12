"""SQLite connection handling and schema migrations."""

from __future__ import annotations

import sqlite3
from pathlib import Path

# Append-only list. Index i holds the script that upgrades schema version i to i + 1.
MIGRATIONS: list[str] = [
    """
    CREATE TABLE groups (
        id        INTEGER PRIMARY KEY,
        name      TEXT NOT NULL COLLATE NOCASE UNIQUE,
        color     TEXT,
        position  INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE accounts (
        id              INTEGER PRIMARY KEY,
        username        TEXT NOT NULL COLLATE NOCASE UNIQUE,
        display_name    TEXT,
        roblox_user_id  INTEGER,
        group_id        INTEGER REFERENCES groups(id) ON DELETE SET NULL,
        notes           TEXT NOT NULL DEFAULT '',
        cookie_enc      BLOB,
        password_enc    BLOB,
        created_at      TEXT NOT NULL,
        updated_at      TEXT NOT NULL
    );

    CREATE INDEX idx_accounts_group ON accounts(group_id);
    """,
    """
    CREATE TABLE settings (
        key    TEXT PRIMARY KEY,
        value  TEXT NOT NULL
    );
    """,
]


def connect(path: str | Path = ":memory:") -> sqlite3.Connection:
    """Open (and migrate) the database at ``path``."""
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    migrate(conn)
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0])


def migrate(conn: sqlite3.Connection) -> None:
    """Apply any pending migrations, each one atomically."""
    current = schema_version(conn)
    for target, script in enumerate(MIGRATIONS[current:], start=current + 1):
        try:
            conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {target};\nCOMMIT;")
        except sqlite3.Error:
            conn.rollback()
            raise
