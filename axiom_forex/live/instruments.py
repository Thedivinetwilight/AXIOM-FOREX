"""Explicit FX or CFD instrument terms required by the guarded MT5 adapter.

A caller supplies a reviewed specification and the adapter cross-checks it
against the selected terminal's own ``symbol_info`` facts before a broker
request.  The MT5 starter may instead build a ``broker_reported`` snapshot from
read-only ``symbol_info``; only fields MT5 cannot reliably supply (pip size,
margin multiplier, correlation/calendar metadata) are explicitly unavailable.
FX retains canonical currency legs.  A CFD declares its exact broker symbol and
never infers an FX pair or substitutes an FX specification.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping

from .validation import (
    ValidationResult,
    canonical_pair,
    decimal_places,
    is_multiple_of_step,
    instrument_identity,
    parse_decimal,
    validate_currency_code,
)


_CFD_CALCULATION_LABELS = frozenset({"CFD", "CFD_INDEX", "CFD_LEVERAGE"})


class QuantityUnit(str, Enum):
    BASE_UNITS = "BASE_UNITS"
    LOTS = "LOTS"


class InstrumentStatus(str, Enum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"


def _enum_value(value: Any) -> str:
    return value.value if isinstance(value, Enum) else str(value)


@dataclass(frozen=True)
class CurrencyPairSpec:
    """Reviewed broker terms for one FX pair or exact CFD symbol.

    The fields intentionally remain explicit: no default contract size, tick
    grid, quantity unit, provider alias, or version can be invented at order
    time.
    """

    pair: str
    pip_size: Decimal | str | int | float | None
    price_tick_size: Decimal | str | int | float
    quote_precision: int
    contract_size: Decimal | str | int | float
    min_quantity: Decimal | str | int | float
    quantity_step: Decimal | str | int | float
    max_quantity: Decimal | str | int | float | None
    quantity_unit: QuantityUnit | str
    margin_multiplier: Decimal | str | int | float | None
    correlation_group: str
    trading_calendar_id: str
    trading_calendar_version: str
    status: InstrumentStatus | str
    spec_version: str
    source: str
    provider_aliases: Mapping[str, str] = field(default_factory=dict)
    #: True only for a specification built directly from read-only MT5
    #: symbol_info.  It permits explicitly unavailable pip/margin/calendar
    #: metadata; it never relaxes contract, volume, price, or pair checks.
    broker_reported: bool = False
    #: FX remains the default for existing catalog callers.  CFD is accepted
    #: only when the broker/operator explicitly supplies that classification.
    instrument_type: str = "FX"
    #: Exact broker identity for a non-FX instrument.  It is deliberately not
    #: derived by splitting a symbol such as XAUUSD into currency legs.
    instrument_id: str = ""
    calculation: str = ""
    sector: str = ""
    tick_size: Decimal | str | int | float | None = None
    tick_value: Decimal | str | int | float | None = None
    margin_currency: str | None = None
    profit_currency: str | None = None
    #: Additional explicitly reported CFD facts.  Values are review metadata,
    #: never a source from which missing contract terms are inferred.
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "provider_aliases", MappingProxyType(dict(self.provider_aliases)))
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))

    @property
    def is_cfd(self) -> bool:
        return str(self.instrument_type or "").strip().upper() == "CFD"

    @property
    def canonical_pair(self) -> str | None:
        if self.is_cfd:
            return None
        pair, _ = instrument_identity(
            self.pair,
            instrument_type=self.instrument_type,
            instrument_id=self.instrument_id,
        )
        return pair if str(self.instrument_type or "FX").strip().upper() == "FX" else None

    @property
    def instrument_key(self) -> str:
        """Stable identity for caches and exact order/spec comparisons."""

        if self.is_cfd:
            return self.instrument_id
        return self.canonical_pair or str(self.pair or "")

    @property
    def base_currency(self) -> str:
        if self.is_cfd:
            return ""
        pair = self.canonical_pair
        return pair.split("/")[0] if pair else ""

    @property
    def quote_currency(self) -> str:
        if self.is_cfd:
            return ""
        pair = self.canonical_pair
        return pair.split("/")[1] if pair else ""

    @property
    def quantity_unit_value(self) -> str:
        return _enum_value(self.quantity_unit)

    @property
    def status_value(self) -> str:
        return _enum_value(self.status)

    def _decimal(self, field_name: str) -> Decimal:
        value, error = parse_decimal(getattr(self, field_name), field_name)
        if error or value is None:
            raise ValueError(error or f"invalid_{field_name}")
        return value

    def pip_size_decimal(self) -> Decimal | None:
        value = self.pip_size
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        return self._decimal("pip_size")

    def price_tick_size_decimal(self) -> Decimal:
        return self._decimal("price_tick_size")

    def contract_size_decimal(self) -> Decimal:
        return self._decimal("contract_size")

    def min_quantity_decimal(self) -> Decimal:
        return self._decimal("min_quantity")

    def quantity_step_decimal(self) -> Decimal:
        return self._decimal("quantity_step")

    def margin_multiplier_decimal(self) -> Decimal | None:
        value = self.margin_multiplier
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        return self._decimal("margin_multiplier")

    def max_quantity_decimal(self) -> Decimal | None:
        return None if self.max_quantity is None else self._decimal("max_quantity")

    def validate(self) -> ValidationResult:
        errors: list[str] = []
        if not isinstance(self.instrument_type, str) or not self.instrument_type.strip():
            errors.append("invalid_instrument_type")
        _identity, identity_error = instrument_identity(
            self.pair,
            instrument_type=self.instrument_type,
            instrument_id=self.instrument_id,
        )
        if identity_error:
            errors.append(identity_error)
        if self.is_cfd:
            if not isinstance(self.calculation, str) or self.calculation.strip().upper() != "CFD":
                errors.append("invalid_cfd_calculation")
            if not isinstance(self.sector, str) or not self.sector.strip():
                errors.append("missing_cfd_sector")
            for name in ("margin_currency", "profit_currency"):
                value = getattr(self, name)
                if value is not None:
                    _currency, currency_error = validate_currency_code(value, name)
                    if currency_error:
                        errors.append(currency_error)
            for name in ("tick_size", "tick_value"):
                value = getattr(self, name)
                if value is not None and (not isinstance(value, str) or value.strip()):
                    parsed_value, value_error = parse_decimal(value, name)
                    if (
                        value_error
                        or parsed_value is None
                        or parsed_value < 0
                        or (name == "tick_size" and parsed_value == 0)
                    ):
                        errors.append(value_error or f"invalid_{name}")
            for provider_id, alias in self.provider_aliases.items():
                if str(provider_id).lower() == "mt5" and alias != self.instrument_id:
                    errors.append("cfd_provider_alias_mismatch")
        elif (
            str(self.calculation or "").strip().upper() in _CFD_CALCULATION_LABELS
            or str(self.sector or "").strip()
            or self.metadata
            or self.tick_size is not None
            or self.tick_value is not None
            or self.margin_currency is not None
            or self.profit_currency is not None
        ):
            # CFD-looking metadata must never silently turn an FX spec into a
            # different instrument merely because its pair looks like XAU/USD.
            errors.append("cfd_metadata_requires_cfd_instrument_type")
        parsed: dict[str, Decimal] = {}
        for name in (
            "pip_size", "price_tick_size", "contract_size", "min_quantity",
            "quantity_step", "margin_multiplier",
        ):
            raw = getattr(self, name)
            if self.broker_reported and name in {"pip_size", "margin_multiplier"} and (
                raw is None or (isinstance(raw, str) and not raw.strip())
            ):
                continue
            value, error = parse_decimal(raw, name)
            if error or value is None or value <= 0:
                errors.append(error or f"invalid_{name}")
            else:
                parsed[name] = value
        if self.broker_reported and self.max_quantity is None:
            errors.append("missing_max_quantity")
        if not isinstance(self.quote_precision, int) or isinstance(self.quote_precision, bool):
            errors.append("invalid_quote_precision")
        elif self.quote_precision < 0:
            errors.append("negative_quote_precision")
        maximum, maximum_error = parse_decimal(self.max_quantity, "max_quantity")
        if self.max_quantity is not None:
            if maximum_error or maximum is None or maximum <= 0:
                errors.append(maximum_error or "invalid_max_quantity")
            elif "min_quantity" in parsed and maximum < parsed["min_quantity"]:
                errors.append("max_quantity_below_minimum")
        if "pip_size" in parsed and "price_tick_size" in parsed and parsed["pip_size"] < parsed["price_tick_size"]:
            errors.append("pip_size_below_tick")
        if "price_tick_size" in parsed and isinstance(self.quote_precision, int) and decimal_places(parsed["price_tick_size"]) > self.quote_precision:
            errors.append("tick_precision_exceeds_quote_precision")
        if "min_quantity" in parsed and "quantity_step" in parsed and not is_multiple_of_step(parsed["min_quantity"], parsed["quantity_step"]):
            errors.append("minimum_not_step_aligned")
        try:
            QuantityUnit(self.quantity_unit_value)
        except ValueError:
            errors.append("invalid_quantity_unit")
        try:
            InstrumentStatus(self.status_value)
        except ValueError:
            errors.append("invalid_status")
        for name in ("correlation_group", "trading_calendar_id", "trading_calendar_version", "spec_version", "source"):
            value = getattr(self, name)
            if self.broker_reported and name in {"correlation_group", "trading_calendar_id", "trading_calendar_version"} and (
                value is None or (isinstance(value, str) and not value.strip())
            ):
                continue
            if not isinstance(value, str) or not value.strip():
                errors.append(f"missing_{name}")
        for provider_id, alias in self.provider_aliases.items():
            if not isinstance(provider_id, str) or not provider_id.strip():
                errors.append("invalid_provider_id")
            if not isinstance(alias, str) or not alias.strip():
                errors.append("invalid_provider_alias")
        return ValidationResult.fail(*errors) if errors else ValidationResult.ok()

    def parse_quantity(self, value: Any) -> tuple[Decimal | None, ValidationResult]:
        quantity, error = parse_decimal(value, "quantity")
        if error or quantity is None:
            return None, ValidationResult.fail(error or "invalid_quantity")
        errors: list[str] = []
        if quantity <= 0:
            errors.append("non_positive_quantity")
        try:
            minimum = self.min_quantity_decimal()
            step = self.quantity_step_decimal()
            maximum = self.max_quantity_decimal()
        except ValueError as exc:
            return None, ValidationResult.fail(str(exc))
        if quantity < minimum:
            errors.append("quantity_below_minimum")
        if maximum is not None and quantity > maximum:
            errors.append("quantity_above_maximum")
        if not is_multiple_of_step(quantity, step):
            errors.append("quantity_not_step_aligned")
        return (None, ValidationResult.fail(*errors)) if errors else (quantity, ValidationResult.ok())

    def to_base_units(self, quantity: Decimal) -> Decimal:
        if QuantityUnit(self.quantity_unit_value) is QuantityUnit.LOTS:
            return Decimal(quantity) * self.contract_size_decimal()
        return Decimal(quantity)

    def spread_pips(self, spread: Decimal) -> Decimal:
        if not Decimal(spread).is_finite() or Decimal(spread) < 0:
            raise ValueError("invalid_spread")
        pip_size = self.pip_size_decimal()
        if pip_size is None:
            raise ValueError("pip_size_unavailable")
        return Decimal(spread) / pip_size

    def validate_price(self, value: Any) -> ValidationResult:
        price, error = parse_decimal(value, "price")
        if error or price is None:
            return ValidationResult.fail(error or "invalid_price")
        errors: list[str] = []
        if price <= 0:
            errors.append("non_positive_price")
        if decimal_places(price) > self.quote_precision:
            errors.append("price_precision_exceeded")
        if not is_multiple_of_step(price, self.price_tick_size_decimal()):
            errors.append("price_not_tick_aligned")
        return ValidationResult.fail(*errors) if errors else ValidationResult.ok()

    def alias_for(self, provider_id: str) -> str | None:
        return self.provider_aliases.get(str(provider_id))

    def audit_view(self) -> dict[str, Any]:
        self_payload = {
            "pair": self.canonical_pair,
            "pip_size": self.pip_size,
            "price_tick_size": self.price_tick_size,
            "quote_precision": self.quote_precision,
            "contract_size": self.contract_size,
            "min_quantity": self.min_quantity,
            "quantity_step": self.quantity_step,
            "max_quantity": self.max_quantity,
            "quantity_unit": self.quantity_unit_value,
            "status": self.status_value,
            "spec_version": self.spec_version,
            "source": self.source,
            "provider_aliases": dict(self.provider_aliases),
            "broker_reported": self.broker_reported,
        }
        if self.is_cfd:
            self_payload.update(
                {
                    "instrument_type": "CFD",
                    "instrument_id": self.instrument_id,
                    "instrument_key": self.instrument_id,
                    "calculation": self.calculation,
                    "sector": self.sector,
                    "tick_size": self.tick_size,
                    "tick_value": self.tick_value,
                    "margin_currency": self.margin_currency,
                    "profit_currency": self.profit_currency,
                    "metadata": dict(self.metadata),
                }
            )
        return self_payload


__all__ = ["CurrencyPairSpec", "InstrumentStatus", "QuantityUnit"]
