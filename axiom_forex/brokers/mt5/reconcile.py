"""Broker history, reconciliation, and restart recovery.

Two questions, both answered from broker evidence and never from assumption:

1. *What does the broker hold?* -- open positions and deal history, mapped onto
   AXIOM's ledger so a mismatch is visible instead of being averaged away.
2. *What happened to an order whose outcome we never learned?* -- an
   ``UNRESOLVED`` record is reconciled against order and deal history.  It is
   marked resolved only when the evidence covers the window in which the order
   was sent; otherwise it stays unresolved and keeps blocking new orders.

No function here submits, modifies, or cancels anything.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Iterable, Mapping, Sequence

from .orders import POSITION_TYPE_BUY, MT5Position, broker_comment
from .terminal import (
    TIME_BASIS_UNCONFIRMED,
    TIME_BASIS_UTC,
    _module_timestamp_basis,
    _resolve_timestamp_basis,
    MT5Error,
    MT5Terminal,
    _decimal,
    _field,
    _sequence,
    _utc,
)

DEAL_ENTRY_IN = 0
DEAL_ENTRY_OUT = 1
DEAL_ENTRY_INOUT = 2
DEAL_ENTRY_OUT_BY = 3

ORDER_STATE_PLACED = 1
ORDER_STATE_CANCELED = 2
ORDER_STATE_PARTIAL = 3
ORDER_STATE_FILLED = 4
ORDER_STATE_REJECTED = 5
ORDER_STATE_EXPIRED = 6

#: Durable states that mean "nothing further can happen to this request".
MT5_FINAL_STATES = frozenset({"FILLED", "REJECTED", "CANCELLED", "RESOLVED_NOT_PLACED", "REFUSED"})
#: Durable states in which another order must not be sent.
MT5_BLOCKING_STATES = frozenset({"SUBMITTING", "ACCEPTED", "PARTIAL", "UNRESOLVED"})

#: How far before the submit instant the recovery window opens.  Broker clocks
#: and our own can differ by seconds; five minutes is generous and cheap.
RECOVERY_WINDOW_PAD = timedelta(minutes=5)


class MT5ReconciliationError(MT5Error):
    """History or positions could not be read; nothing may be concluded."""


def _history_int(value: Any, default: int = 0, *, strict: bool = False) -> int:
    """Parse a broker integer without leaking malformed-row exceptions."""

    try:
        return int(default if value is None else value)
    except (TypeError, ValueError, OverflowError) as exc:
        if strict:
            raise MT5ReconciliationError("mt5_history_invalid") from exc
        return default


@dataclass(frozen=True)
class MT5Deal:
    ticket: int
    order: int
    position_id: int
    symbol: str
    side: str
    entry: int
    volume: Decimal
    price: Decimal
    profit: Decimal | None
    swap: Decimal | None
    commission: Decimal | None
    magic: int
    comment: str
    time: datetime | None
    time_basis: str = TIME_BASIS_UNCONFIRMED

    @property
    def entry_name(self) -> str:
        return {
            DEAL_ENTRY_IN: "IN",
            DEAL_ENTRY_OUT: "OUT",
            DEAL_ENTRY_INOUT: "INOUT",
            DEAL_ENTRY_OUT_BY: "OUT_BY",
        }.get(self.entry, f"UNKNOWN_{self.entry}")

    def audit_view(self) -> dict[str, Any]:
        return {
            "ticket": self.ticket,
            "order": self.order,
            "position_id": self.position_id,
            "symbol": self.symbol,
            "side": self.side,
            "entry": self.entry_name,
            "volume": self.volume,
            "price": self.price,
            "profit": self.profit,
            "swap": self.swap,
            "commission": self.commission,
            "magic": self.magic,
            "comment": self.comment,
            "time": self.time,
            "time_basis": self.time_basis,
            "source": "mt5_history_deals_get",
        }


@dataclass(frozen=True)
class MT5HistoryOrder:
    ticket: int
    symbol: str
    side: str
    volume_initial: Decimal
    volume_current: Decimal
    price_open: Decimal | None
    state: int
    magic: int
    comment: str
    time_setup: datetime | None
    time_done: datetime | None
    time_basis: str = TIME_BASIS_UNCONFIRMED

    @property
    def state_name(self) -> str:
        return {
            ORDER_STATE_PLACED: "PLACED",
            ORDER_STATE_CANCELED: "CANCELED",
            ORDER_STATE_PARTIAL: "PARTIAL",
            ORDER_STATE_FILLED: "FILLED",
            ORDER_STATE_REJECTED: "REJECTED",
            ORDER_STATE_EXPIRED: "EXPIRED",
        }.get(self.state, f"UNKNOWN_{self.state}")

    def audit_view(self) -> dict[str, Any]:
        return {
            "ticket": self.ticket,
            "symbol": self.symbol,
            "side": self.side,
            "volume_initial": self.volume_initial,
            "volume_current": self.volume_current,
            "price_open": self.price_open,
            "state": self.state_name,
            "magic": self.magic,
            "comment": self.comment,
            "time_setup": self.time_setup,
            "time_done": self.time_done,
            "time_basis": self.time_basis,
            "source": "mt5_history_orders_get",
        }


def _record_time(value: Any) -> datetime | None:
    """Convert one persisted MT5/AXIOM instant without applying a local offset."""

    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            # Naive values in old local records are explicitly labelled UTC;
            # no machine-local timezone is consulted.
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return _record_time(parsed)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _utc(value)
    return None


def _time_window(
    record: Mapping[str, Any], *, now: datetime | None = None
) -> tuple[datetime, datetime]:
    """Return a bounded recovery window anchored at the original send time.

    ``updated_at`` is deliberately not a fallback: it changes after every
    recovery attempt and would make old evidence disappear from the search.
    Missing, malformed, or future send times fail closed instead of inventing a
    one-day (or broker-offset) window.
    """

    end = _record_time(now) if now is not None else datetime.now(timezone.utc)
    start = _record_time(record.get("sent_at"))
    if end is None or start is None:
        raise MT5ReconciliationError("mt5_recovery_window_invalid")
    if start > end:
        raise MT5ReconciliationError("mt5_recovery_window_future")
    return start - RECOVERY_WINDOW_PAD, end


def _strict_history_entries(raw: Any, reason: str) -> list[Any]:
    """Materialize a strict history response without treating bad shapes as empty."""

    if isinstance(raw, (str, bytes, bytearray, Mapping)):
        raise MT5ReconciliationError(reason)
    try:
        return list(raw)
    except Exception as exc:
        raise MT5ReconciliationError(reason) from exc


def _strict_history_bound(value: Any) -> datetime | None:
    """Accept an aware instant or an explicit Unix epoch for a strict window."""

    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            return None
        try:
            return value.astimezone(timezone.utc)
        except (OverflowError, ValueError):
            return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _utc(value)
    return None


def history_deals(
    terminal: MT5Terminal, *, start: datetime, end: datetime, strict: bool = False
) -> list[MT5Deal]:
    start = _strict_history_bound(start) if strict else _record_time(start)
    end = _strict_history_bound(end) if strict else _record_time(end)
    if start is None or end is None or start > end:
        raise MT5ReconciliationError("mt5_deal_history_window_invalid")
    # Strict windows use the API's documented Unix-epoch number form rather
    # than relying on the native package's conversion of aware datetimes.
    # Non-strict audit reads retain their existing datetime call shape.
    api_start = start.timestamp() if strict else start
    api_end = end.timestamp() if strict else end
    try:
        raw = terminal.module.history_deals_get(api_start, api_end)
    except Exception as exc:
        raise MT5ReconciliationError(
            "mt5_deal_history_failed", type(exc).__name__
        ) from exc
    if raw is None:
        code, text = terminal._last_error()
        raise MT5ReconciliationError("mt5_deal_history_unavailable", f"{code}:{text}")
    response_basis = _module_timestamp_basis(terminal.module)
    entries = _strict_history_entries(raw, "mt5_deal_history_invalid") if strict else _sequence(raw)
    # An empty strict result is evidence only when the response/window basis is
    # known.  Nonempty records may instead carry their own explicit UTC basis.
    if strict and not entries and response_basis != TIME_BASIS_UTC:
        raise MT5ReconciliationError("mt5_deal_time_basis_unconfirmed")
    deals: list[MT5Deal] = []
    for entry in entries:
        volume = _decimal(_field(entry, "volume"))
        price = _decimal(_field(entry, "price"))
        time_basis = _resolve_timestamp_basis(terminal.module, entry)
        if strict and time_basis != TIME_BASIS_UTC:
            raise MT5ReconciliationError("mt5_deal_time_basis_unconfirmed")
        # Non-strict history is display/reconciliation evidence only.  Do not
        # turn an unlabelled raw value into a UTC instant; strict callers have
        # already refused above and therefore cannot use it for a UTC window.
        when = _utc(_field(entry, "time")) if time_basis == TIME_BASIS_UTC else None
        if volume is None or price is None or (strict and when is None):
            if strict:
                raise MT5ReconciliationError("mt5_deal_history_invalid")
            continue
        if strict and when is not None and not (start <= when <= end):
            raise MT5ReconciliationError("mt5_deal_history_window_invalid")
        deals.append(
            MT5Deal(
                ticket=_history_int(_field(entry, "ticket", 0), strict=strict),
                order=_history_int(_field(entry, "order", 0), strict=strict),
                position_id=_history_int(_field(entry, "position_id", 0), strict=strict),
                symbol=str(_field(entry, "symbol", "") or ""),
                side="BUY" if _history_int(_field(entry, "type", POSITION_TYPE_BUY), strict=strict) == POSITION_TYPE_BUY else "SELL",
                entry=_history_int(_field(entry, "entry", DEAL_ENTRY_IN), strict=strict),
                volume=volume,
                price=price,
                profit=_decimal(_field(entry, "profit")),
                swap=_decimal(_field(entry, "swap")),
                commission=_decimal(_field(entry, "commission")),
                magic=_history_int(_field(entry, "magic", 0), strict=strict),
                comment=str(_field(entry, "comment", "") or ""),
                time=when,
                time_basis=time_basis,
            )
        )
    return sorted(deals, key=lambda item: (item.time or datetime.min.replace(tzinfo=timezone.utc), item.ticket))


def history_orders(
    terminal: MT5Terminal, *, start: datetime, end: datetime, strict: bool = False
) -> list[MT5HistoryOrder]:
    start = _strict_history_bound(start) if strict else _record_time(start)
    end = _strict_history_bound(end) if strict else _record_time(end)
    if start is None or end is None or start > end:
        raise MT5ReconciliationError("mt5_order_history_window_invalid")
    # Use the same documented epoch representation as strict deal history;
    # non-strict audit reads keep their original datetime arguments.
    api_start = start.timestamp() if strict else start
    api_end = end.timestamp() if strict else end
    try:
        raw = terminal.module.history_orders_get(api_start, api_end)
    except Exception as exc:
        raise MT5ReconciliationError(
            "mt5_order_history_failed", type(exc).__name__
        ) from exc
    if raw is None:
        code, text = terminal._last_error()
        raise MT5ReconciliationError(
            "mt5_order_history_unavailable", f"{code}:{text}"
        )
    response_basis = _module_timestamp_basis(terminal.module)
    entries = _strict_history_entries(raw, "mt5_order_history_invalid") if strict else _sequence(raw)
    if strict and not entries and response_basis != TIME_BASIS_UTC:
        raise MT5ReconciliationError("mt5_order_time_basis_unconfirmed")
    orders: list[MT5HistoryOrder] = []
    for entry in entries:
        initial = _decimal(_field(entry, "volume_initial"))
        current = _decimal(_field(entry, "volume_current"))
        time_basis = _resolve_timestamp_basis(terminal.module, entry)
        if strict and time_basis != TIME_BASIS_UTC:
            raise MT5ReconciliationError("mt5_order_time_basis_unconfirmed")
        setup = _utc(_field(entry, "time_setup")) if time_basis == TIME_BASIS_UTC else None
        done = _utc(_field(entry, "time_done")) if time_basis == TIME_BASIS_UTC else None
        state_value = _history_int(_field(entry, "state", 0), strict=strict)
        final_state = state_value in {
            ORDER_STATE_FILLED,
            ORDER_STATE_CANCELED,
            ORDER_STATE_REJECTED,
            ORDER_STATE_EXPIRED,
        }
        if initial is None or (strict and setup is None) or (strict and final_state and done is None):
            if strict:
                raise MT5ReconciliationError("mt5_order_history_invalid")
            continue
        if strict and setup is not None and not (start <= setup <= end):
            raise MT5ReconciliationError("mt5_order_history_window_invalid")
        if strict and done is not None and not (start <= done <= end):
            raise MT5ReconciliationError("mt5_order_history_window_invalid")
        orders.append(
            MT5HistoryOrder(
                ticket=_history_int(_field(entry, "ticket", 0), strict=strict),
                symbol=str(_field(entry, "symbol", "") or ""),
                side="BUY"
                if _history_int(_field(entry, "type", POSITION_TYPE_BUY), strict=strict) == POSITION_TYPE_BUY
                else "SELL",
                volume_initial=initial,
                volume_current=current if current is not None else initial,
                price_open=_decimal(_field(entry, "price_open")),
                state=state_value,
                magic=_history_int(_field(entry, "magic", 0), strict=strict),
                comment=str(_field(entry, "comment", "") or ""),
                time_setup=setup,
                time_done=done,
                time_basis=time_basis,
            )
        )
    return sorted(orders, key=lambda item: (item.time_setup or datetime.min.replace(tzinfo=timezone.utc), item.ticket))


# -- reconciliation ---------------------------------------------------------


def unprotected_positions(
    positions: Sequence[MT5Position], *, magic: int | None = None
) -> tuple[dict[str, Any], ...]:
    """Positions this deployment is responsible for that carry no stop loss.

    ``magic`` scopes the report to positions this deployment placed; positions
    belonging to another expert advisor are not this build's to judge.  A stop
    loss of ``0`` is what MetaTrader reports for "none", so both ``None`` and
    zero count as unprotected.  This is a defect to report, never a position to
    fix silently.
    """

    unprotected: list[dict[str, Any]] = []
    for position in positions:
        if magic is not None and int(position.magic) != int(magic):
            continue
        stop = position.stop_loss
        if stop is not None and Decimal(stop) > 0:
            continue
        unprotected.append(
            {
                "ticket": position.ticket,
                "symbol": position.symbol,
                "side": position.side,
                "volume": position.volume,
                "price_open": position.price_open,
                "magic": position.magic,
                "stop_loss": stop,
                "reason": "stop_loss_missing",
            }
        )
    return tuple(unprotected)


@dataclass(frozen=True)
class PositionReconciliation:
    matched: tuple[dict[str, Any], ...]
    ledger_only: tuple[dict[str, Any], ...]
    broker_only: tuple[dict[str, Any], ...]
    volume_mismatch: tuple[dict[str, Any], ...]
    side_mismatch: tuple[dict[str, Any], ...]
    broker_positions: int
    ledger_positions: int
    #: Positions this deployment placed that the broker reports without a stop
    #: loss.  Kept separate from ``reconciled``: an open, unprotected position is
    #: not a ledger/broker disagreement, it is a risk condition.
    unprotected: tuple[dict[str, Any], ...] = ()

    @property
    def reconciled(self) -> bool:
        return not (
            self.ledger_only
            or self.broker_only
            or self.volume_mismatch
            or self.side_mismatch
        )

    @property
    def stops_confirmed(self) -> bool:
        """True only when every position this deployment owns has a stop loss."""

        return not self.unprotected

    def audit_view(self) -> dict[str, Any]:
        return {
            "reconciled": self.reconciled,
            "broker_positions": self.broker_positions,
            "ledger_positions": self.ledger_positions,
            "matched": list(self.matched),
            "ledger_only": list(self.ledger_only),
            "broker_only": list(self.broker_only),
            "volume_mismatch": list(self.volume_mismatch),
            "side_mismatch": list(self.side_mismatch),
            "unprotected_positions": list(self.unprotected),
            "stops_confirmed": self.stops_confirmed,
            "source": "mt5_position_reconciliation",
        }


def reconcile_positions(
    broker_positions: Sequence[MT5Position],
    ledger_positions: Iterable[Mapping[str, Any]],
    *,
    pair_for_symbol: Mapping[str, str] | None = None,
    magic: int | None = None,
) -> PositionReconciliation:
    """Compare broker positions with the ledger, by pair.

    The ledger is the authority for *intent*; the broker is the authority for
    *fact*.  Any difference is reported, never auto-corrected: correcting a
    ledger from a broker read is a settlement decision that must go through the
    existing atomic settlement path.
    """

    from .orders import parse_positions as _parse_positions

    mapping = {key.upper(): value for key, value in (pair_for_symbol or {}).items()}
    broker_positions = _parse_positions(list(broker_positions))

    def normalise(value: str) -> str:
        return "".join(character for character in str(value).upper() if character.isalnum())

    def key_for(symbol: str, pair: str) -> str:
        return normalise(mapping.get(symbol.upper()) or pair)

    broker_by_pair: dict[str, list[MT5Position]] = {}
    for position in broker_positions:
        broker_by_pair.setdefault(key_for(position.symbol, position.symbol), []).append(position)
    ledger_by_pair: dict[str, list[Mapping[str, Any]]] = {}
    for position in ledger_positions:
        pair = key_for(str(position.get("pair", "")), str(position.get("pair", "")))
        ledger_by_pair.setdefault(pair, []).append(position)

    matched: list[dict[str, Any]] = []
    ledger_only: list[dict[str, Any]] = []
    broker_only: list[dict[str, Any]] = []
    volume_mismatch: list[dict[str, Any]] = []
    side_mismatch: list[dict[str, Any]] = []

    for pair in sorted(set(broker_by_pair) | set(ledger_by_pair)):
        broker = broker_by_pair.get(pair, [])
        ledger = ledger_by_pair.get(pair, [])
        broker_volume = sum((item.volume for item in broker), Decimal(0))
        ledger_volume = sum(
            (Decimal(str(item.get("quantity", 0))) for item in ledger), Decimal(0)
        )
        if not ledger:
            for item in broker:
                broker_only.append({"pair": pair, **item.audit_view()})
            continue
        if not broker:
            for item in ledger:
                ledger_only.append(
                    {
                        "pair": pair,
                        "position_id": item.get("position_id"),
                        "quantity": item.get("quantity"),
                    }
                )
            continue
        if broker_volume != ledger_volume:
            volume_mismatch.append(
                {
                    "pair": pair,
                    "broker_volume": broker_volume,
                    "ledger_quantity": ledger_volume,
                    "broker_tickets": [item.ticket for item in broker],
                    "ledger_ids": [item.get("position_id") for item in ledger],
                }
            )
            continue
        broker_sides = {item.side for item in broker}
        ledger_sides = {str(item.get("side", "")).upper() for item in ledger}
        if len(broker_sides) == 1 and len(ledger_sides) == 1 and broker_sides != ledger_sides:
            side_mismatch.append(
                {
                    "pair": pair,
                    "broker_sides": sorted(broker_sides),
                    "ledger_sides": sorted(ledger_sides),
                }
            )
            continue
        matched.append(
            {
                "pair": pair,
                "volume": broker_volume,
                "broker_tickets": [item.ticket for item in broker],
                "ledger_ids": [item.get("position_id") for item in ledger],
            }
        )

    return PositionReconciliation(
        matched=tuple(matched),
        ledger_only=tuple(ledger_only),
        broker_only=tuple(broker_only),
        volume_mismatch=tuple(volume_mismatch),
        side_mismatch=tuple(side_mismatch),
        broker_positions=len(broker_positions),
        ledger_positions=sum(len(items) for items in ledger_by_pair.values()),
        unprotected=unprotected_positions(broker_positions, magic=magic),
    )


# -- recovery ---------------------------------------------------------------


@dataclass(frozen=True)
class RecoveryResult:
    request_id: str
    previous_state: str
    state: str
    evidence: str
    order_ticket: int
    deal_tickets: tuple[int, ...]
    volume_matched: Decimal
    resolved: bool
    resend_allowed: bool
    detail: str = ""

    def audit_view(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "previous_state": self.previous_state,
            "state": self.state,
            "evidence": self.evidence,
            "order_ticket": self.order_ticket,
            "deal_tickets": list(self.deal_tickets),
            "volume_matched": self.volume_matched,
            "resolved": self.resolved,
            # Recovery never authorises a resend: a new order needs a new
            # gate-approved request.
            "resend_allowed": False,
            "detail": self.detail,
            "source": "mt5_restart_recovery",
        }


def reconcile_record(
    terminal: MT5Terminal,
    record: Mapping[str, Any],
    *,
    now: datetime | None = None,
) -> RecoveryResult:
    """Determine what happened to one unresolved order.  Sends nothing.

    Evidence order: the order ticket (if one was returned before the failure),
    then deal history for the send window.  Only when *both* history queries
    succeed and cover the window, and neither finds a matching order or deal,
    and no matching open position exists, is the request concluded
    ``RESOLVED_NOT_PLACED``.
    """

    previous = str(record.get("state", "UNRESOLVED")).upper()
    request_id = str(record.get("request_id", ""))
    try:
        magic = int(record.get("magic") or 0)
        ticket = int(record.get("order_ticket") or 0)
    except (TypeError, ValueError, OverflowError):
        return RecoveryResult(
            request_id=request_id,
            previous_state=previous,
            state="UNRESOLVED",
            evidence="recovery_identity_invalid",
            order_ticket=0,
            deal_tickets=(),
            volume_matched=Decimal(0),
            resolved=False,
            resend_allowed=False,
        )

    # New records persist the exact deterministic comment sent to MT5.  Legacy
    # records may contain the old full short id or its truncated prefix.  Never
    # trust an arbitrary stored value: it must match the id-derived comment or
    # the legacy representation, and a truncated long id is not exact evidence.
    explicit_comment = str(record.get("broker_comment") or "")
    legacy_comment = str(record.get("comment") or "")
    try:
        derived_comment = broker_comment(request_id)
    except (TypeError, ValueError):
        derived_comment = ""
    stored_comment = explicit_comment or legacy_comment
    legacy_prefix = request_id[:31] if request_id else ""
    if (
        not stored_comment
        or not derived_comment
        or len(stored_comment.encode("utf-8")) > 31
    ):
        return RecoveryResult(
            request_id=request_id,
            previous_state=previous,
            state="UNRESOLVED",
            evidence="request_comment_unavailable",
            order_ticket=ticket,
            deal_tickets=(),
            volume_matched=Decimal(0),
            resolved=False,
            resend_allowed=False,
            detail="exact MT5 request comment is not available",
        )
    if stored_comment not in {derived_comment, legacy_prefix}:
        return RecoveryResult(
            request_id=request_id,
            previous_state=previous,
            state="UNRESOLVED",
            evidence="request_comment_mismatch",
            order_ticket=ticket,
            deal_tickets=(),
            volume_matched=Decimal(0),
            resolved=False,
            resend_allowed=False,
            detail="stored request comment does not belong to this request id",
        )
    legacy_prefix_only = (
        stored_comment == legacy_prefix
        and stored_comment != derived_comment
        and len(request_id.encode("utf-8")) > 31
    )
    if legacy_prefix_only and not ticket:
        return RecoveryResult(
            request_id=request_id,
            previous_state=previous,
            state="UNRESOLVED",
            evidence="legacy_comment_ambiguous",
            order_ticket=ticket,
            deal_tickets=(),
            volume_matched=Decimal(0),
            resolved=False,
            resend_allowed=False,
            detail="a truncated legacy comment needs a broker ticket for recovery",
        )
    comment = stored_comment
    symbol = str(record.get("provider_symbol") or record.get("symbol") or "")
    side = str(record.get("side") or "")

    try:
        start, end = _time_window(record, now=now)
        orders = history_orders(terminal, start=start, end=end, strict=True)
        deals = history_deals(terminal, start=start, end=end, strict=True)
        positions = terminal_positions(terminal)
    except MT5Error as exc:
        return RecoveryResult(
            request_id=request_id,
            previous_state=previous,
            state="UNRESOLVED",
            evidence="history_unavailable",
            order_ticket=ticket,
            deal_tickets=(),
            volume_matched=Decimal(0),
            resolved=False,
            resend_allowed=False,
            detail=exc.reason,
        )

    def unresolved(evidence: str, detail: str = "") -> RecoveryResult:
        return RecoveryResult(
            request_id=request_id,
            previous_state=previous,
            state="UNRESOLVED",
            evidence=evidence,
            order_ticket=ticket,
            deal_tickets=(),
            volume_matched=Decimal(0),
            resolved=False,
            resend_allowed=False,
            detail=detail,
        )

    if not symbol or not magic or side.upper() not in {"BUY", "SELL"}:
        return unresolved("recovery_identity_missing")

    def same_symbol(value: Any) -> bool:
        return str(getattr(value, "symbol", "") or "").upper() == symbol.upper()

    def same_magic(value: Any) -> bool:
        return not magic or int(getattr(value, "magic", 0) or 0) == magic

    def same_comment(value: Any) -> bool:
        # A ticket identifies a position/order, not permission to ignore a
        # conflicting broker comment.  The stored value has already been
        # checked against either the derived comment or an allowed legacy form.
        return str(getattr(value, "comment", "") or "") == comment

    def conflicting_comment(value: Any) -> bool:
        observed = str(getattr(value, "comment", "") or "")
        # Missing comment metadata is not evidence; it remains unresolved if
        # there is no exact row.  A different nonempty comment is a conflict
        # even when another row for the same ticket happens to match.
        return bool(observed) and observed != comment

    ticket_orders_all = [item for item in orders if ticket and item.ticket == ticket]
    ticket_deals_all = [item for item in deals if ticket and item.order == ticket]
    if ticket and (
        any(
            not same_symbol(item)
            or not same_magic(item)
            or item.side.upper() != side.upper()
            for item in ticket_orders_all + ticket_deals_all
        )
    ):
        return unresolved("recovery_identity_mismatch")

    if ticket and any(
        conflicting_comment(item) for item in ticket_orders_all + ticket_deals_all
    ):
        return unresolved("recovery_comment_mismatch")

    if ticket:
        # A ticket supplements, but never replaces, exact comment evidence.
        matching_orders = [item for item in ticket_orders_all if same_comment(item)]
        matching_deals = [item for item in ticket_deals_all if same_comment(item)]
    else:
        matching_orders = [
            item
            for item in orders
            if item.magic == magic
            and item.comment == comment
            and same_symbol(item)
            and (not side or item.side.upper() == side.upper())
        ]
        matching_deals = [
            item
            for item in deals
            if item.magic == magic
            and item.comment == comment
            and same_symbol(item)
            and (not side or item.side.upper() == side.upper())
        ]

    if len({item.ticket for item in matching_orders}) > 1:
        return unresolved("ambiguous_order_history")
    if len({item.order or item.ticket for item in matching_deals}) > 1:
        return unresolved("ambiguous_deal_history")

    try:
        requested = Decimal(str(record.get("volume") or record.get("volume_requested") or 0))
    except Exception:
        return unresolved("recovery_volume_invalid")
    if not requested.is_finite() or requested <= 0:
        return unresolved("recovery_volume_invalid")
    is_close = bool(record.get("close_position_id"))
    fill_deals = [
        item
        for item in matching_deals
        if (
            item.entry in (DEAL_ENTRY_OUT, DEAL_ENTRY_OUT_BY)
            if is_close
            else item.entry in (DEAL_ENTRY_IN, DEAL_ENTRY_INOUT)
        )
    ]
    filled = sum((item.volume for item in fill_deals), Decimal(0))
    deal_tickets = tuple(item.ticket for item in matching_deals)

    if matching_orders:
        latest = matching_orders[-1]
        state = latest.state_name
        if matching_deals and filled > requested:
            return unresolved("recovery_volume_mismatch")
        if matching_deals and state in {"PLACED", "CANCELED", "REJECTED", "EXPIRED"}:
            # Any deal attached to a supposedly unfilled/placed order is
            # conflicting evidence, even when it is not the requested fill type.
            return unresolved("recovery_order_deal_conflict")
        if state == "FILLED":
            # An order marked FILLED is not sufficient proof of the requested
            # quantity.  The corresponding deal(s) must also be present and
            # account for the full fill; otherwise leave the request blocking.
            if not matching_deals:
                return unresolved("recovery_fill_volume_unavailable")
            if filled < requested:
                resolved_state = "PARTIAL"
                resolved = False
            else:
                resolved_state = "FILLED"
                resolved = True
            return RecoveryResult(
                request_id=request_id,
                previous_state=previous,
                state=resolved_state,
                evidence="order_history",
                order_ticket=latest.ticket,
                deal_tickets=deal_tickets,
                volume_matched=filled,
                resolved=resolved,
                resend_allowed=False,
            )
        if state in {"CANCELED", "REJECTED", "EXPIRED"}:
            return RecoveryResult(
                request_id=request_id,
                previous_state=previous,
                state="REJECTED",
                evidence=f"order_history_{state.lower()}",
                order_ticket=latest.ticket,
                deal_tickets=deal_tickets,
                volume_matched=filled,
                resolved=True,
                resend_allowed=False,
            )
        if state == "PARTIAL":
            return RecoveryResult(
                request_id=request_id,
                previous_state=previous,
                state="PARTIAL",
                evidence="order_history_partial",
                order_ticket=latest.ticket,
                deal_tickets=deal_tickets,
                volume_matched=filled,
                resolved=False,
                resend_allowed=False,
            )
        return RecoveryResult(
            request_id=request_id,
            previous_state=previous,
            state="ACCEPTED",
            evidence="order_history_placed",
            order_ticket=latest.ticket,
            deal_tickets=deal_tickets,
            volume_matched=filled,
            resolved=False,
            resend_allowed=False,
        )

    if matching_deals:
        if filled <= 0:
            return unresolved("recovery_deal_volume_unavailable")
        if filled > requested:
            return unresolved("recovery_volume_mismatch")
        state = "PARTIAL" if filled < requested else "FILLED"
        return RecoveryResult(
            request_id=request_id,
            previous_state=previous,
            state=state,
            evidence="deal_history",
            order_ticket=ticket,
            deal_tickets=deal_tickets,
            volume_matched=filled,
            resolved=state == "FILLED",
            resend_allowed=False,
        )

    if ticket:
        ticket_positions_all = [item for item in positions if item.ticket == ticket]
        matching_positions = [item for item in ticket_positions_all if same_comment(item)]
    else:
        ticket_positions_all = []
        matching_positions = [
            item
            for item in positions
            if item.magic == magic
            and item.comment == comment
            and same_symbol(item)
            and (not side or item.side.upper() == side.upper())
        ]
    if ticket and any(
        not same_symbol(item)
        or not same_magic(item)
        or item.side.upper() != side.upper()
        for item in ticket_positions_all
    ):
        return unresolved("recovery_identity_mismatch")
    if ticket and any(conflicting_comment(item) for item in ticket_positions_all):
        return unresolved("recovery_comment_mismatch")
    if len(matching_positions) > 1:
        return unresolved("ambiguous_open_position")
    if matching_positions:
        return RecoveryResult(
            request_id=request_id,
            previous_state=previous,
            state="ACCEPTED",
            evidence="open_position_comment_match" if not ticket else "open_position_ticket_match",
            order_ticket=ticket or matching_positions[0].ticket,
            deal_tickets=(),
            volume_matched=matching_positions[0].volume,
            resolved=False,
            resend_allowed=False,
        )
    # A same-strategy/symbol open position with a different or missing comment
    # is not proof that this request was not placed.  Keep it unresolved rather
    # than turning an ambiguous broker state into a clean negative answer.
    if any(same_magic(item) and same_symbol(item) for item in positions):
        return unresolved("open_position_comment_mismatch")
    # Absence of an exact comment is not proof of absence when the broker has
    # other history for the same strategy and symbol in the same window.  A
    # rewritten/missing comment or an unrelated same-strategy row must keep the
    # request unresolved rather than turning uncertainty into RESOLVED_NOT_PLACED.
    related_history = [
        item for item in (*orders, *deals) if same_magic(item) and same_symbol(item)
    ]
    if related_history:
        return unresolved(
            "history_comment_mismatch",
            f"unmatched_history_rows={len(related_history)}",
        )

    return RecoveryResult(
        request_id=request_id,
        previous_state=previous,
        state="RESOLVED_NOT_PLACED",
        evidence="history_absence",
        order_ticket=ticket,
        deal_tickets=(),
        volume_matched=Decimal(0),
        resolved=True,
        resend_allowed=False,
        detail=f"window={start.isoformat()}..{end.isoformat()}",
    )


def terminal_positions(terminal: MT5Terminal) -> list[MT5Position]:
    from .orders import open_positions

    return open_positions(terminal, strict=True)
