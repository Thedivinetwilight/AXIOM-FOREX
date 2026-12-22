"""Read-only MT5 symbol review for the starter strategy.

This module never selects a symbol in Market Watch and never submits an order.
It reads ``symbol_info`` from an already-connected terminal, validates the
broker-reported contract and volume fields, and builds a specification that the
existing adapter can cross-check immediately before execution.

FX and CFD identities are deliberately different.  FX uses the currency legs
reported by MT5.  A CFD must explicitly report a CFD calculation mode and its
sector; its exact broker symbol is the identity, and no FX pair is inferred.
MT5 does not reliably provide every future cost, so those facts remain separate
from operator-chosen risk and cost allowances.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Mapping

from ...live.instruments import CurrencyPairSpec
from ...live.validation import canonical_pair
from .orders import filling_for
from .symbols import cross_check
from .terminal import (
    MT5SymbolInfo,
    SYMBOL_CALC_MODE_NAMES,
    SYMBOL_TRADE_EXECUTION_NAMES,
    _calculation_text,
    cfd_calculation_name,
    cfd_sector_name,
)


COST_CAVEATS: tuple[dict[str, str], ...] = (
    {
        "item": "commission",
        "status": "NOT_RELIABLY_REPORTED",
        "note": "MT5 symbol_info does not provide a reliable future commission total. Choose cost_allowance from the broker fee schedule.",
    },
    {
        "item": "spread_and_slippage",
        "status": "CURRENT_SPREAD_ONLY",
        "note": "The reported spread is current metadata, not a future execution-cost guarantee. Include expected spread and slippage in cost_allowance.",
    },
    {
        "item": "swap_rollover",
        "status": "RATES_MAY_BE_AVAILABLE",
        "note": "Reported swap fields are not a reliable forecast of future rollover charges. Review the broker schedule and choose cost_allowance.",
    },
    {
        "item": "gap_risk",
        "status": "NOT_PREDICTABLE",
        "note": "Gaps and broker execution can exceed an estimated stop loss. No allowance guarantees a maximum loss.",
    },
)

_CFD_CALCULATIONS = frozenset({"CFD", "CFD_INDEX", "CFD_LEVERAGE"})
_FX_CALCULATIONS = frozenset({"FOREX", "FOREX_NO_LEVERAGE"})
_CFD_REVIEW_FIELDS = frozenset(
    {
        "calculation",
        "trade_calc_mode",
        "sector",
        "sector_name",
        "category",
        "category_name",
        "tick_size",
        "trade_tick_size",
        "tick_value",
        "trade_tick_value",
        "trade_tick_value_profit",
        "trade_tick_value_loss",
        "currency_base",
        "currency_profit",
        "currency_margin",
        "execution",
        "trade_exemode",
        "filling",
        "filling_mode",
        "filling_mask",
        "commission",
        "commission_per_lot",
        "commission_min",
        "commission_minimum",
        "min_commission",
        "swap_type",
        "swap_mode_name",
        "swap_basis",
        "swap_calculation_basis",
        "swap_mode",
        "swap_long",
        "swap_short",
        "swap_rollover3days",
        "friday_multiplier",
    }
)


def _blocker(reason: str, message: str, hint: str = "") -> dict[str, str]:
    return {"reason": reason, "message": message, "hint": hint}


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _execution_fact(value: Any) -> Any:
    if value is None:
        return None
    try:
        numeric = int(value)
    except (TypeError, ValueError):
        return str(value)
    if str(value).strip() == str(numeric):
        return SYMBOL_TRADE_EXECUTION_NAMES.get(numeric, f"UNKNOWN_{numeric}")
    return str(value)


def _raw_keys(info: MT5SymbolInfo) -> tuple[str, ...]:
    return tuple(str(item) for item in (getattr(info, "raw_keys", ()) or ()))


def _raw_value(info: MT5SymbolInfo, *names: str) -> Any:
    """Read an explicitly present raw field, or a typed value for hand-built info."""

    raw_values = getattr(info, "raw_values", {}) or {}
    keys = set(_raw_keys(info))
    for name in names:
        if name in raw_values:
            return raw_values[name]
    if keys:
        for name in names:
            if name in keys:
                return getattr(info, name, None)
        return None
    for name in names:
        value = getattr(info, name, None)
        if value is not None:
            return value
    return None


def _has_raw(info: MT5SymbolInfo, *names: str) -> bool:
    keys = set(_raw_keys(info))
    if not keys:
        # Hand-built MT5SymbolInfo objects predate raw_keys.  Preserve the old
        # behavior for the common typed fields, but optional CFD fields still
        # need an actual value before they can be called reported.
        return True
    return any(name in keys for name in names)


def _has_cfd_field(info: MT5SymbolInfo, *names: str) -> bool:
    keys = set(_raw_keys(info))
    if keys:
        return any(name in keys for name in names)
    value = _raw_value(info, *names)
    return value is not None and str(value).strip() != ""


def _has_reported_value(info: MT5SymbolInfo, *names: str) -> bool:
    """Whether a raw required field has a real value, not merely a key.

    The terminal's typed view intentionally defaults some absent values to
    zero.  Review must not turn an explicit null/blank raw value into a valid
    zero contract fact.  Canonical names are checked in the order supplied;
    an invalid canonical value is not hidden by a later alias.
    """

    raw_values = getattr(info, "raw_values", {}) or {}
    keys = set(_raw_keys(info))
    for name in names:
        if name in raw_values:
            value = raw_values[name]
            return value is not None and (
                not isinstance(value, str) or bool(value.strip())
            )
        if name in keys:
            value = getattr(info, name, None)
            return value is not None and (
                not isinstance(value, str) or bool(value.strip())
            )
    if not keys:
        value = _raw_value(info, *names)
        return value is not None and (
            not isinstance(value, str) or bool(value.strip())
        )
    return False


def _calculation_token(value: Any) -> str:
    if value is None or not str(value).strip():
        return ""
    try:
        numeric = int(value)
    except (TypeError, ValueError):
        numeric = None
    if numeric is not None and str(value).strip() == str(numeric):
        return SYMBOL_CALC_MODE_NAMES.get(numeric, f"UNKNOWN_{numeric}")
    return _calculation_text(value)


def _is_cfd(info: MT5SymbolInfo) -> bool:
    calculation = cfd_calculation_name(info)
    if calculation in _CFD_CALCULATIONS:
        return True
    if calculation == "CONFLICT":
        # A conflict must not fall back to the FX path.  If either explicitly
        # supplied field says CFD, review it as a blocked/ambiguous CFD.
        for name in ("trade_calc_mode", "calculation"):
            if _calculation_token(_raw_value(info, name)) in _CFD_CALCULATIONS:
                return True
    return False


def _sector_key(value: Any) -> str:
    return " ".join(str(value or "").replace("_", " ").replace("-", " ").split()).upper()


def _is_precious_metals(info: MT5SymbolInfo) -> bool:
    return _sector_key(cfd_sector_name(info)) == "PRECIOUS METALS"


def _expected_symbol(value: Any) -> str:
    """Normalize an already-selected expected symbol for an identity check only."""

    return (
        str(value or "")
        .strip()
        .upper()
        .replace("/", "")
        .replace("-", "")
        .replace("_", "")
    )


def _contract_payload(info: MT5SymbolInfo) -> dict[str, Any]:
    """Contract fields used for a stable, non-secret specification version."""

    payload: dict[str, Any] = {
        "name": info.name,
        "digits": info.digits,
        "point": str(info.point),
        "trade_contract_size": str(info.trade_contract_size),
        "volume_min": str(info.volume_min),
        "volume_max": str(info.volume_max),
        "volume_step": str(info.volume_step),
        "currency_base": info.currency_base,
        "currency_profit": info.currency_profit,
        "currency_margin": info.currency_margin,
        "trade_mode": info.trade_mode,
        "filling_mask": info.filling_mask,
        "stops_level": info.stops_level,
        "freeze_level": info.freeze_level,
        # Swap and quote snapshots are review facts, not immutable contract
        # terms.  They are deliberately excluded from the FX specification
        # hash; their changing values are covered by the cost caveats instead.
    }
    if _is_cfd(info):
        # CFD classification and contract metadata are part of the reviewed
        # identity.  Include the raw aliases as well as typed values so adding,
        # removing, or changing one after review cannot be silently adopted.
        payload["instrument_type"] = "CFD"
        payload["instrument_id"] = info.name
        payload["calculation"] = cfd_calculation_name(info) or "UNCONFIRMED"
        payload["sector"] = cfd_sector_name(info)
        payload["tick_size"] = _plain(info.tick_size)
        payload["tick_value"] = _plain(info.tick_value)
        payload["cfd_metadata"] = _cfd_metadata(info)
    return payload


def _cfd_metadata(info: MT5SymbolInfo) -> dict[str, Any]:
    raw_values = getattr(info, "raw_values", {}) or {}
    if raw_values:
        return {
            str(key): _plain(value)
            for key, value in raw_values.items()
            if str(key) in _CFD_REVIEW_FIELDS
        }
    result: dict[str, Any] = {}
    for name in sorted(_CFD_REVIEW_FIELDS):
        if hasattr(info, name):
            value = getattr(info, name)
            if value is not None:
                result[name] = _plain(value)
    return result


def _facts(info: MT5SymbolInfo) -> dict[str, Any]:
    facts: dict[str, Any] = _plain(info.audit_view())
    reported = set(_raw_keys(info))
    cfd = _is_cfd(info)

    def has(name: str) -> bool:
        return not reported or name in reported

    def has_any(*names: str) -> bool:
        return not reported or any(name in reported for name in names)

    spread = info.spread if has_any("spread", "spread_points") else None
    stops = info.stops_level if has_any("trade_stops_level", "stops_level") else None
    freeze = info.freeze_level if has_any("trade_freeze_level", "freeze_level") else None
    digits = info.digits if has("digits") else None
    try:
        _filling_value, filling_mode = filling_for(info)
    except Exception:
        filling_mode = "NOT_REPORTED"
    try:
        minimum_stop_price = (
            None if stops is None else str(info.point * Decimal(stops))
        )
    except Exception:
        minimum_stop_price = None
    calculation = cfd_calculation_name(info) if cfd else None
    facts.update(
        {
            "digits": digits,
            "point": str(info.point),
            "filling_mode": filling_mode,
            "contract_size": str(info.trade_contract_size),
            "volume_min_lots": str(info.volume_min),
            "volume_step_lots": str(info.volume_step),
            "volume_max_lots": str(info.volume_max),
            "spread_points": spread,
            "stops_level": stops,
            "freeze_level": freeze,
            "minimum_stop_distance_points": stops,
            "minimum_stop_distance_price": minimum_stop_price,
            "bid": None if info.bid is None else str(info.bid),
            "ask": None if info.ask is None else str(info.ask),
            "quote_time": None if info.time is None else info.time.isoformat(),
            "source": "mt5_symbol_info",
            "instrument_type": "CFD" if cfd else "FX",
            "instrument_id": info.name if cfd else "",
            "calculation": calculation,
            "sector": _plain(info.sector) if _has_cfd_field(info, "sector_name", "sector", "category", "category_name") else None,
            "tick_size": _plain(info.tick_size) if _has_cfd_field(info, "trade_tick_size", "tick_size") else None,
            "tick_value": _plain(info.tick_value) if _has_cfd_field(info, "trade_tick_value", "tick_value") else None,
            "execution": _execution_fact(info.execution) if _has_cfd_field(info, "execution", "trade_exemode") else None,
            "filling": _plain(info.filling) if _has_cfd_field(info, "filling", "filling_mode_name") else None,
            "commission": _plain(info.commission) if _has_cfd_field(info, "commission", "commission_per_lot") else None,
            "commission_min": _plain(info.commission_min) if _has_cfd_field(info, "commission_min", "commission_minimum", "min_commission") else None,
            "swap_type": _plain(info.swap_type) if _has_cfd_field(info, "swap_type", "swap_mode_name") else None,
            "swap_basis": _plain(info.swap_basis) if _has_cfd_field(info, "swap_basis", "swap_calculation_basis") else None,
            "friday_multiplier": _plain(info.friday_multiplier) if _has_cfd_field(info, "friday_multiplier") else None,
        }
    )
    if reported:
        # The terminal uses zero/empty defaults for some absent raw fields.
        # Never turn those defaults into facts in the operator review.  Each
        # group also honours an explicitly supplied alias.
        display_groups = (
            (("name",), ("symbol",)),
            (("digits",), ("digits",)),
            (("point",), ("point",)),
            (("trade_contract_size", "contract_size"), ("trade_contract_size", "contract_size")),
            (("volume_min", "volume_min_lots"), ("volume_min", "volume_min_lots")),
            (("volume_max", "volume_max_lots"), ("volume_max", "volume_max_lots")),
            (("volume_step", "volume_step_lots"), ("volume_step", "volume_step_lots")),
            (("currency_base",), ("currency_base",)),
            (("currency_profit", "profit_currency"), ("currency_profit",)),
            (("currency_margin", "margin_currency"), ("currency_margin",)),
            (("trade_mode",), ("trade_mode", "trade_mode_name")),
            (("filling_mode", "filling_mask", "filling", "filling_mode_name"), ("filling_mask", "filling_mode")),
            (("spread", "spread_points"), ("spread_points",)),
            (("trade_stops_level", "stops_level"), ("stops_level", "minimum_stop_distance_points", "minimum_stop_distance_price")),
            (("trade_freeze_level", "freeze_level"), ("freeze_level",)),
            (("swap_long",), ("swap_long",)),
            (("swap_short",), ("swap_short",)),
            (("swap_mode",), ("swap_mode",)),
            (("swap_rollover3days",), ("swap_rollover3days",)),
        )
        for raw_names, display_names in display_groups:
            if not any(name in reported for name in raw_names):
                for display_name in display_names:
                    facts[display_name] = None
    unconfirmed = _unconfirmed(info, cfd=cfd)
    facts["api_unconfirmed"] = [item["field"] for item in unconfirmed]
    return facts


def _unconfirmed(info: MT5SymbolInfo, *, cfd: bool) -> tuple[dict[str, str], ...]:
    """Fields whose values must not be presented as confirmed MT5 facts."""

    entries: list[dict[str, str]] = [
        {
            "field": "pip_size",
            "status": "NOT_AVAILABLE_FROM_SYMBOL_INFO",
            "note": "Use the broker point for this starter; no pip size is inferred.",
        },
        {
            "field": "margin_multiplier",
            "status": "NOT_AVAILABLE_FROM_SYMBOL_INFO",
            "note": "Broker-computed margin is required; no multiplier is inferred.",
        },
        {
            "field": "correlation_group",
            "status": "NOT_USED_BY_STARTER",
            "note": "No correlation group is invented.",
        },
        {
            "field": "trading_calendar",
            "status": "NOT_USED_BY_STARTER",
            "note": "No trading calendar is inferred from the symbol name.",
        },
    ]
    if cfd:
        for name in ("commission", "commission_min", "friday_multiplier"):
            entries.append(
                {
                    "field": name,
                    "status": "NOT_CONFIRMED_BY_MT5_SYMBOL_INFO",
                    "note": "Any supplied value is an operator/broker specification fact, not a confirmed future MT5 cost or rollover term.",
                }
            )
        # Non-standard aliases remain visible, but their source is explicit.
        for name, canonical, aliases in (
            ("calculation", ("trade_calc_mode",), ("calculation",)),
            ("sector", ("sector_name",), ("sector", "category", "category_name")),
            ("tick_size", ("trade_tick_size",), ("tick_size",)),
            ("tick_value", ("trade_tick_value",), ("tick_value",)),
            ("execution", ("trade_exemode",), ("execution",)),
            ("filling", ("filling_mode", "filling_mask"), ("filling", "filling_mode_name")),
            ("contract_size", ("trade_contract_size",), ("contract_size",)),
            ("volume_min", ("volume_min",), ("volume_min_lots",)),
            ("volume_max", ("volume_max",), ("volume_max_lots",)),
            ("volume_step", ("volume_step",), ("volume_step_lots",)),
            ("currency_profit", ("currency_profit",), ("profit_currency",)),
            ("currency_margin", ("currency_margin",), ("margin_currency",)),
            ("spread_points", ("spread",), ("spread_points",)),
            ("stops_level", ("trade_stops_level",), ("stops_level",)),
            ("freeze_level", ("trade_freeze_level",), ("freeze_level",)),
        ):
            if _has_cfd_field(info, *aliases) and not _has_cfd_field(info, *canonical):
                entries.append(
                    {
                        "field": name,
                        "status": "OPERATOR_SUPPLIED_ALIAS_NOT_CONFIRMED_BY_SYMBOL_INFO",
                        "note": f"The supplied {name} alias was not confirmed through its canonical MT5 field.",
                    }
                )
        for name in ("swap_type", "swap_basis"):
            if _has_cfd_field(info, name):
                entries.append(
                    {
                        "field": name,
                        "status": "OPERATOR_SUPPLIED_NOT_CONFIRMED_BY_SYMBOL_INFO",
                        "note": f"The supplied {name} label is not a confirmed MT5 symbol_info field; review the broker swap schedule.",
                    }
                )
        if (
            _has_cfd_field(info, "filling", "filling_mode_name")
            and not _has_cfd_field(info, "filling_mode", "filling_mask")
        ):
            entries.append(
                {
                    "field": "filling_mask",
                    "status": "DERIVED_FROM_OPERATOR_TEXT_NOT_CONFIRMED_BY_SYMBOL_INFO",
                    "note": "The numeric filling mask was derived only from the supplied filling text; it is not a canonical MT5 reading.",
                }
            )
    # Stable de-duplication without hiding distinct fields.
    unique: dict[tuple[str, str], dict[str, str]] = {}
    for item in entries:
        unique[(item["field"], item["status"])] = item
    return tuple(unique.values())


def _derived_pair(info: MT5SymbolInfo) -> tuple[str, str]:
    base = str(info.currency_base or "").strip().upper()
    quote = str(info.currency_profit or "").strip().upper()
    if not base or not quote:
        return "", "strategy_broker_pair_unavailable"
    pair, error = canonical_pair(f"{base}/{quote}")
    if error or pair is None:
        return "", "strategy_broker_pair_unavailable"
    return pair, ""


def broker_spec_from_info(
    info: MT5SymbolInfo,
    broker_symbol: str,
    *,
    pair: str | None = None,
) -> CurrencyPairSpec:
    """Build an order specification exclusively from explicitly reported fields.

    FX retains canonical currency-leg derivation.  CFD uses ``pair=''`` and an
    exact ``instrument_id``; an expected pair may only be used to confirm that
    it names the same exact symbol, never as a substitute instrument identity.
    """

    cfd = _is_cfd(info)
    calculation_name = cfd_calculation_name(info)
    calculation_reported = _has_cfd_field(info, "trade_calc_mode", "calculation")
    if cfd:
        if calculation_name not in _CFD_CALCULATIONS:
            raise ValueError("strategy_cfd_classification_unconfirmed")
        if pair is not None and _expected_symbol(pair) != _expected_symbol(info.name):
            raise ValueError("strategy_instrument_mismatch")
        selected_pair = ""
        instrument_type = "CFD"
        instrument_id = info.name
        calculation = "CFD"
        sector = cfd_sector_name(info)
        tick_size = info.tick_size
        tick_value = info.tick_value
        margin_currency = info.currency_margin
        profit_currency = info.currency_profit or None
        metadata = _cfd_metadata(info)
    else:
        # This builder supports the starter's FX and explicitly reviewed CFD
        # paths only.  Never discard explicit non-FX/blank/conflicting
        # classification and silently manufacture an FX specification.
        if _is_precious_metals(info) or (
            calculation_reported and calculation_name not in _FX_CALCULATIONS
        ):
            raise ValueError("strategy_instrument_type_unsupported")
        derived_pair, _pair_error = _derived_pair(info)
        selected_pair = derived_pair if pair is None else str(pair or "")
        instrument_type = "FX"
        instrument_id = ""
        calculation = ""
        sector = ""
        tick_size = None
        tick_value = None
        margin_currency = None
        profit_currency = None
        metadata = {}
    payload = json.dumps(_contract_payload(info), sort_keys=True, default=str)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return CurrencyPairSpec(
        pair=selected_pair,
        pip_size=None,
        price_tick_size=info.point,
        quote_precision=info.digits,
        contract_size=info.trade_contract_size,
        min_quantity=info.volume_min,
        quantity_step=info.volume_step,
        max_quantity=info.volume_max,
        quantity_unit="LOTS",
        margin_multiplier=None,
        correlation_group="",
        trading_calendar_id="",
        trading_calendar_version="",
        status="ACTIVE" if info.tradable else "INACTIVE",
        spec_version=f"mt5-symbol-info-{digest}",
        source="mt5_symbol_info",
        provider_aliases={"mt5": broker_symbol} if broker_symbol else {},
        broker_reported=True,
        instrument_type=instrument_type,
        instrument_id=instrument_id,
        calculation=calculation,
        sector=sector,
        tick_size=tick_size,
        tick_value=tick_value,
        margin_currency=margin_currency,
        profit_currency=profit_currency,
        metadata=metadata,
    )


@dataclass(frozen=True)
class SymbolReview:
    """Safe review payload plus the internal specification for the worker."""

    symbol: str
    pair: str = ""
    spec: CurrencyPairSpec | None = None
    facts: Mapping[str, Any] = field(default_factory=dict)
    blockers: tuple[dict[str, str], ...] = ()
    costs: tuple[dict[str, str], ...] = COST_CAVEATS
    unconfirmed: tuple[dict[str, str], ...] = ()
    instrument_type: str = "FX"
    instrument_id: str = ""

    @property
    def valid(self) -> bool:
        return bool(
            self.spec is not None
            and not self.blockers
            and self.spec.validate().valid
        )

    @property
    def spec_version(self) -> str:
        return str(self.spec.spec_version) if self.spec is not None else ""

    def view(self) -> dict[str, Any]:
        kind = (
            "CFD" if self.spec is not None and self.spec.is_cfd else self.instrument_type
        )
        payload = {
            "symbol": self.symbol,
            "pair": self.pair,
            "status": "REVIEWED" if self.valid else "BLOCKED",
            "spec_version": self.spec_version,
            "facts": _plain(dict(self.facts)),
            "blockers": [dict(item) for item in self.blockers],
            "costs": [dict(item) for item in self.costs],
        }
        if kind != "FX":
            payload.update(
                {
                    "instrument_type": kind,
                    "instrument_id": (
                        self.spec.instrument_id
                        if self.spec is not None and self.spec.instrument_id
                        else self.instrument_id
                    ),
                    "unconfirmed": [dict(item) for item in self.unconfirmed],
                }
            )
        return payload


def _failed_review(
    symbol: str,
    reason: str,
    message: str,
    hint: str,
) -> SymbolReview:
    return SymbolReview(
        symbol=symbol,
        blockers=(_blocker(reason, message, hint),),
    )


def _read_symbol_review_unchecked(
    terminal: Any,
    symbol: str,
    *,
    expected_pair: str | None = None,
) -> SymbolReview:
    """Read and validate one exact symbol without changing the terminal."""

    symbol = str(symbol or "").strip()
    if not symbol:
        return _failed_review(
            symbol,
            "strategy_missing_broker_symbol",
            "The exact MT5 broker symbol is not configured.",
            "Set broker_symbol to the exact Market Watch name.",
        )
    if terminal is None:
        return _failed_review(
            symbol,
            "strategy_broker_review_required",
            "MT5 symbol facts have not been read on an explicit attach.",
            "Open Setup, select the existing terminal, and confirm its identity.",
        )
    try:
        info = terminal.symbol_info(symbol)
    except Exception as exc:
        reason = str(getattr(exc, "reason", "") or "mt5_symbol_info_failed")
        if reason == "mt5_symbol_spec_incomplete":
            reported_detail = str(getattr(exc, "detail", "") or "")
            known_fields = {
                "point", "trade_contract_size", "volume_min", "volume_max", "volume_step"
            }
            missing = [
                name for name in reported_detail.split(",") if name in known_fields
            ]
            return _failed_review(
                symbol,
                "strategy_broker_spec_invalid",
                "MT5 omitted required numeric symbol contract metadata.",
                "Missing fields: " + (",".join(missing) or "required contract/volume fields")
                + ". AXIOM will not default them to zero.",
            )
        return _failed_review(
            symbol,
            "strategy_broker_symbol_unavailable",
            f"MT5 could not provide symbol_info for {symbol}.",
            f"Review the exact Market Watch name and terminal connection ({reason}).",
        )
    if info is None:
        return _failed_review(
            symbol,
            "strategy_broker_symbol_unavailable",
            f"MT5 did not report {symbol}.",
            "Use the exact symbol shown in Market Watch; AXIOM will not guess a suffix.",
        )

    blockers: list[dict[str, str]] = []
    raw_keys = _raw_keys(info)
    cfd = _is_cfd(info)
    precious_metals = _is_precious_metals(info)
    cfd_candidate = bool(cfd or precious_metals)
    cfd_review = cfd_candidate
    common_required = (
        ("name", ("name",)),
        ("digits", ("digits",)),
        ("point", ("point",)),
        ("trade_contract_size", ("trade_contract_size", "contract_size")),
        ("volume_min", ("volume_min", "volume_min_lots")),
        ("volume_max", ("volume_max", "volume_max_lots")),
        ("volume_step", ("volume_step", "volume_step_lots")),
        ("trade_mode", ("trade_mode",)),
        ("filling_mode", ("filling_mode", "filling_mask", "filling", "filling_mode_name")),
        ("trade_stops_level", ("trade_stops_level", "stops_level")),
        ("trade_freeze_level", ("trade_freeze_level", "freeze_level")),
    )
    cfd_required = (
        ("calculation", ("calculation", "trade_calc_mode")),
        ("sector", ("sector_name", "sector", "category", "category_name")),
        ("tick_size", ("trade_tick_size", "tick_size")),
        ("tick_value", ("trade_tick_value", "tick_value")),
        ("execution", ("trade_exemode", "execution")),
    )
    if cfd_review:
        required_fields = common_required + cfd_required
    else:
        required_fields = common_required + (
            ("currency_base", ("currency_base",)),
            ("currency_profit", ("currency_profit",)),
        )
    if raw_keys:
        missing_fields = [
            canonical
            for canonical, aliases in required_fields
            if (
                not _has_reported_value(info, *aliases)
                if cfd_review
                else not any(name in raw_keys for name in aliases)
            )
        ]
    elif cfd_review:
        missing_fields = [
            canonical
            for canonical, aliases in cfd_required
            if not _has_reported_value(info, *aliases)
        ]
    else:
        # Preserve compatibility with hand-built typed FX info objects.
        missing_fields = []
    if missing_fields:
        blockers.append(
            _blocker(
                "strategy_broker_spec_invalid",
                "MT5 omitted required symbol contract metadata.",
                "Missing fields: " + ",".join(missing_fields) + ". AXIOM will not default them to zero.",
            )
        )
    if raw_keys and "name" not in raw_keys:
        blockers.append(
            _blocker(
                "strategy_broker_symbol_mismatch",
                "MT5 did not report the symbol name explicitly.",
                "The exact broker symbol must be reported; AXIOM will not assume it from the request.",
            )
        )
    if str(getattr(info, "name", "") or "") != symbol:
        blockers.append(
            _blocker(
                "strategy_broker_symbol_mismatch",
                "MT5 returned a different symbol name.",
                "The exact broker symbol must match; no fuzzy match is allowed.",
            )
        )

    pair = ""
    calculation_reported = _has_cfd_field(info, "trade_calc_mode", "calculation")
    calculation_name = cfd_calculation_name(info)
    # The legacy starter fixture has no calculation field and remains an FX
    # compatibility case.  Once MT5 explicitly says a non-CFD mode for the
    # selected XAUUSD CFD review, however, do not silently build an FX spec.
    unsupported_calculation = bool(
        calculation_reported
        and calculation_name not in _CFD_CALCULATIONS | _FX_CALCULATIONS
    )
    classification_conflict = bool(
        unsupported_calculation or (cfd_candidate and not cfd)
    )
    if classification_conflict:
        blockers.append(
            _blocker(
                "strategy_cfd_classification_required",
                f"The selected symbol {symbol} has an explicit unsupported or conflicting calculation mode.",
                "Review the broker calculation mode; AXIOM supports only reviewed FX or Precious Metals CFD identities and will not substitute an FX specification.",
            )
        )
    if cfd_review:
        if not _is_precious_metals(info):
            blockers.append(
                _blocker(
                    "strategy_cfd_sector_unsupported",
                    "The CFD review is limited to an explicitly reported Precious Metals sector.",
                    "Review the broker sector/category; AXIOM will not infer Precious Metals from XAUUSD.",
                )
            )
        if expected_pair is not None and _expected_symbol(expected_pair) != _expected_symbol(symbol):
            blockers.append(
                _blocker(
                    "strategy_instrument_mismatch",
                    f"The exact CFD symbol {symbol} does not match the starter selection {expected_pair}.",
                    "Do not substitute another instrument or an FX specification.",
                )
            )
    else:
        pair, pair_error = _derived_pair(info)
        if pair_error:
            blockers.append(
                _blocker(
                    pair_error,
                    "MT5 did not report usable currency legs for this symbol.",
                    "Review the broker's currency_base and currency_profit metadata.",
                )
            )
        if expected_pair is not None and pair and pair != str(expected_pair).upper():
            blockers.append(
                _blocker(
                    "strategy_instrument_mismatch",
                    f"The broker reports {pair}, not the starter's expected {expected_pair}.",
                    "Do not substitute another instrument; review the selected XAUUSD symbol.",
                )
            )
        if _is_precious_metals(info):
            blockers.append(
                _blocker(
                    "strategy_cfd_classification_required",
                    "Precious Metals metadata requires an explicit CFD calculation mode.",
                    "Review the broker calculation mode; AXIOM will not treat this as FX.",
                )
            )

    spec: CurrencyPairSpec | None = None
    if not classification_conflict:
        try:
            spec = broker_spec_from_info(info, symbol, pair=pair or None)
            validation = spec.validate()
            if not validation.valid:
                blockers.append(
                    _blocker(
                        "strategy_broker_spec_invalid",
                        "MT5 contract or volume metadata is incomplete or invalid.",
                        "Review the reported point, precision, contract size and volume rules; no order can be sent.",
                    )
                )
            try:
                check = cross_check(spec, info)
                if check.errors:
                    blockers.append(
                        _blocker(
                            "mt5_symbol_spec_mismatch",
                            "The broker-derived specification failed its exact cross-check.",
                            ",".join(check.errors),
                        )
                    )
            except Exception as exc:
                blockers.append(
                    _blocker(
                        "mt5_symbol_spec_mismatch",
                        "MT5 contract metadata could not be cross-checked.",
                        str(getattr(exc, "reason", "") or type(exc).__name__),
                    )
                )
        except Exception as exc:
            blockers.append(
                _blocker(
                    "strategy_broker_spec_invalid",
                    "MT5 contract metadata could not be used.",
                    str(getattr(exc, "reason", "") or type(exc).__name__),
                )
            )

    if not bool(getattr(info, "tradable", False)):
        blockers.append(
            _blocker(
                "mt5_symbol_not_tradable",
                "MT5 does not report this symbol as fully tradable.",
                "Enable or select a tradable symbol in MT5 before retrying Setup.",
            )
        )
    try:
        filling_for(info)
    except Exception as exc:
        blockers.append(
            _blocker(
                str(getattr(exc, "reason", "") or "mt5_filling_mode_unknown"),
                "MT5 did not report a supported filling mode.",
                "Review the broker's filling_mode metadata; AXIOM will not guess one.",
            )
        )
    if cfd_review and _has_cfd_field(info, "trade_exemode", "execution"):
        execution_name = _execution_fact(getattr(info, "execution", None))
        if execution_name not in {"Request", "Instant", "Market", "Exchange"}:
            blockers.append(
                _blocker(
                    "strategy_broker_spec_invalid",
                    "MT5 did not report a supported execution mode.",
                    "Review the broker's trade_exemode/execution metadata; no order can be sent.",
                )
            )
    if int(getattr(info, "stops_level", 0) or 0) < 0 or int(getattr(info, "freeze_level", 0) or 0) < 0:
        blockers.append(
            _blocker(
                "strategy_broker_stop_metadata_invalid",
                "MT5 reported a negative stop or freeze level.",
                "Review the broker symbol metadata before execution.",
            )
        )
    if int(getattr(info, "spread", 0) or 0) < 0:
        blockers.append(
            _blocker(
                "strategy_broker_spread_invalid",
                "MT5 reported a negative current spread.",
                "Review the current symbol snapshot; it is not a future cost guarantee.",
            )
        )
    bid = getattr(info, "bid", None)
    ask = getattr(info, "ask", None)
    if bid is not None and ask is not None:
        try:
            if Decimal(str(bid)) <= 0 or Decimal(str(ask)) <= 0 or Decimal(str(ask)) < Decimal(str(bid)):
                blockers.append(
                    _blocker(
                        "strategy_broker_quote_snapshot_invalid",
                        "MT5 reported an invalid current bid/ask snapshot.",
                        "Re-read the symbol and current quote; AXIOM will not use this snapshot for execution.",
                    )
                )
        except Exception:
            blockers.append(
                _blocker(
                    "strategy_broker_quote_snapshot_invalid",
                    "MT5 reported an unreadable current bid/ask snapshot.",
                    "Re-read the symbol and current quote before execution.",
                )
            )

    # Preserve order but remove duplicate reasons from independent checks.
    unique = tuple({item["reason"]: item for item in blockers}.values())
    return SymbolReview(
        symbol=symbol,
        pair=pair,
        spec=spec,
        facts=_facts(info),
        blockers=unique,
        costs=COST_CAVEATS,
        unconfirmed=_unconfirmed(info, cfd=cfd_review),
        instrument_type=(
            "UNCONFIRMED" if classification_conflict else "CFD" if cfd else "FX"
        ),
        instrument_id=symbol if cfd or classification_conflict else "",
    )


def read_symbol_review(
    terminal: Any,
    symbol: str,
    *,
    expected_pair: str | None = None,
) -> SymbolReview:
    """Return a safe review or blocker, never an unhandled broker-data error."""

    try:
        return _read_symbol_review_unchecked(
            terminal,
            symbol,
            expected_pair=expected_pair,
        )
    except Exception as exc:
        return _failed_review(
            str(symbol or ""),
            "strategy_broker_metadata_invalid",
            "MT5 symbol metadata could not be validated.",
            f"Review the exact XAUUSD symbol and reconnect the explicit attach ({type(exc).__name__}).",
        )


__all__ = [
    "COST_CAVEATS",
    "SymbolReview",
    "broker_spec_from_info",
    "read_symbol_review",
]
