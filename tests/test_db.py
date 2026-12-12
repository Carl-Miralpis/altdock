import sqlite3
from pathlib import Path

from altdock.storage.db import MIGRATIONS, connect, migrate, schema_version


def test_fresh_database_is_migrated(conn: sqlite3.Connection) -> None:
    assert schema_version(conn) == len(MIGRATIONS)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"groups", "accounts"} <= tables


def test_migrate_is_idempotent(conn: sqlite3.Connection) -> None:
    migrate(conn)
    migrate(conn)
    assert schema_version(conn) == len(MIGRATIONS)


def test_foreign_keys_are_enforced(conn: sqlite3.Connection) -> None:
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_file_database_persists(tmp_path: Path) -> None:
    path = tmp_path / "x.db"
    first = connect(path)
    first.execute("INSERT INTO groups (name, position) VALUES ('g', 0)")
    first.commit()
    first.close()
    second = connect(path)
    assert second.execute("SELECT COUNT(*) FROM groups").fetchone()[0] == 1
    second.close()
