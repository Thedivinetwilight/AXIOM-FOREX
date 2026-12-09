"""Additive local SQLite schema for LIVE audit, order recovery, and authority.

Older AXIOM databases can contain additional legacy tables. This module never
drops, renames, rewrites, or deletes those records: it adds only the tables the
LIVE workstation needs and preserves an old orders-table column for read/write
compatibility with existing local files.
"""

from __future__ import annotations

import sqlite3

SCHEMA_VERSION = 3

MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: (
        """
        CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            payload TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS snapshots (
            snapshot_id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        )
        """,
    ),
    # Version 2 belonged to an earlier product. It intentionally has no
    # destructive migration: opening an existing database preserves its data.
    2: (),
    3: (
        """
        CREATE TABLE IF NOT EXISTS live_orders (
            request_id TEXT PRIMARY KEY,
            state TEXT NOT NULL,
            payload TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS live_orders_updated_idx ON live_orders(updated_at, request_id)",
    ),
}


def schema_version(connection: sqlite3.Connection) -> int:
    connection.execute("CREATE TABLE IF NOT EXISTS schema_meta (version INTEGER NOT NULL)")
    row = connection.execute("SELECT version FROM schema_meta LIMIT 1").fetchone()
    return int(row[0]) if row else 0


def apply_schema(connection: sqlite3.Connection) -> int:
    """Apply non-destructive migrations atomically."""

    current = schema_version(connection)
    if current > SCHEMA_VERSION:
        raise ValueError("database_schema_newer_than_workstation")
    connection.execute("BEGIN IMMEDIATE")
    try:
        row = connection.execute("SELECT version FROM schema_meta LIMIT 1").fetchone()
        if row is None:
            connection.execute("INSERT INTO schema_meta(version) VALUES (0)")
            current = 0
        for version in sorted(MIGRATIONS):
            if version <= current:
                continue
            for statement in MIGRATIONS[version]:
                connection.execute(statement)
            connection.execute("UPDATE schema_meta SET version = ?", (version,))
            current = version
    except BaseException:
        connection.rollback()
        raise
    connection.commit()
    return current


__all__ = ["SCHEMA_VERSION", "apply_schema", "schema_version"]
