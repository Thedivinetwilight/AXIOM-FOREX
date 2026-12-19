"""Explicit instrument terms required by the guarded MT5 adapter.

A caller supplies a reviewed specification and the adapter cross-checks it
against the selected terminal's own ``symbol_info`` facts before a broker
request.  The MT5 starter may instead build a ``broker_reported`` snapshot from
read-only ``symbol_info``; only fields MT5 cannot reliably supply (pip size,
margin multiplier, correlation/calendar metadata) are explicitly unavailable.
No symbol mapping or unavailable contract term is inferred.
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
    parse_decimal,
)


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
    """Reviewed broker terms for one currency pair.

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

    def __post_init__(self) -> None:
        object.__setattr__(self, "provider_aliases", MappingProxyType(dict(self.provider_aliases)))

    @property
    def canonical_pair(self) -> str | None:
        pair, _ = canonical_pair(self.pair)
        return pair

    @property
    def base_currency(self) -> str:
        pair = self.canonical_pair
        return pair.split("/")[0] if pair else ""

    @property
    def quote_currency(self) -> str:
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
        pair, pair_error = canonical_pair(self.pair)
        if pair_error or pair is None:
            errors.append(pair_error or "invalid_pair")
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
        return {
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


__all__ = ["CurrencyPairSpec", "InstrumentStatus", "QuantityUnit"]
