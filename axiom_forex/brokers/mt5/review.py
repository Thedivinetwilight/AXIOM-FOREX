"""Read-only MT5 symbol review for the starter strategy.

This module never selects a symbol in Market Watch and never submits an order.
It reads ``symbol_info`` from an already-connected terminal, validates the
broker-reported contract and volume fields, and builds a specification that the
existing adapter can cross-check immediately before execution.

MT5 does not reliably provide every future cost.  The review therefore keeps
contract facts separate from operator-chosen risk and cost allowances.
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
from .terminal import MT5SymbolInfo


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


def _contract_payload(info: MT5SymbolInfo) -> dict[str, Any]:
    """Contract fields used for a stable, non-secret specification version."""

    return {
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
        # terms.  They are deliberately excluded from the specification hash;
        # their changing values are covered by the cost caveats instead.
    }


def _facts(info: MT5SymbolInfo) -> dict[str, Any]:
    facts = _plain(info.audit_view())
    reported = set(getattr(info, "raw_keys", ()) or ())

    def has(name: str) -> bool:
        return not reported or name in reported

    spread = info.spread if has("spread") else None
    stops = info.stops_level if has("trade_stops_level") else None
    freeze = info.freeze_level if has("trade_freeze_level") else None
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
        }
    )
    if reported:
        # The terminal uses zero/empty defaults for some absent raw fields.
        # Never turn those defaults into facts in the operator review.
        display_fields = {
            "name": ("symbol",),
            "digits": ("digits",),
            "point": ("point",),
            "trade_contract_size": ("trade_contract_size", "contract_size"),
            "volume_min": ("volume_min", "volume_min_lots"),
            "volume_max": ("volume_max", "volume_max_lots"),
            "volume_step": ("volume_step", "volume_step_lots"),
            "currency_base": ("currency_base",),
            "currency_profit": ("currency_profit",),
            "currency_margin": ("currency_margin",),
            "trade_mode": ("trade_mode", "trade_mode_name"),
            "filling_mode": ("filling_mask", "filling_mode"),
            "spread": ("spread_points",),
            "trade_stops_level": (
                "stops_level", "minimum_stop_distance_points",
                "minimum_stop_distance_price",
            ),
            "trade_freeze_level": ("freeze_level",),
        }
        for raw_name, display_names in display_fields.items():
            if raw_name not in reported:
                for display_name in display_names:
                    facts[display_name] = None
    return facts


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
    """Build an order specification exclusively from MT5-reported fields.

    Pip size, margin multiplier, correlation group and calendar metadata are not
    reliably supplied by ``symbol_info`` and are not used by this starter.  They
    remain explicitly unavailable in broker-reported mode.  The adapter still
    performs its normal exact contract cross-check before an order.
    """

    derived_pair, pair_error = _derived_pair(info)
    selected_pair = derived_pair if pair is None else str(pair or "")
    if pair is not None and pair_error:
        selected_pair = str(pair or "")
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
        return {
            "symbol": self.symbol,
            "pair": self.pair,
            "status": "REVIEWED" if self.valid else "BLOCKED",
            "spec_version": self.spec_version,
            "facts": _plain(dict(self.facts)),
            "blockers": [dict(item) for item in self.blockers],
            "costs": [dict(item) for item in self.costs],
        }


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
    raw_keys = tuple(getattr(info, "raw_keys", ()) or ())
    if raw_keys:
        required_fields = (
            "name", "digits", "point", "trade_contract_size", "volume_min",
            "volume_max", "volume_step", "currency_base", "currency_profit",
            "trade_mode", "filling_mode", "trade_stops_level", "trade_freeze_level",
        )
        missing_fields = [name for name in required_fields if name not in raw_keys]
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

    spec: CurrencyPairSpec | None = None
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
