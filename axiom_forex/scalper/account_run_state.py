"""Account-isolated AX-SCALPER run-state paths after an explicit MT5 switch.

The pre-existing run-state file belongs to one terminal identity.  An explicit
configured-account switch must never let a later account interpret that file as
its own recovery state.  This module deliberately does not move, rewrite, or
delete a legacy file: a small durable marker keeps the legacy path reserved for
the account that was connected when the guarded switch was requested, while
other accounts receive deterministic, opaque sibling paths.

It is intentionally narrow and compatible with the current v2 autonomous-run
schema.  If an existing state cannot be proved stopped, empty, and internally
consistent, switching is refused before any MT5 login.  Unknown journal sidecars
are also refusals; this version has no safe way to adopt them.
"""
from __future__ import annotations

from hashlib import sha256
import json
from os import fsync
from pathlib import Path
from typing import Any, Mapping

from .live_autonomous import RUN_STATE_SCHEMA, STOPPED, _fsync_directory


_SCOPE_SCHEMA = "axiom-account-run-scope-v1"
_IDENTITY_FIELDS = ("server", "fingerprint")


class AccountRunStateError(RuntimeError):
    """A durable run-state path cannot be safely isolated by account."""


class AccountRunStates:
    """Select a durable autonomous-run state path for one verified account.

    The marker is created only by the guarded account-switch transaction during
    its pre-login autonomous-owner preflight. It contains only an opaque full
    SHA-256 key; neither a broker login nor server is persisted in the marker or
    a generated filename.
    """

    def __init__(self, legacy: str | Path) -> None:
        self.legacy = Path(legacy)
        self.marker = self.legacy.with_name(self.legacy.name + ".account-scoping")
        self.prefix = self.legacy.name + ".account-"

    @staticmethod
    def identity(status: Any) -> dict[str, str]:
        """Build a non-reversible state-path identity from a terminal readback."""

        try:
            connected = bool(getattr(status, "connected"))
            terminal_connected = bool(getattr(status, "terminal_connected"))
            login = int(getattr(status, "account_login"))
            server = str(getattr(status, "account_server") or "")
        except Exception as exc:
            raise AccountRunStateError("account_state_identity_unverified") from exc
        if (
            not connected
            or not terminal_connected
            or login <= 0
            or not server
            or server != server.strip()
        ):
            raise AccountRunStateError("account_state_identity_unverified")
        from ..brokers.mt5.identity import account_fingerprint

        fingerprint = account_fingerprint(login)
        if not fingerprint:
            raise AccountRunStateError("account_state_identity_unverified")
        # The terminal's server string is part of the exact account identity.
        # Keep it byte-for-byte in the opaque path key: a recased identifier must
        # receive a separate state path rather than inheriting another account's
        # durable recovery state.
        key = sha256((server + "\0" + str(login)).encode("utf-8")).hexdigest()
        return {"server": server, "fingerprint": fingerprint, "key": key}

    @staticmethod
    def _same_identity(declared: Mapping[str, Any], identity: Mapping[str, str]) -> bool:
        try:
            server = str(declared.get("server") or "")
            fingerprint = str(declared.get("fingerprint") or "").strip()
        except Exception:
            return False
        return bool(
            server
            and fingerprint
            and server == str(identity.get("server") or "")
            and fingerprint == str(identity.get("fingerprint") or "").strip()
        )

    @staticmethod
    def _ensure_regular(path: Path, *, reason: str) -> None:
        # ``Path.exists`` is false for a broken symlink, so test the link bit
        # independently before deciding a path is absent.
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise AccountRunStateError(reason)

    def _load_marker(self) -> dict[str, Any] | None:
        if not self.marker.exists() and not self.marker.is_symlink():
            return None
        self._ensure_regular(self.marker, reason="account_scope_marker_invalid")
        try:
            value = json.loads(self.marker.read_text(encoding="ascii"))
        except Exception as exc:
            raise AccountRunStateError("account_scope_marker_invalid") from exc
        if (
            not isinstance(value, dict)
            or value.get("schema") != _SCOPE_SCHEMA
            or not isinstance(value.get("legacy_key"), str)
            or len(value["legacy_key"]) != 64
            or any(character not in "0123456789abcdef" for character in value["legacy_key"])
        ):
            raise AccountRunStateError("account_scope_marker_invalid")
        return value

    def _state_paths(self) -> tuple[Path, ...]:
        paths = {self.legacy}
        # Generated sibling state files use only an opaque account digest.  A
        # journal can outlive a missing/corrupt state file, so include paths
        # inferred from both forms; otherwise a journal-only recovery record
        # could be silently abandoned.
        paths.update(self.legacy.parent.glob(self.prefix + "*.local.json"))
        suffix = ".mutations.sqlite3"
        paths.update(
            Path(str(journal)[: -len(suffix)])
            for journal in self.legacy.parent.glob(self.prefix + "*.local.json" + suffix)
        )
        return tuple(sorted(paths))

    @staticmethod
    def _journal_path(path: Path) -> Path:
        return path.with_name(path.name + ".mutations.sqlite3")

    def _load_state(self, path: Path) -> dict[str, Any] | None:
        self._ensure_regular(path, reason="account_run_state_invalid")
        journal = self._journal_path(path)
        # This schema has no mutation-journal implementation. Treating an
        # unknown sidecar as absent could abandon an unresolved broker mutation.
        if journal.exists() or journal.is_symlink():
            raise AccountRunStateError("account_run_state_journal_present")
        if not path.exists():
            return None

        def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate_json_key")
                result[key] = value
            return result

        def reject_constant(value: str) -> None:
            raise ValueError("nonfinite_json_constant:" + value)

        try:
            value = json.loads(
                path.read_text(encoding="utf-8"),
                object_pairs_hook=unique_object,
                parse_constant=reject_constant,
            )
        except Exception as exc:
            raise AccountRunStateError("account_run_state_unreadable") from exc
        if not isinstance(value, dict):
            raise AccountRunStateError("account_run_state_unreadable")
        return value

    @staticmethod
    def _validate_stopped_state(state: Mapping[str, Any]) -> None:
        if (
            str(state.get("schema") or "") != RUN_STATE_SCHEMA
            or str(state.get("mode") or "") != "LIVE"
        ):
            raise AccountRunStateError("account_run_state_schema_unverified")
        identity = state.get("account_identity")
        if (
            not isinstance(identity, Mapping)
            or not all(str(identity.get(field) or "").strip() for field in _IDENTITY_FIELDS)
        ):
            raise AccountRunStateError("account_run_state_identity_unverified")
        book = state.get("position_book")
        if (
            not isinstance(book, Mapping)
            or str(book.get("schema") or "") != "axiom-scalper-position-book-v1"
        ):
            raise AccountRunStateError("account_run_state_unverified")
        list_fields = (
            "open_positions",
            "close_blockers",
            "pending_closes",
            "pending_protection_modifications",
        )
        if any(not isinstance(book.get(field), list) for field in list_fields):
            raise AccountRunStateError("account_run_state_unverified")
        if (
            not isinstance(state.get("open_positions"), list)
            or state.get("open_positions") != book.get("open_positions")
            or state.get("state") != STOPPED
            or state.get("pending_submission") is not None
            or any(book.get(field) for field in list_fields)
        ):
            raise AccountRunStateError("account_run_recovery_required")

    def assert_all_resolved(self) -> None:
        """Prove no legacy or already-scoped run can be abandoned by a switch."""

        for path in self._state_paths():
            state = self._load_state(path)
            if state is None:
                continue
            self._validate_stopped_state(state)

    def enable(self, identity: Mapping[str, str]) -> None:
        """Durably reserve the legacy path for ``identity`` without migration.

        Existing state must belong to that account and be fully resolved.  A
        pre-existing marker is accepted only after its own strict validation;
        this makes repeated guarded attempts idempotent without silently
        replacing the original legacy ownership.
        """

        key = str(identity.get("key") or "")
        if len(key) != 64 or any(character not in "0123456789abcdef" for character in key):
            raise AccountRunStateError("account_state_identity_unverified")
        self.assert_all_resolved()
        existing = self._load_marker()
        if existing is not None:
            return
        legacy = self._load_state(self.legacy)
        if legacy is not None:
            declared = legacy.get("account_identity")
            if not isinstance(declared, Mapping) or not self._same_identity(declared, identity):
                raise AccountRunStateError("legacy_account_not_selected")
        try:
            self.marker.parent.mkdir(parents=True, exist_ok=True)
            with self.marker.open("x", encoding="ascii") as handle:
                handle.write(json.dumps({"schema": _SCOPE_SCHEMA, "legacy_key": key}))
                handle.write("\n")
                handle.flush()
                fsync(handle.fileno())
            _fsync_directory(self.marker.parent)
        except FileExistsError:
            # A concurrent request may have won the create race. Validate rather
            # than assuming it is our marker. If a legacy snapshot exists, a
            # marker for some other account would make that snapshot ambiguous,
            # so refuse instead of accepting a cross-process race.
            concurrent = self._load_marker()
            legacy = self._load_state(self.legacy)
            if (
                concurrent is None
                or (
                    legacy is not None
                    and concurrent["legacy_key"] != key
                    and self._same_identity(
                        legacy.get("account_identity")
                        if isinstance(legacy.get("account_identity"), Mapping)
                        else {},
                        identity,
                    )
                )
            ):
                raise AccountRunStateError("account_scope_marker_race")
        except Exception as exc:
            raise AccountRunStateError("account_scope_marker_unavailable") from exc

    def path_for(self, identity: Mapping[str, str]) -> Path:
        """Return the compatible legacy or isolated path for ``identity``.

        This is read-only: it never creates a target account's state file.  An
        existing file is accepted only when its stored redacted identity matches
        the currently verified terminal identity.
        """

        marker = self._load_marker()
        if marker is None:
            return self.legacy
        key = str(identity.get("key") or "")
        if len(key) != 64 or any(character not in "0123456789abcdef" for character in key):
            raise AccountRunStateError("account_state_identity_unverified")
        if marker["legacy_key"] == key:
            path = self.legacy
        else:
            path = self.legacy.with_name(self.prefix + key + ".local.json")
        state = self._load_state(path)
        if state is not None:
            # Recheck durable recovery evidence at the bind point as well as the
            # switch preflight: another process must not be able to introduce a
            # pending run between those two checks and have it silently adopted.
            self._validate_stopped_state(state)
            declared = state.get("account_identity")
            if not isinstance(declared, Mapping) or not self._same_identity(declared, identity):
                raise AccountRunStateError("scoped_account_identity_mismatch")
        return path


__all__ = ["AccountRunStateError", "AccountRunStates"]
