"""Small explicit-path repository for guarded LIVE execution.

The repository stores safe audit events, write-ahead LIVE order records, and
opaque authority snapshots. It never implements a local fill engine or edits
legacy user data. Opening an older database is additive-only through
:mod:`axiom_forex.database.schema`.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterable, Iterator, Mapping

from ..live.audit import sanitize_audit_value

from .schema import SCHEMA_VERSION, apply_schema, schema_version


def _json(payload: Any) -> str:
    return json.dumps(sanitize_audit_value(payload), sort_keys=True, default=str)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def redact_local_path(value: str) -> str:
    text = str(value or "").strip()
    return text if text in {"", ":memory:"} else "<local-database-file>"


class ForexRepository:
    """A thread-confined SQLite repository with explicit atomic transactions."""

    def __init__(self, database_path: str) -> None:
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("explicit_database_path_required")
        self.database_path = database_path
        self.connection = sqlite3.connect(database_path, timeout=30.0, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA busy_timeout = 30000")
        self._transaction_depth = 0
        apply_schema(self.connection)

    def close(self) -> None:
        self.connection.close()

    @property
    def in_transaction(self) -> bool:
        return self._transaction_depth > 0

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Serialize writes without sharing a partially written order record."""

        if self._transaction_depth:
            yield self.connection
            return
        self.connection.execute("BEGIN IMMEDIATE")
        self._transaction_depth = 1
        try:
            yield self.connection
        except BaseException:
            self.connection.rollback()
            raise
        else:
            self.connection.commit()
        finally:
            self._transaction_depth = 0

    @property
    def schema_version(self) -> int:
        return schema_version(self.connection)

    def health(self) -> dict[str, Any]:
        counts = {
            table: int(self.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in ("audit_events", "live_orders", "snapshots")
        }
        return {
            "database_path": redact_local_path(self.database_path),
            "schema_version": self.schema_version,
            "expected_schema_version": SCHEMA_VERSION,
            "counts": counts,
        }

    # -- safe audit -----------------------------------------------------

    def record_audit(self, event: Mapping[str, Any]) -> None:
        payload = dict(event) if isinstance(event, Mapping) else {"event_type": "UNKNOWN"}
        with self.transaction():
            self.connection.execute(
                "INSERT INTO audit_events(event_type, payload, recorded_at) VALUES (?, ?, ?)",
                (str(payload.get("event_type", "UNKNOWN")), _json(payload), _now()),
            )

    def recent_audit(self, limit: int = 50) -> list[dict[str, Any]]:
        bounded = max(1, min(int(limit), 1000))
        rows = self.connection.execute(
            "SELECT payload FROM audit_events ORDER BY id DESC LIMIT ?", (bounded,)
        ).fetchall()
        return [json.loads(row[0]) for row in reversed(rows)]

    # -- write-ahead LIVE orders ---------------------------------------

    def save_orders(self, records: Iterable[Mapping[str, Any]]) -> None:
        """Persist a LIVE broker request before and after broker readback."""

        with self.transaction():
            for record in records:
                if not isinstance(record, Mapping):
                    raise ValueError("live_order_record_invalid")
                stored = dict(record)
                request_id = str(stored.get("request_id") or "")
                if not request_id:
                    raise ValueError("live_order_request_id_missing")
                self.connection.execute(
                    """
                    INSERT INTO live_orders(request_id, state, payload, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(request_id) DO UPDATE SET
                        state = excluded.state,
                        payload = excluded.payload,
                        updated_at = excluded.updated_at
                    """,
                    (
                        request_id,
                        str(stored.get("state") or ""),
                        _json(stored),
                        str(stored.get("updated_at") or _now()),
                    ),
                )

    def list_orders(self) -> list[dict[str, Any]]:
        rows = self.connection.execute("SELECT payload FROM live_orders ORDER BY updated_at, request_id").fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            try:
                payload = json.loads(row[0])
            except (TypeError, ValueError):
                continue
            if isinstance(payload, dict):
                result.append(payload)
        return result

    def get_order(self, request_id: str) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT payload FROM live_orders WHERE request_id = ?", (str(request_id),)).fetchone()
        if row is None:
            return None
        try:
            payload = json.loads(row[0])
        except (TypeError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    def unresolved_order_ids(self, *, final_states: Iterable[str]) -> list[str]:
        states = tuple(str(state).upper() for state in final_states)
        if not states:
            rows = self.connection.execute("SELECT request_id FROM live_orders ORDER BY request_id").fetchall()
        else:
            placeholders = ", ".join("?" for _ in states)
            rows = self.connection.execute(
                f"SELECT request_id FROM live_orders WHERE UPPER(state) NOT IN ({placeholders}) ORDER BY request_id",
                states,
            ).fetchall()
        return [str(row[0]) for row in rows]

    # -- durable authority boundaries ----------------------------------

    def save_snapshot(self, snapshot_id: str, kind: str, payload: Mapping[str, Any]) -> None:
        stored = dict(payload) if isinstance(payload, Mapping) else {}
        recorded_at = _now()
        stored.setdefault("snapshot_id", str(snapshot_id))
        stored.setdefault("kind", str(kind))
        stored.setdefault("recorded_at", recorded_at)
        with self.transaction():
            self.connection.execute(
                """
                INSERT INTO snapshots(snapshot_id, kind, payload, recorded_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(snapshot_id) DO UPDATE SET
                    kind = excluded.kind,
                    payload = excluded.payload,
                    recorded_at = excluded.recorded_at
                """,
                (str(snapshot_id), str(kind), _json(stored), recorded_at),
            )

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT payload FROM snapshots WHERE snapshot_id = ?", (str(snapshot_id),)).fetchone()
        if row is None:
            return None
        try:
            payload = json.loads(row[0])
        except (TypeError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    def list_snapshots(self, *, kind: str | None = None) -> list[dict[str, Any]]:
        rows = self.connection.execute("SELECT payload FROM snapshots ORDER BY recorded_at, snapshot_id").fetchall()
        records: list[dict[str, Any]] = []
        for row in rows:
            try:
                payload = json.loads(row[0])
            except (TypeError, ValueError):
                continue
            if isinstance(payload, dict) and (kind is None or str(payload.get("kind")) == str(kind)):
                records.append(payload)
        return records


__all__ = ["ForexRepository", "redact_local_path"]
