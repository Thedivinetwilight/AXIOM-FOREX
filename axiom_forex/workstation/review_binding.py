"""Non-secret account and broker facts used to reuse a guided review.

The guided form records this binding only after reading a fresh attach.  It is
not a credential and it never grants authorization, arming, or execution.  A
later launch must reproduce every field and the exact XAUUSD specification
version before the binding can be reused.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

from ..brokers.mt5.identity import account_fingerprint
from ..config.mt5 import MT5Settings


ACCOUNT_BINDING_FIELDS: frozenset[str] = frozenset(
    {
        "fingerprint",
        "server",
        "currency",
        "currency_digits",
        "leverage",
        "trade_mode",
        "trade_mode_name",
        "account_mode",
        "account_mode_confirmed",
        "margin_mode",
        "margin_mode_name",
        "fifo_close",
        "trade_allowed",
    }
)
_STRING_FIELDS = frozenset(
    {"fingerprint", "server", "currency", "trade_mode_name", "account_mode", "margin_mode_name"}
)
_INTEGER_FIELDS = frozenset({"leverage", "trade_mode", "margin_mode"})
_OPTIONAL_INTEGER_FIELDS = frozenset({"currency_digits"})
_BOOLEAN_FIELDS = frozenset({"account_mode_confirmed", "trade_allowed"})
_OPTIONAL_BOOLEAN_FIELDS = frozenset({"fifo_close"})
_REQUIRED_ACCOUNT_FIELDS = frozenset(
    {"login", "server", "currency", "leverage", "trade_mode", "margin_mode", "trade_allowed"}
)
_FINGERPRINT = re.compile(r"^[0-9a-f]{12}$")


def account_binding_from_status(status: Any) -> dict[str, Any]:
    """Read only the account facts that are safe to persist and compare.

    No balance, equity, margin, raw login, terminal path, or credential is
    included.  Missing values remain blank/None; they are never defaulted to a
    apparently valid account fact.
    """

    if status is None:
        return {}
    reported_account = set(getattr(status, "account_reported_fields", ()) or ())
    reported_terminal = set(getattr(status, "terminal_reported_fields", ()) or ())
    if reported_account and not _REQUIRED_ACCOUNT_FIELDS.issubset(reported_account):
        return {}
    if reported_terminal and "trade_allowed" not in reported_terminal:
        return {}
    try:
        login = int(getattr(status, "account_login", 0) or 0)
    except (TypeError, ValueError):
        login = 0
    result = {
        "fingerprint": account_fingerprint(login),
        "server": str(getattr(status, "account_server", "") or ""),
        "currency": str(getattr(status, "account_currency", "") or ""),
        "currency_digits": getattr(status, "currency_digits", None),
        "leverage": getattr(status, "leverage", None),
        "trade_mode": getattr(status, "trade_mode", None),
        "trade_mode_name": str(getattr(status, "trade_mode_name", "") or ""),
        "account_mode": str(getattr(status, "account_mode", "") or ""),
        "account_mode_confirmed": getattr(status, "account_mode_confirmed", None),
        "margin_mode": getattr(status, "margin_mode", None),
        "margin_mode_name": str(getattr(status, "margin_mode_name", "") or ""),
        "fifo_close": getattr(status, "fifo_close", None),
        "trade_allowed": getattr(status, "trade_allowed", None),
    }
    if reported_account:
        # These optional display facts may be unavailable on older MT5 builds.
        # Keep them explicitly unknown rather than turning absence into zero or
        # false.  Core identity/terms above are still mandatory.
        if "currency_digits" not in reported_account:
            result["currency_digits"] = None
        if "fifo_close" not in reported_account:
            result["fifo_close"] = None
    return result


def account_binding_from_document(value: Any) -> dict[str, Any]:
    """Validate the shape of a persisted binding without filling missing data."""

    if not isinstance(value, Mapping):
        raise ValueError("reviewed_account_must_be_an_object")
    unknown = set(value) - ACCOUNT_BINDING_FIELDS
    if unknown:
        raise ValueError("reviewed_account_unknown_field")
    result: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise ValueError("reviewed_account_field_name")
        if item is not None and not isinstance(item, (str, int, float, bool)):
            raise ValueError("reviewed_account_nested_value")
        result[key] = item
    return result


def account_binding_complete(value: Any) -> bool:
    """Whether all required, confirmed account facts are present and typed."""

    if not isinstance(value, Mapping) or set(value) != ACCOUNT_BINDING_FIELDS:
        return False
    for key in _STRING_FIELDS:
        item = value.get(key)
        if not isinstance(item, str) or not item.strip() or item != item.strip():
            return False
    fingerprint = value.get("fingerprint")
    if not isinstance(fingerprint, str) or not _FINGERPRINT.fullmatch(fingerprint):
        return False
    currency = value.get("currency")
    if not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha():
        return False
    for key in _INTEGER_FIELDS:
        item = value.get(key)
        if not isinstance(item, int) or isinstance(item, bool) or item < 0:
            return False
    for key in _OPTIONAL_INTEGER_FIELDS:
        item = value.get(key)
        if item is not None and (not isinstance(item, int) or isinstance(item, bool) or item < 0):
            return False
    if int(value.get("leverage", 0)) <= 0:
        return False
    for key in _BOOLEAN_FIELDS:
        if not isinstance(value.get(key), bool):
            return False
    for key in _OPTIONAL_BOOLEAN_FIELDS:
        item = value.get(key)
        if item is not None and not isinstance(item, bool):
            return False
    # An unconfirmed account mode is not a reusable reviewed fact.  The
    # demo-only execution gate also checks this fact independently before any
    # authorization, arming, or order route.
    return bool(value.get("account_mode_confirmed"))


def saved_review_state(settings: MT5Settings | None) -> str:
    """Return ``missing``, ``incomplete``, or ``ready`` for a saved profile."""

    if settings is None:
        return "missing"
    account = settings.reviewed_account
    spec = settings.reviewed_spec_version
    if not account and not spec:
        return "missing"
    if not isinstance(spec, str) or not spec.strip() or not account_binding_complete(account):
        return "incomplete"
    return "ready"


def saved_review(settings: MT5Settings | None) -> tuple[dict[str, Any], str] | None:
    """Return a complete saved binding, or ``None`` when review is required."""

    if saved_review_state(settings) != "ready" or settings is None:
        return None
    return dict(settings.reviewed_account), str(settings.reviewed_spec_version)


def review_binding_matches(
    settings: MT5Settings | None,
    fresh_account: Mapping[str, Any],
    fresh_spec_version: str,
) -> tuple[bool, str]:
    """Compare fresh read-only facts with the exact reviewed binding.

    The returned reason is stable and redacted: ``missing``, ``incomplete``,
    ``account_changed``, ``symbol_changed``, or ``matched``.
    """

    saved = saved_review(settings)
    if saved is None:
        return False, saved_review_state(settings)
    expected_account, expected_spec = saved
    try:
        actual_account = dict(fresh_account) if fresh_account else {}
    except (TypeError, ValueError):
        actual_account = {}
    if not actual_account or actual_account != expected_account:
        return False, "account_changed"
    if not fresh_spec_version or str(fresh_spec_version) != expected_spec:
        return False, "symbol_changed"
    return True, "matched"


__all__ = [
    "ACCOUNT_BINDING_FIELDS",
    "account_binding_complete",
    "account_binding_from_document",
    "account_binding_from_status",
    "review_binding_matches",
    "saved_review",
    "saved_review_state",
]
