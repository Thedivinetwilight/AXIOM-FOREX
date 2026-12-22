"""Read-only bid/ask values returned by the selected MT5 terminal."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from types import MappingProxyType
from typing import Any, Mapping

from .contracts import OrderSide
from .validation import ValidationResult, as_utc, instrument_identity, is_multiple_of_step, parse_decimal

NumericLike = Decimal | int | float | str | None


@dataclass(frozen=True)
class ForexQuote:
    """One timestamped, executable bid/ask quote; no locally derived side."""

    pair: str
    timestamp: datetime
    bid: NumericLike
    ask: NumericLike
    source: str
    quote_id: str = ""
    received_at: datetime | None = None
    bid_size: NumericLike = None
    ask_size: NumericLike = None
    metadata: Mapping[str, str] = field(default_factory=dict)
    instrument_type: str = "FX"
    instrument_id: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))

    @property
    def is_cfd(self) -> bool:
        return str(self.instrument_type or "").strip().upper() == "CFD"

    @property
    def canonical_pair(self) -> str | None:
        if self.is_cfd:
            return None
        identity, error = instrument_identity(
            self.pair,
            instrument_type=self.instrument_type,
            instrument_id=self.instrument_id,
        )
        return identity if not error and str(self.instrument_type or "FX").strip().upper() == "FX" else None

    @property
    def instrument_key(self) -> str:
        if self.is_cfd:
            return self.instrument_id or str(self.pair or "")
        return self.canonical_pair or str(self.pair or "")

    @property
    def is_complete(self) -> bool:
        return self.bid is not None and self.ask is not None

    def prices(self) -> tuple[Decimal, Decimal]:
        bid, bid_error = parse_decimal(self.bid, "bid")
        ask, ask_error = parse_decimal(self.ask, "ask")
        if bid_error or ask_error or bid is None or ask is None or bid <= 0 or ask <= 0 or ask < bid:
            raise ValueError("invalid_bid_ask_quote")
        return bid, ask

    @property
    def spread(self) -> Decimal:
        bid, ask = self.prices()
        return ask - bid

    @property
    def mid(self) -> Decimal:
        """Read-only midpoint. It is never used as an executable order price."""

        bid, ask = self.prices()
        return (bid + ask) / Decimal(2)

    def spread_pips(self, spec: Any) -> Decimal:
        pip_size = getattr(spec, "pip_size_decimal", None)
        if not callable(pip_size):
            raise ValueError("spec_pip_size_unavailable")
        value = pip_size()
        if value is None:
            raise ValueError("spec_pip_size_unavailable")
        return self.spread / value

    def executable_price(self, side: OrderSide | str) -> Decimal:
        bid, ask = self.prices()
        value = side.value if isinstance(side, OrderSide) else str(side).upper()
        if value == OrderSide.BUY.value:
            return ask
        if value == OrderSide.SELL.value:
            return bid
        raise ValueError("invalid_order_side")

    def validate(self, spec: Any | None = None) -> ValidationResult:
        errors: list[str] = []
        identity, identity_error = instrument_identity(
            self.pair,
            instrument_type=self.instrument_type,
            instrument_id=self.instrument_id,
        )
        if identity_error:
            errors.append(identity_error)
        if spec is not None:
            spec_identity, spec_error = instrument_identity(
                getattr(spec, "pair", ""),
                instrument_type=getattr(spec, "instrument_type", "FX"),
                instrument_id=getattr(spec, "instrument_id", ""),
            )
            if spec_error or identity != spec_identity or self.is_cfd != bool(getattr(spec, "is_cfd", False)):
                errors.append("instrument_mismatch" if self.is_cfd or getattr(spec, "is_cfd", False) else "pair_mismatch")
        _, timestamp_error = as_utc(self.timestamp, "quote_timestamp")
        if timestamp_error:
            errors.append(timestamp_error)
        if self.received_at is not None:
            _, received_error = as_utc(self.received_at, "received_at")
            if received_error:
                errors.append(received_error)
        if not isinstance(self.source, str) or not self.source.strip():
            errors.append("missing_quote_source")
        if not self.is_complete:
            if self.bid is None:
                errors.append("missing_bid")
            if self.ask is None:
                errors.append("missing_ask")
        bid, bid_error = parse_decimal(self.bid, "bid")
        ask, ask_error = parse_decimal(self.ask, "ask")
        if bid_error:
            errors.append(bid_error)
        if ask_error:
            errors.append(ask_error)
        if bid is not None and ask is not None:
            if bid <= 0:
                errors.append("non_positive_bid")
            if ask <= 0:
                errors.append("non_positive_ask")
            if ask < bid:
                errors.append("crossed_quote")
            for name, price in (("bid", bid), ("ask", ask)):
                if spec is not None:
                    checker = getattr(spec, "validate_price", None)
                    if callable(checker):
                        errors.extend(checker(price).errors)
        for name in ("bid_size", "ask_size"):
            value = getattr(self, name)
            if value is not None:
                parsed, parsed_error = parse_decimal(value, name)
                if parsed_error or parsed is None or parsed < 0:
                    errors.append(parsed_error or f"invalid_{name}")
        if any(not isinstance(key, str) or not isinstance(value, str) for key, value in self.metadata.items()):
            errors.append("invalid_metadata")
        return ValidationResult.fail(*errors) if errors else ValidationResult.ok()

    def audit_view(self) -> dict[str, Any]:
        payload = {
            "pair": self.canonical_pair,
            "timestamp": self.timestamp,
            "bid": self.bid,
            "ask": self.ask,
            "source": self.source,
            "quote_id": self.quote_id,
            "received_at": self.received_at,
            "bid_size": self.bid_size,
            "ask_size": self.ask_size,
        }
        if self.is_cfd:
            payload.update(
                {
                    "instrument_type": "CFD",
                    "instrument_id": self.instrument_id,
                    "instrument_key": self.instrument_key,
                }
            )
        return payload


@dataclass(frozen=True)
class QuoteSideBar:
    open: NumericLike
    high: NumericLike
    low: NumericLike
    close: NumericLike

    def parsed(self) -> tuple[dict[str, Decimal] | None, ValidationResult]:
        values: dict[str, Decimal] = {}
        errors: list[str] = []
        for name in ("open", "high", "low", "close"):
            value, error = parse_decimal(getattr(self, name), name)
            if error or value is None:
                errors.append(error or f"missing_{name}")
            else:
                values[name] = value
        if len(values) == 4:
            if any(value <= 0 for value in values.values()):
                errors.append("non_positive_price")
            if values["high"] < max(values["open"], values["close"]):
                errors.append("high_below_open_or_close")
            if values["low"] > min(values["open"], values["close"]):
                errors.append("low_above_open_or_close")
            if values["high"] < values["low"]:
                errors.append("high_below_low")
        return (None, ValidationResult.fail(*errors)) if errors else (values, ValidationResult.ok())


@dataclass(frozen=True)
class ForexQuoteBar:
    """A completed broker-tick aggregate with separate bid and ask OHLC."""

    pair: str
    timeframe: str
    timestamp: datetime
    duration_seconds: int
    bid: QuoteSideBar
    ask: QuoteSideBar
    source: str
    quote_count: int
    last_quote_at: datetime
    complete: bool
    volume: NumericLike = None
    volume_kind: str | None = None
    instrument_type: str = "FX"
    instrument_id: str = ""

    @property
    def is_cfd(self) -> bool:
        return str(self.instrument_type or "").strip().upper() == "CFD"

    @property
    def canonical_pair(self) -> str | None:
        if self.is_cfd:
            return None
        identity, error = instrument_identity(
            self.pair,
            instrument_type=self.instrument_type,
            instrument_id=self.instrument_id,
        )
        return identity if not error and str(self.instrument_type or "FX").strip().upper() == "FX" else None

    @property
    def instrument_key(self) -> str:
        if self.is_cfd:
            return self.instrument_id or str(self.pair or "")
        return self.canonical_pair or str(self.pair or "")

    @property
    def end_at(self) -> datetime:
        timestamp, error = as_utc(self.timestamp, "bar_timestamp")
        if error or timestamp is None:
            raise ValueError(error or "invalid_bar_timestamp")
        return timestamp + timedelta(seconds=int(self.duration_seconds))

    def executable_price(self, side: OrderSide | str, *, point: str = "close") -> Decimal:
        if point not in {"open", "high", "low", "close"}:
            raise ValueError("invalid_bar_point")
        value = side.value if isinstance(side, OrderSide) else str(side).upper()
        series = self.ask if value == OrderSide.BUY.value else self.bid if value == OrderSide.SELL.value else None
        if series is None:
            raise ValueError("invalid_order_side")
        parsed, result = series.parsed()
        if not result.valid or parsed is None:
            raise ValueError(result.reason)
        return parsed[point]

    @property
    def mid_close(self) -> Decimal:
        bid, bid_result = self.bid.parsed()
        ask, ask_result = self.ask.parsed()
        if not bid_result.valid or not ask_result.valid or bid is None or ask is None:
            raise ValueError("invalid_bid_ask_bar")
        return (bid["close"] + ask["close"]) / Decimal(2)

    def validate(self, spec: Any | None = None) -> ValidationResult:
        errors: list[str] = []
        identity, identity_error = instrument_identity(
            self.pair,
            instrument_type=self.instrument_type,
            instrument_id=self.instrument_id,
        )
        if identity_error:
            errors.append(identity_error)
        if spec is not None:
            spec_identity, spec_error = instrument_identity(
                getattr(spec, "pair", ""),
                instrument_type=getattr(spec, "instrument_type", "FX"),
                instrument_id=getattr(spec, "instrument_id", ""),
            )
            if spec_error or identity != spec_identity or self.is_cfd != bool(getattr(spec, "is_cfd", False)):
                errors.append("instrument_mismatch" if self.is_cfd or getattr(spec, "is_cfd", False) else "pair_mismatch")
        timestamp, time_error = as_utc(self.timestamp, "bar_timestamp")
        last_quote_at, final_error = as_utc(self.last_quote_at, "last_quote_at")
        if time_error or timestamp is None:
            errors.append(time_error or "invalid_bar_timestamp")
        if final_error or last_quote_at is None:
            errors.append(final_error or "invalid_last_quote_at")
        if not isinstance(self.timeframe, str) or not self.timeframe.strip():
            errors.append("missing_timeframe")
        if not isinstance(self.source, str) or not self.source.strip():
            errors.append("missing_bar_source")
        if not isinstance(self.duration_seconds, int) or isinstance(self.duration_seconds, bool):
            errors.append("invalid_duration_type")
        elif self.duration_seconds <= 0:
            errors.append("invalid_duration")
        if not isinstance(self.complete, bool) or not self.complete:
            errors.append("incomplete_bar")
        if not isinstance(self.quote_count, int) or isinstance(self.quote_count, bool) or self.quote_count <= 0:
            errors.append("invalid_quote_count")
        if timestamp is not None and last_quote_at is not None and isinstance(self.duration_seconds, int) and self.duration_seconds > 0:
            end = timestamp + timedelta(seconds=self.duration_seconds)
            if last_quote_at < timestamp or last_quote_at >= end:
                errors.append("last_quote_outside_bar")
        if self.volume is not None:
            volume, volume_error = parse_decimal(self.volume, "volume")
            if volume_error or volume is None or volume < 0:
                errors.append(volume_error or "invalid_volume")
            if not isinstance(self.volume_kind, str) or not self.volume_kind.strip():
                errors.append("missing_volume_kind")
        elif self.volume_kind is not None:
            errors.append("volume_kind_without_volume")
        bid, bid_result = self.bid.parsed()
        ask, ask_result = self.ask.parsed()
        errors.extend(bid_result.errors)
        errors.extend(ask_result.errors)
        if bid is not None and ask is not None:
            for point in ("open", "high", "low", "close"):
                if bid[point] > ask[point]:
                    errors.append(f"crossed_{point}")
                if spec is not None and not is_multiple_of_step(bid[point], spec.price_tick_size_decimal()):
                    errors.append(f"bid_{point}_not_tick_aligned")
                if spec is not None and not is_multiple_of_step(ask[point], spec.price_tick_size_decimal()):
                    errors.append(f"ask_{point}_not_tick_aligned")
        return ValidationResult.fail(*errors) if errors else ValidationResult.ok()


__all__ = ["ForexQuote", "ForexQuoteBar", "QuoteSideBar"]
