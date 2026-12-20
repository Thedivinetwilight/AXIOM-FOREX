"""Reconcile AXIOM instrument specifications with the broker's own terms.

AXIOM keeps its instrument terms in a versioned catalog and refuses to invent
them.  MT5 reports its own terms (``symbol_info``).  This module compares the
two so that:

* market data is accepted only when the price grid agrees (precision/tick),
  because a quote with the wrong grid cannot be evaluated;
* an order is accepted only when the *contract* terms agree exactly -- digits,
  tick size, contract size, minimum volume, volume step -- and the catalog's
  maximum does not exceed the broker's. Catalog BASE_UNITS quantities are
  compared in broker lots only after exact contract-size conversion.

When they disagree the catalog is wrong (or stale) and trading stops with
``mt5_symbol_spec_mismatch`` and the precise diff, which is exactly the
information the operator needs to update the catalog.  Nothing is averaged,
rounded, or guessed.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from ...live.instruments import CurrencyPairSpec, QuantityUnit
from ...live.validation import ValidationResult

from .terminal import (
    MT5DataRefused,
    MT5SymbolInfo,
    cfd_calculation_name,
    cfd_sector_name,
    symbol_trade_mode_name,
)


@dataclass(frozen=True)
class SymbolCrossCheck:
    """The diff between the catalog spec and the broker symbol."""

    pair: str
    provider_symbol: str
    spec_version: str
    data_ok: bool
    trading_ok: bool
    errors: tuple[str, ...]
    differences: tuple[tuple[str, str, str], ...]
    broker_trade_mode: str

    @property
    def ok(self) -> bool:
        return self.data_ok and self.trading_ok

    def audit_view(self) -> dict[str, Any]:
        return {
            "pair": self.pair,
            "provider_symbol": self.provider_symbol,
            "spec_version": self.spec_version,
            "data_ok": self.data_ok,
            "trading_ok": self.trading_ok,
            "errors": list(self.errors),
            "differences": [
                {"field": field, "catalog": catalog, "broker": broker}
                for field, catalog, broker in self.differences
            ],
            "broker_trade_mode": self.broker_trade_mode,
            "source": "mt5_symbol_spec_crosscheck",
        }


_CFD_EXECUTION_FIELDS = frozenset({"execution", "trade_exemode"})
_CFD_FILLING_FIELDS = frozenset({"filling", "filling_mode", "filling_mask", "filling_mode_name"})


def _cfd_metadata_drift(
    spec: CurrencyPairSpec,
    info: MT5SymbolInfo,
    errors: list[str],
    differences: list[tuple[str, str, str]],
) -> bool:
    """Require the reviewed execution/filling facts to remain present.

    ``metadata`` contains the raw aliases used by the review.  Comparing those
    keys as well as their values catches a changed alias, a newly introduced
    conflicting alias, and a canonical field that disappears on a later poll.
    Hand-built typed info objects remain supported when they have no raw map.
    """

    metadata = dict(getattr(spec, "metadata", {}) or {})
    raw_values = dict(getattr(info, "raw_values", {}) or {})
    raw_keys = set(getattr(info, "raw_keys", ()) or ())
    raw_mode = bool(raw_values or raw_keys)
    ok = True
    for label, fields in (
        ("execution", _CFD_EXECUTION_FIELDS),
        ("filling", _CFD_FILLING_FIELDS),
    ):
        expected_keys = {key for key in fields if key in metadata}
        if raw_mode:
            current_keys = fields & (raw_keys | set(raw_values))
        else:
            current_keys = expected_keys
        if not expected_keys or not current_keys:
            errors.append(f"mt5_symbol_{label}_unconfirmed")
            differences.append((label, ",".join(sorted(expected_keys)) or "NOT_REVIEWED", "NOT_REPORTED"))
            ok = False
            continue
        if raw_mode and expected_keys != current_keys:
            errors.append(f"mt5_symbol_{label}_changed")
            differences.append((label, ",".join(sorted(expected_keys)), ",".join(sorted(current_keys))))
            ok = False
        for key in sorted(expected_keys):
            expected = metadata[key]
            actual = raw_values.get(key) if key in raw_values else getattr(info, key, None)
            if expected is None or (isinstance(expected, str) and not expected.strip()):
                errors.append(f"mt5_symbol_{label}_unconfirmed")
                differences.append((key, "BLANK", "NOT_REPORTED"))
                ok = False
                continue
            if actual is None or (isinstance(actual, str) and not actual.strip()) or str(actual) != str(expected):
                errors.append(f"mt5_symbol_{label}_mismatch")
                differences.append((key, str(expected), str(actual)))
                ok = False
    return ok


def cross_check(spec: CurrencyPairSpec, info: MT5SymbolInfo) -> SymbolCrossCheck:
    errors: list[str] = []
    differences: list[tuple[str, str, str]] = []

    def compare(field: str, catalog: Any, broker: Any) -> bool:
        if str(catalog) != str(broker):
            differences.append((field, str(catalog), str(broker)))
            return False
        return True

    def same_decimal(catalog: Any, broker: Any) -> bool:
        try:
            return Decimal(str(catalog)).normalize() == Decimal(str(broker)).normalize()
        except Exception:
            return False

    def sector_key(value: Any) -> str:
        return " ".join(str(value or "").replace("_", " ").replace("-", " ").split()).upper()

    is_cfd = bool(getattr(spec, "is_cfd", False))
    price_grid_ok = True
    cfd_metadata_ok = True
    if is_cfd:
        exact_id = str(getattr(spec, "instrument_id", "") or "")
        if not exact_id or info.name != exact_id:
            errors.append("mt5_symbol_identity_mismatch")
            differences.append(("instrument_id", exact_id, info.name))
            price_grid_ok = False
        calculation = cfd_calculation_name(info)
        expected_calculation = str(getattr(spec, "calculation", "") or "").strip().upper()
        if not calculation or calculation == "CONFLICT":
            errors.append("mt5_symbol_calculation_unconfirmed")
            differences.append(("calculation", expected_calculation, calculation or "NOT_REPORTED"))
            price_grid_ok = False
        elif expected_calculation == "CFD":
            # All three numeric MT5 CFD modes are explicitly CFD families;
            # their raw mode remains in the specification version and a later
            # mode change therefore requires a fresh review.
            if calculation not in {"CFD", "CFD_INDEX", "CFD_LEVERAGE"}:
                errors.append("mt5_symbol_calculation_mismatch")
                differences.append(("calculation", expected_calculation, calculation))
                price_grid_ok = False
        elif calculation != expected_calculation:
            errors.append("mt5_symbol_calculation_mismatch")
            differences.append(("calculation", expected_calculation, calculation))
            price_grid_ok = False
        sector = cfd_sector_name(info)
        expected_sector = sector_key(getattr(spec, "sector", ""))
        actual_sector = sector_key(sector)
        if not actual_sector:
            errors.append("mt5_symbol_sector_unconfirmed")
            differences.append(("sector", expected_sector, "NOT_REPORTED"))
            price_grid_ok = False
        elif actual_sector != expected_sector:
            errors.append("mt5_symbol_sector_mismatch")
            differences.append(("sector", expected_sector, sector))
            price_grid_ok = False
        for field_name, spec_value, broker_value in (
            ("tick_size", getattr(spec, "tick_size", None), info.tick_size),
            ("tick_value", getattr(spec, "tick_value", None), info.tick_value),
        ):
            if spec_value is None and broker_value is not None:
                errors.append(f"mt5_symbol_{field_name}_changed")
                differences.append((field_name, "NOT_REPORTED", str(broker_value)))
                price_grid_ok = False
            elif spec_value is not None:
                if broker_value is None or not same_decimal(spec_value, broker_value):
                    errors.append(f"mt5_symbol_{field_name}_mismatch")
                    differences.append((field_name, str(spec_value), str(broker_value)))
                    price_grid_ok = False
        cfd_metadata_ok = _cfd_metadata_drift(spec, info, errors, differences)
    else:
        base, quote = _legs(str(spec.pair))
        if base and info.currency_base and base != info.currency_base.upper():
            # The symbol is not the instrument the catalog means: even its quotes
            # are the wrong instrument's.
            errors.append("mt5_symbol_currency_mismatch")
            differences.append(("currency_base", base, info.currency_base))
            price_grid_ok = False
        if quote and info.currency_profit and quote != info.currency_profit.upper():
            errors.append("mt5_symbol_currency_mismatch")
            differences.append(("currency_profit", quote, info.currency_profit))
            price_grid_ok = False

    data_ok = price_grid_ok
    if not compare("quote_precision", spec.quote_precision, info.digits):
        data_ok = False
        errors.append("mt5_symbol_precision_mismatch")
    if not compare(
        "price_tick_size",
        spec.price_tick_size_decimal().normalize(),
        info.point.normalize(),
    ):
        data_ok = False
        errors.append("mt5_symbol_tick_mismatch")

    trading_ok = data_ok and cfd_metadata_ok
    contract_size = spec.contract_size_decimal()
    if not compare(
        "contract_size",
        contract_size.normalize(),
        info.trade_contract_size.normalize(),
    ):
        trading_ok = False
        errors.append("mt5_symbol_contract_size_mismatch")

    # Catalog quantities are expressed in their declared unit, while MT5's
    # minimum, step and maximum are always lots. Compare like with like; for a
    # BASE_UNITS catalog, the exact conversion is base units / contract size.
    try:
        quantity_unit = QuantityUnit(spec.quantity_unit_value)
    except (TypeError, ValueError):
        quantity_unit = None

    def catalog_volume_in_lots(quantity: Decimal) -> Decimal | None:
        if quantity_unit == QuantityUnit.LOTS:
            return quantity
        if quantity_unit != QuantityUnit.BASE_UNITS or contract_size <= 0:
            return None
        lots = quantity / contract_size
        return lots if lots * contract_size == quantity else None

    minimum_lots = catalog_volume_in_lots(spec.min_quantity_decimal())
    if minimum_lots is None:
        trading_ok = False
        errors.append("mt5_symbol_min_volume_mismatch")
        differences.append(("min_quantity", str(spec.min_quantity), str(info.volume_min)))
    elif not compare(
        "min_quantity", minimum_lots.normalize(), info.volume_min.normalize()
    ):
        trading_ok = False
        errors.append("mt5_symbol_min_volume_mismatch")

    step_lots = catalog_volume_in_lots(spec.quantity_step_decimal())
    if step_lots is None:
        trading_ok = False
        errors.append("mt5_symbol_volume_step_mismatch")
        differences.append(("quantity_step", str(spec.quantity_step), str(info.volume_step)))
    elif not compare(
        "quantity_step", step_lots.normalize(), info.volume_step.normalize()
    ):
        trading_ok = False
        errors.append("mt5_symbol_volume_step_mismatch")

    max_quantity = spec.max_quantity_decimal()
    if max_quantity is not None:
        max_lots = catalog_volume_in_lots(max_quantity)
        if max_lots is None:
            trading_ok = False
            errors.append("mt5_symbol_max_volume_exceeded")
            differences.append(
                ("max_quantity", str(max_quantity), str(info.volume_max))
            )
        elif getattr(spec, "broker_reported", False) and max_lots != info.volume_max:
            # A broker-derived specification is a snapshot, not a permanent
            # contract.  Both directions of a changed maximum must reblock;
            # treating a larger new broker maximum as harmless would leave a
            # stale specification in the execution path.
            trading_ok = False
            errors.append("mt5_symbol_max_volume_mismatch")
            differences.append(("max_quantity", str(max_lots), str(info.volume_max)))
        elif max_lots > info.volume_max:
            trading_ok = False
            errors.append("mt5_symbol_max_volume_exceeded")
            differences.append(("max_quantity", str(max_lots), str(info.volume_max)))
    if not info.tradable:
        trading_ok = False
        errors.append("mt5_symbol_not_fully_tradable")
        differences.append(
            ("trade_mode", "FULL", symbol_trade_mode_name(info.trade_mode))
        )

    return SymbolCrossCheck(
        pair=str(getattr(spec, "instrument_key", "") or spec.pair),
        provider_symbol=info.name,
        spec_version=str(spec.spec_version),
        data_ok=data_ok,
        trading_ok=trading_ok,
        errors=tuple(dict.fromkeys(errors)),
        differences=tuple(differences),
        broker_trade_mode=symbol_trade_mode_name(info.trade_mode),
    )


def require_data(spec: CurrencyPairSpec, info: MT5SymbolInfo) -> SymbolCrossCheck:
    check = cross_check(spec, info)
    if not check.data_ok:
        raise MT5DataRefused(
            "mt5_symbol_spec_mismatch",
            ",".join(check.errors) or "price_grid_mismatch",
        )
    return check


def require_trading(spec: CurrencyPairSpec, info: MT5SymbolInfo) -> SymbolCrossCheck:
    check = cross_check(spec, info)
    if not check.trading_ok:
        raise MT5DataRefused(
            "mt5_symbol_spec_mismatch",
            ",".join(check.errors) or "contract_terms_mismatch",
        )
    return check


def broker_terms_candidate(spec: CurrencyPairSpec, info: MT5SymbolInfo) -> dict[str, Any]:
    """The catalog entry the broker's own terms imply.

    Returned for the operator to review and commit with an explicit version; it
    is never applied automatically.  Every value comes from ``symbol_info``.
    """

    return {
        "pair": str(getattr(spec, "instrument_key", "") or spec.pair),
        "instrument_type": str(getattr(spec, "instrument_type", "FX") or "FX").upper(),
        "instrument_id": str(getattr(spec, "instrument_id", "") or ""),
        "calculation": str(getattr(spec, "calculation", "") or ""),
        "sector": str(getattr(spec, "sector", "") or ""),
        "tick_size": (
            None if getattr(spec, "tick_size", None) is None else str(spec.tick_size)
        ),
        "tick_value": (
            None if getattr(spec, "tick_value", None) is None else str(spec.tick_value)
        ),
        "pip_size": (
            None if spec.pip_size_decimal() is None else str(spec.pip_size_decimal())
        ),
        "price_tick_size": str(info.point.normalize()),
        "quote_precision": info.digits,
        "contract_size": str(info.trade_contract_size.normalize()),
        "min_quantity": str(info.volume_min.normalize()),
        "quantity_step": str(info.volume_step.normalize()),
        "max_quantity": str(info.volume_max.normalize()),
        "quantity_unit": QuantityUnit.LOTS.value,
        "margin_multiplier": "not_reported_by_mt5" if getattr(spec, "broker_reported", False) else "operator_supplied",
        "correlation_group": "not_used_by_starter" if getattr(spec, "broker_reported", False) else "operator_supplied",
        "trading_calendar_id": "not_used_by_starter" if getattr(spec, "broker_reported", False) else "operator_supplied",
        "trading_calendar_version": "not_used_by_starter" if getattr(spec, "broker_reported", False) else "operator_supplied",
        "status": "ACTIVE" if info.tradable else "INACTIVE",
        "spec_version": "operator_supplied",
        "source": "mt5_symbol_info",
        "provider_aliases": {"mt5": info.name},
        "broker_symbol": info.name,
    }


def to_broker_volume(
    spec: CurrencyPairSpec, quantity: Decimal, info: MT5SymbolInfo
) -> tuple[Decimal | None, ValidationResult]:
    """AXIOM quantity -> MT5 lots, exactly, or a refusal.

    MT5 volumes are always lots.  A ``BASE_UNITS`` catalog converts through the
    contract size and must divide evenly; rounding a volume would place a
    different order than the gated one, so it is refused.
    """

    errors: list[str] = []
    quantity, quantity_result = spec.parse_quantity(quantity)
    if quantity is None:
        return None, quantity_result
    unit = QuantityUnit(spec.quantity_unit_value)
    if unit == QuantityUnit.LOTS:
        lots = quantity
    else:
        contract = spec.contract_size_decimal()
        if contract <= 0:
            return None, ValidationResult.fail("invalid_contract_size")
        # Exact division only: a base-unit size that is not a whole number of
        # lots would have to be rounded, and a rounded volume is not the gated
        # order.  The broker step check below reports it precisely.
        lots = quantity / contract
    if lots < info.volume_min:
        errors.append("quantity_below_broker_minimum")
    if lots > info.volume_max:
        errors.append("quantity_above_broker_maximum")
    if info.volume_step > 0:
        steps = lots / info.volume_step
        if steps != steps.to_integral_value():
            errors.append("quantity_not_step_aligned_with_broker")
    if errors:
        return None, ValidationResult.fail(*errors)
    return lots.normalize(), ValidationResult.ok()


def _legs(pair: str) -> tuple[str, str]:
    text = pair.replace("/", "").replace("-", "").replace("_", "").upper()
    if len(text) != 6:
        return ("", "")
    return (text[:3], text[3:])
