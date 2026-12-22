"""Fail-closed broker-clock evidence and conversion primitives.

MT5 live ticks and deal/order history lack a documented UTC basis. Neither an
epoch-shaped value nor an advancing tick proves UTC. ``BrokerClock.measure``
therefore refuses without an independent, documented-UTC record matched to the
same quote. The production terminal currently has no such matcher, so LIVE
quote-dependent execution stays blocked. The documented copy-rate/copy-tick
APIs are UTC and should be consumed as UTC directly, not shifted using a guess.

Offset conversion utilities below are for already independently verified data;
they do not establish the validity of an offset or a DST rule.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

TIME_BASIS_UTC_MEASURED = "UTC_MEASURED"
TIME_BASIS_UNCONFIRMED = "UNCONFIRMED"
STATE_MEASURED = "MEASURED"
STATE_CHANGED = "CHANGED"
STATE_UNMEASURED = "UNMEASURED"
REASON_UNMEASURED = "offset_unmeasured"
REASON_CHANGED = "offset_changed"
MAX_RESIDUAL_SECONDS = 90.0
MAX_MEASUREMENT_AGE = timedelta(minutes=30)
REFRESH_AFTER = timedelta(minutes=10)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def broker_stamp(value: Any) -> float | None:
    if isinstance(value, (bool, str, bytes, datetime)) or value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if result > 0 and result == result and abs(result) != float("inf") else None


def evaluate_stamp(stamp: float, now: datetime) -> tuple[int, float, str]:
    """Pure quarter-hour arithmetic; not evidence that ``stamp`` is UTC."""
    difference = stamp - now.timestamp()
    offset = round(difference / 900) * 900
    residual = difference - offset
    if offset < -12 * 3600 or offset > 14 * 3600:
        return int(offset), residual, "offset_out_of_range"
    if abs(residual) > MAX_RESIDUAL_SECONDS:
        return int(offset), residual, "residual_too_large"
    return int(offset), residual, ""


def quote_age(now: datetime, quote_time: datetime, residual_seconds: float) -> float:
    if now.tzinfo is None or quote_time.tzinfo is None:
        raise ValueError("quote_time_basis_unconfirmed")
    return (now.astimezone(timezone.utc) - quote_time.astimezone(timezone.utc)).total_seconds() + max(0.0, residual_seconds)


def format_offset(seconds: int) -> str:
    sign = "-" if seconds < 0 else "+"
    minutes = abs(seconds) // 60
    return f"UTC{sign}{minutes // 60:02d}:{minutes % 60:02d}"


@dataclass(frozen=True)
class OffsetMeasurement:
    offset_seconds: int
    residual_seconds: float
    measured_at: datetime
    symbol: str = ""

    @property
    def tick_age_seconds(self) -> float:
        return max(0.0, -self.residual_seconds)

    def to_utc(self, stamp: Any) -> datetime | None:
        value = broker_stamp(stamp)
        if value is None:
            return None
        try:
            return datetime.fromtimestamp(value - self.offset_seconds, timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None

    def to_broker_epoch(self, moment: datetime) -> float:
        return moment.timestamp() + self.offset_seconds

    def to_broker(self, moment: datetime) -> datetime:
        return datetime.fromtimestamp(self.to_broker_epoch(moment), timezone.utc)

    def evidence(self) -> dict[str, Any]:
        return {
            "time_basis": TIME_BASIS_UTC_MEASURED,
            "broker_offset_seconds": self.offset_seconds,
            "offset_residual_seconds": round(self.residual_seconds, 3),
            "offset_measured_at": self.measured_at.isoformat(timespec="seconds"),
        }


@dataclass(frozen=True)
class ClockStatus:
    state: str
    reason: str = ""
    detail: str = ""
    measurement: OffsetMeasurement | None = None
    previous_offset_seconds: int | None = None
    checked_at: datetime | None = None

    @property
    def measured(self) -> bool:
        return self.state in {STATE_MEASURED, STATE_CHANGED}

    @property
    def entry_blocker(self) -> str:
        return "" if self.state == STATE_MEASURED else self.reason or REASON_UNMEASURED

    def view(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "reason": self.reason,
            "detail": self.detail,
            "offset_seconds": self.measurement.offset_seconds if self.measurement else None,
            "offset": format_offset(self.measurement.offset_seconds) if self.measurement else "",
            "residual_seconds": self.measurement.residual_seconds if self.measurement else None,
            "tick_age_seconds": self.measurement.tick_age_seconds if self.measurement else None,
            "measured_at": self.measurement.measured_at.isoformat() if self.measurement else "",
            "symbol": self.measurement.symbol if self.measurement else "",
            "previous_offset": format_offset(self.previous_offset_seconds) if self.previous_offset_seconds is not None else "",
            "entries_allowed": not self.entry_blocker,
        }


class BrokerClock:
    """A clock state holder which refuses tick-only offset guesses."""

    def __init__(self, *, now: Callable[[], datetime] | None = None, **_ignored: Any) -> None:
        self._now = now or utc_now
        self._measurement: OffsetMeasurement | None = None
        self._session_offset: int | None = None
        self._problem = "independent_utc_crosscheck_unavailable"

    @property
    def last_measurement(self) -> OffsetMeasurement | None:
        return self._measurement

    def status(self) -> ClockStatus:
        now = self._now()
        item = self._measurement
        if item is None:
            return ClockStatus(STATE_UNMEASURED, REASON_UNMEASURED, self._problem, checked_at=now)
        age = now - item.measured_at
        if age < timedelta(0) or age > MAX_MEASUREMENT_AGE:
            return ClockStatus(STATE_UNMEASURED, REASON_UNMEASURED, "measurement_expired", item, self._session_offset, now)
        if self._session_offset is not None and item.offset_seconds != self._session_offset:
            return ClockStatus(STATE_CHANGED, REASON_CHANGED, "offset_changed", item, self._session_offset, now)
        return ClockStatus(STATE_MEASURED, "", "", item, self._session_offset, now)

    def current(self) -> OffsetMeasurement | None:
        status = self.status()
        return status.measurement if status.state == STATE_MEASURED else None

    def due(self) -> bool:
        status = self.status()
        return status.measurement is None or self._now() - status.measurement.measured_at >= REFRESH_AFTER

    def measure(self, read_stamp: Any = None, *, symbol: str, baseline: bool = False,
                utc_crosscheck: Callable[[], tuple[float | None, float | None, bool]] | None = None) -> ClockStatus:
        """Require an exact match with an independently documented UTC record.

        ``read_stamp`` is deliberately ignored. Without ``utc_crosscheck`` the
        result remains unmeasured. The cross-check contract is a matched server
        stamp, UTC stamp from a documented UTC copy API, and a boolean exact
        quote identity established by the integrating caller.
        """
        del read_stamp
        problem = "independent_utc_crosscheck_unavailable"
        measurement = None
        if utc_crosscheck is not None:
            try:
                server_stamp, utc_stamp, matched = utc_crosscheck()
                server, reference = broker_stamp(server_stamp), broker_stamp(utc_stamp)
                now = self._now()
                if not matched:
                    problem = "utc_crosscheck_unmatched"
                elif server is None or reference is None:
                    problem = "utc_crosscheck_timestamp_invalid"
                elif abs(now.timestamp() - reference) > MAX_RESIDUAL_SECONDS:
                    problem = "utc_crosscheck_stale"
                else:
                    offset = round((server - reference) / 900) * 900
                    residual = server - reference - offset
                    if abs(residual) > MAX_RESIDUAL_SECONDS:
                        problem = "residual_too_large"
                    else:
                        measurement = OffsetMeasurement(int(offset), residual, now, symbol)
                        problem = ""
            except Exception as exc:
                problem = f"utc_crosscheck_failed:{type(exc).__name__}"
        self._problem = problem
        if measurement is not None:
            self._measurement = measurement
            if baseline or self._session_offset is None:
                self._session_offset = measurement.offset_seconds
        elif baseline:
            self._measurement = None
            self._session_offset = None
        return self.status()

    def accept_change(self) -> ClockStatus:
        current = self.current()
        if current is not None:
            self._session_offset = current.offset_seconds
        return self.status()


__all__ = ["BrokerClock", "ClockStatus", "OffsetMeasurement", "STATE_MEASURED", "STATE_CHANGED", "STATE_UNMEASURED", "REASON_UNMEASURED", "REASON_CHANGED", "TIME_BASIS_UTC_MEASURED", "TIME_BASIS_UNCONFIRMED", "MAX_RESIDUAL_SECONDS", "MAX_MEASUREMENT_AGE", "REFRESH_AFTER", "broker_stamp", "evaluate_stamp", "quote_age", "format_offset", "utc_now"]
