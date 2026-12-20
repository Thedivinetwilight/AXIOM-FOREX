"""Small, strict validation helpers for guarded LIVE execution inputs."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

_CURRENCY = re.compile(r"^[A-Za-z]{3}$")
_PAIR_SEPARATORS = ("/", "-", "_", ".")


@dataclass(frozen=True)
class ValidationResult:
    """Validation output that never treats a missing value as a default."""

    valid: bool
    errors: tuple[str, ...] = ()

    @classmethod
    def ok(cls) -> "ValidationResult":
        return cls(True, ())

    @classmethod
    def fail(cls, *errors: str) -> "ValidationResult":
        return cls(False, tuple(str(error) for error in errors if str(error)))

    @property
    def is_valid(self) -> bool:
        """Compatibility-free spelling for call sites that need a predicate."""

        return self.valid

    @property
    def reason(self) -> str:
        return "; ".join(self.errors) if self.errors else "ok"


def parse_decimal(value: Any, name: str) -> tuple[Decimal | None, str | None]:
    """Parse one finite decimal without rounding or exception-driven fallback."""

    if value is None:
        return None, f"missing_{name}"
    if isinstance(value, bool):
        return None, f"invalid_{name}_bool"
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            return None, f"non_finite_{name}"
        result = Decimal(str(value))
    elif isinstance(value, str):
        try:
            result = Decimal(value.strip())
        except (InvalidOperation, ValueError):
            return None, f"invalid_{name}"
    else:
        return None, f"invalid_{name}_type"
    if not result.is_finite():
        return None, f"non_finite_{name}"
    return result, None


def as_utc(value: Any, name: str) -> tuple[datetime | None, str | None]:
    """Return a timezone-aware UTC instant, or a stable validation reason."""

    if not isinstance(value, datetime):
        return None, f"invalid_{name}_type"
    if value.tzinfo is None or value.utcoffset() is None:
        return None, f"naive_{name}"
    try:
        return value.astimezone(timezone.utc), None
    except (OverflowError, ValueError):
        return None, f"invalid_{name}"


def validate_currency_code(value: Any, name: str) -> tuple[str | None, str | None]:
    if not isinstance(value, str):
        return None, f"invalid_{name}_type"
    code = value.strip().upper()
    if not _CURRENCY.fullmatch(code):
        return None, f"invalid_{name}"
    return code, None


def canonical_pair(value: Any) -> tuple[str | None, str | None]:
    """Canonicalize an explicit base/quote pair without guessing a split."""

    if not isinstance(value, str):
        return None, "invalid_pair_type"
    text = value.strip().upper()
    parts: list[str] | None = None
    for separator in _PAIR_SEPARATORS:
        if separator in text:
            candidate = text.split(separator)
            if len(candidate) == 2:
                parts = candidate
                break
            return None, "invalid_pair_separator"
    if parts is None:
        return None, "ambiguous_pair"
    base, base_error = validate_currency_code(parts[0], "base_currency")
    quote, quote_error = validate_currency_code(parts[1], "quote_currency")
    if base_error or quote_error or base is None or quote is None:
        return None, base_error or quote_error or "invalid_pair"
    if base == quote:
        return None, "identical_currencies"
    return f"{base}/{quote}", None


def instrument_identity(
    pair: Any,
    *,
    instrument_type: Any = "FX",
    instrument_id: Any = "",
) -> tuple[str | None, str | None]:
    """Return the exact identity used by an instrument, without inferring a pair.

    FX retains the existing canonical-pair contract.  A CFD is different: its
    identity is the exact broker symbol, and ``pair`` may be empty because there
    are no FX currency legs.  Callers must explicitly declare ``CFD``; a symbol
    such as ``XAUUSD`` is never enough to infer that classification.
    """

    kind = str(instrument_type).strip().upper() if instrument_type is not None else ""
    if kind == "CFD":
        if not isinstance(instrument_id, str):
            return None, "invalid_cfd_instrument_id"
        exact = instrument_id.strip()
        if not exact or exact != instrument_id or any(ord(char) < 32 for char in exact):
            return None, "invalid_cfd_instrument_id"
        if pair not in (None, "") and str(pair) != exact:
            return None, "cfd_pair_mismatch"
        return exact, None
    if kind != "FX":
        return None, "unsupported_instrument_type"
    canonical, error = canonical_pair(pair)
    if error or canonical is None:
        return None, error or "invalid_pair"
    if instrument_id not in (None, ""):
        # ``instrument_id`` is the exact identity for a CFD.  Accepting it on
        # an FX declaration could disguise a CFD as a currency pair.
        return None, "fx_instrument_id_not_allowed"
    return canonical, None


def decimal_places(value: Decimal) -> int:
    normalized = Decimal(value).normalize()
    exponent = normalized.as_tuple().exponent
    return max(0, -exponent) if isinstance(exponent, int) else 0


def is_multiple_of_step(value: Decimal, step: Decimal) -> bool:
    value = Decimal(value)
    step = Decimal(step)
    if not value.is_finite() or not step.is_finite() or step <= 0:
        return False
    quotient = value / step
    return quotient.is_finite() and quotient == quotient.to_integral_value()


__all__ = [
    "ValidationResult",
    "as_utc",
    "canonical_pair",
    "decimal_places",
    "is_multiple_of_step",
    "instrument_identity",
    "parse_decimal",
    "validate_currency_code",
]
