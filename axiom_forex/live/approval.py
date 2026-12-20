"""Explicit LIVE intent approval contract.

An injected execution component may propose an order intent, but it cannot turn
that proposal into a broker request by itself. A :class:`LiveApprovalGate`
issues an immutable approval only while the matching workstation workflow is
already authorized, armed, and explicitly started. The MT5 adapter then checks
that exact approved intent again immediately before its broker preflight.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Mapping

from .audit import make_decision_id, sanitize_audit_value
from .contracts import LIVE_MODE, OrderSide
from .validation import ValidationResult, as_utc, instrument_identity, parse_decimal, validate_currency_code


@dataclass(frozen=True)
class LiveOrderIntent:
    """One exact order proposed by an approved injected execution component."""

    request_id: str
    pair: str
    side: OrderSide | str
    quantity: Decimal | str | int | float
    executable_price: Decimal | str | int | float
    account_currency: str
    evaluated_at: datetime
    strategy_id: str
    spec_version: str
    close_position_id: str | None = None
    instrument_type: str = "FX"
    instrument_id: str = ""

    @property
    def side_value(self) -> str:
        return self.side.value if isinstance(self.side, OrderSide) else str(self.side).upper()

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

    def quantity_decimal(self) -> Decimal:
        value, error = parse_decimal(self.quantity, "quantity")
        if error or value is None:
            raise ValueError(error or "invalid_quantity")
        return value

    def executable_price_decimal(self) -> Decimal:
        value, error = parse_decimal(self.executable_price, "executable_price")
        if error or value is None:
            raise ValueError(error or "invalid_executable_price")
        return value

    def validate(self) -> ValidationResult:
        errors: list[str] = []
        if not isinstance(self.request_id, str) or not self.request_id.strip() or len(self.request_id) > 128:
            errors.append("invalid_request_id")
        _identity, identity_error = instrument_identity(
            self.pair,
            instrument_type=self.instrument_type,
            instrument_id=self.instrument_id,
        )
        if identity_error:
            errors.append(identity_error)
        try:
            OrderSide(self.side_value)
        except ValueError:
            errors.append("invalid_order_side")
        quantity, quantity_error = parse_decimal(self.quantity, "quantity")
        if quantity_error or quantity is None or quantity <= 0:
            errors.append(quantity_error or "invalid_quantity")
        price, price_error = parse_decimal(self.executable_price, "executable_price")
        if price_error or price is None or price <= 0:
            errors.append(price_error or "invalid_executable_price")
        _, currency_error = validate_currency_code(self.account_currency, "account_currency")
        if currency_error:
            errors.append(currency_error)
        _, time_error = as_utc(self.evaluated_at, "evaluated_at")
        if time_error:
            errors.append(time_error)
        if not isinstance(self.strategy_id, str) or not self.strategy_id.strip():
            errors.append("missing_strategy_id")
        if not isinstance(self.spec_version, str) or not self.spec_version.strip():
            errors.append("missing_spec_version")
        if self.close_position_id is not None and (not isinstance(self.close_position_id, str) or not self.close_position_id.strip()):
            errors.append("invalid_close_position_id")
        return ValidationResult.fail(*errors) if errors else ValidationResult.ok()

    def audit_view(self) -> dict[str, Any]:
        payload = {
            "request_id": self.request_id,
            "pair": self.canonical_pair,
            "side": self.side_value,
            "quantity": str(self.quantity_decimal()),
            "executable_price": str(self.executable_price_decimal()),
            "account_currency": str(self.account_currency).upper(),
            "evaluated_at": self.evaluated_at,
            "strategy_id": self.strategy_id,
            "spec_version": self.spec_version,
            "close_position_id": self.close_position_id,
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
class LiveApprovalDecision:
    """Result of one live approval attempt; refused decisions carry no intent."""

    allowed: bool
    reason: str
    order_intent: LiveOrderIntent | None = None
    authority_fingerprint: str = ""
    audit_event: Mapping[str, Any] = field(default_factory=dict)

    def audit_view(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "authority_fingerprint": self.authority_fingerprint if self.allowed else "",
            "intent": self.order_intent.audit_view() if self.order_intent is not None else None,
            "decision_id": str(self.audit_event.get("event_id") or ""),
        }


class LiveApprovalGate:
    """Issue a LIVE approval only after the workflow's Start boundary is active."""

    def __init__(self, workflow: Any, *, audit_log: Any = None) -> None:
        self.workflow = workflow
        self.audit_log = audit_log

    def approve(self, intent: LiveOrderIntent) -> LiveApprovalDecision:
        if not isinstance(intent, LiveOrderIntent):
            return self._refuse("live_intent_invalid")
        validation = intent.validate()
        if not validation.valid:
            return self._refuse("live_intent_invalid", errors=list(validation.errors))
        workflow = self.workflow
        adapter = getattr(workflow, "adapter", None)
        mode = getattr(workflow, "mode", None)
        if str(getattr(mode, "mode", "")).upper() != LIVE_MODE:
            return self._refuse("live_mode_not_active")
        if not bool(getattr(mode, "live_effective", False)):
            return self._refuse("live_authorization_required")
        if adapter is None or not bool(getattr(adapter, "armed", False)):
            return self._refuse("live_session_not_armed")
        if not bool(getattr(adapter, "execution_active", False)):
            return self._refuse("live_execution_not_started")
        session_running = getattr(workflow, "execution_session_running", None)
        try:
            running = bool(session_running()) if callable(session_running) else False
        except Exception:
            running = False
        if not running:
            return self._refuse("live_execution_session_not_running")
        getter = getattr(workflow, "account_fingerprint", None)
        fingerprint = str(getter() if callable(getter) else "")
        authorized_account = str(getattr(mode, "session_account", "") or "")
        if not fingerprint or authorized_account != fingerprint:
            return self._refuse("live_authorization_account_changed")
        event = sanitize_audit_value(
            {
                "event_type": "LIVE_INTENT_APPROVED",
                "event_id": make_decision_id(intent.request_id, fingerprint, intent.spec_version),
                "live": True,
                "order_sent": False,
                "authority_fingerprint": fingerprint,
                "intent": intent.audit_view(),
            }
        )
        if not isinstance(event, dict):
            event = {"event_type": "LIVE_INTENT_APPROVED"}
        self._record(event)
        return LiveApprovalDecision(True, "live_intent_approved", intent, fingerprint, event)

    def _refuse(self, reason: str, **details: Any) -> LiveApprovalDecision:
        event = sanitize_audit_value(
            {
                "event_type": "LIVE_INTENT_REFUSED",
                "event_id": make_decision_id(reason, repr(sorted(details.items()))),
                "live": True,
                "order_sent": False,
                "reason": reason,
                "details": details,
            }
        )
        if not isinstance(event, dict):
            event = {"event_type": "LIVE_INTENT_REFUSED", "reason": reason}
        self._record(event)
        return LiveApprovalDecision(False, str(reason), None, "", event)

    def _record(self, event: Mapping[str, Any]) -> None:
        sink = self.audit_log
        if sink is None:
            return
        try:
            sink.record(dict(event))
        except Exception:
            pass


# The two aliases make the adapter's role explicit while keeping a compact
# protocol name in type annotations. They are not a legacy non-LIVE contract.
ApprovedOrderIntent = LiveOrderIntent
GateDecision = LiveApprovalDecision


__all__ = [
    "ApprovedOrderIntent",
    "GateDecision",
    "LiveApprovalDecision",
    "LiveApprovalGate",
    "LiveOrderIntent",
]
