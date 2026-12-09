"""Safe structured audit helpers for local LIVE workstation events.

The browser and durable audit record receive only bounded, JSON-safe evidence.
Credential-like keys, account identifiers, local paths, URLs, and arbitrary
objects are removed or normalized before they can leave a safety boundary.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Mapping, Protocol, runtime_checkable
from uuid import NAMESPACE_URL, uuid5

_SECRET_KEY_PARTS = (
    "token", "secret", "password", "credential", "private_key", "api_key",
    "access_key", "vault",
)
_ACCOUNT_KEY_PARTS = ("account_login", "login", "account_number", "account_id")
_PATH_KEY_PARTS = ("path", "directory", "folder", "filename")
_URL = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_WINDOWS_PATH = re.compile(r"(?i)(?:[a-z]:[\\/]|\\\\)[^\s]*")
_POSIX_PATH = re.compile(r"(?<![A-Za-z0-9_.-])/(?:[^\s]*)")
_LONG_ACCOUNT_NUMBER = re.compile(r"\b\d{5,}\b")


def _safe_string(value: str, key: str | None) -> str:
    if _URL.match(value):
        return "[URL_REDACTED]"
    if key is not None and any(part in key.lower() for part in _PATH_KEY_PARTS):
        return "<local-path>" if value else ""
    text = _WINDOWS_PATH.sub("<local-path>", value)
    text = _POSIX_PATH.sub("<local-path>", text)
    if key is not None and any(part in key.lower() for part in _ACCOUNT_KEY_PARTS):
        digits = "".join(character for character in value if character.isdigit())
        return "••••" + digits[-4:] if digits else "<redacted-account>"
    return _LONG_ACCOUNT_NUMBER.sub("[account]", text)


def sanitize_audit_value(value: Any, key: str | None = None, depth: int = 0) -> Any:
    """Return one bounded safe representation; never invoke arbitrary methods."""

    normalized_key = str(key or "")
    lowered = normalized_key.lower()
    if key is not None and any(part in lowered for part in _SECRET_KEY_PARTS):
        return "[REDACTED]"
    if depth > 8:
        return "[DEPTH_LIMIT]"
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _safe_string(value, key)
    if isinstance(value, int):
        if key is not None and any(part in lowered for part in _ACCOUNT_KEY_PARTS):
            return _safe_string(str(value), key)
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else "[NON_FINITE]"
    if isinstance(value, Decimal):
        return str(value) if value.is_finite() else "[NON_FINITE]"
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {
            str(child_key): sanitize_audit_value(child_value, str(child_key), depth + 1)
            for child_key, child_value in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [sanitize_audit_value(item, None, depth + 1) for item in value]
    return f"[{type(value).__name__}]"


def make_decision_id(*parts: Any) -> str:
    payload = "|".join(str(part) for part in parts)
    return uuid5(NAMESPACE_URL, "axiom-live-workstation|" + payload).hex


@runtime_checkable
class AuditLog(Protocol):
    def record(self, event: Mapping[str, Any]) -> dict[str, Any]: ...


@dataclass
class InMemoryAuditLog:
    events: list[dict[str, Any]] = field(default_factory=list)

    def record(self, event: Mapping[str, Any]) -> dict[str, Any]:
        sanitized = sanitize_audit_value(dict(event))
        if not isinstance(sanitized, dict):
            raise TypeError("audit_event_must_be_mapping")
        self.events.append(sanitized)
        return sanitized

    def clear(self) -> None:
        self.events.clear()

    def last(self) -> dict[str, Any] | None:
        return self.events[-1] if self.events else None

    def find(self, **attributes: Any) -> list[dict[str, Any]]:
        return [
            event for event in self.events
            if all(event.get(key) == value for key, value in attributes.items())
        ]


__all__ = ["AuditLog", "InMemoryAuditLog", "make_decision_id", "sanitize_audit_value"]
