"""Explicit in-process LIVE authorization for the workstation.

The workstation has one execution capability: LIVE. The terminal can be
attached and inspected without authority to trade; REAL execution becomes
possible only after the operator explicitly authorizes the connected account in
this process. Authorization is deliberately not persisted, so a restart always
returns to an un-authorized state.

The historical ``execution_mode.local.json`` document is intentionally neither
read, changed, nor deleted.  It may contain an operator's old data and is not a
source of authority for this LIVE-only workstation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from ..live.audit import sanitize_audit_value

LIVE = "LIVE"
LIVE_CONFIRMATION_PHRASE = "ENABLE LIVE TRADING"

AUTHORIZATION_REQUIRED = "AUTHORIZATION_REQUIRED"
AUTHORIZED = "AUTHORIZED"

REASON_STARTUP = "live_authorization_required"
REASON_OPERATOR_AUTHORIZED = "operator_authorized_live"
REASON_OPERATOR_REVOKED = "operator_revoked_live"
REASON_CONFIRMATION_MISMATCH = "live_confirmation_mismatch"
REASON_ACCOUNT_UNCONFIRMED = "live_account_not_confirmed"
REASON_PREFLIGHT_BLOCKED = "live_readiness_blocked"
REASON_SESSION_ENDED = "live_session_ended"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: datetime | None) -> str:
    return value.astimezone(timezone.utc).isoformat() if value is not None else ""


@dataclass(frozen=True)
class AuthorizationChange:
    """One explicit authorization or revocation outcome."""

    authorized: bool
    changed: bool
    reason: str
    message: str
    account_fingerprint: str = ""
    at: datetime | None = None
    blockers: tuple[Mapping[str, Any], ...] = ()

    @property
    def refused(self) -> bool:
        return not self.changed and not self.authorized

    def audit_view(self) -> dict[str, Any]:
        return {
            "authorized": self.authorized,
            "changed": self.changed,
            "reason": self.reason,
            "message": self.message,
            "account_fingerprint": self.account_fingerprint,
            "at": _timestamp(self.at),
            "blockers": [dict(item) for item in self.blockers],
        }


@dataclass
class ExecutionModeController:
    """A LIVE-only authorization gate with no executable default.

    ``mode`` remains ``LIVE`` solely as a narrow compatibility fact for guarded
    execution components that require an explicit LIVE route.  It does *not*
    grant authority.  ``live_effective`` is false until this process accepts the
    typed phrase and the fingerprint of the already-verified terminal account.
    """

    audit_sink: Any = None
    clock: Callable[[], datetime] | None = None
    mode: str = LIVE
    confirmed: bool = False
    confirmed_at: datetime | None = None
    session_account: str = ""
    session_account_at: datetime | None = None
    last_change: AuthorizationChange | None = None
    _events: list[dict[str, Any]] = field(default_factory=list, repr=False)

    @property
    def live_effective(self) -> bool:
        return bool(self.confirmed and self.session_account)

    @property
    def authorization_state(self) -> str:
        return AUTHORIZED if self.live_effective else AUTHORIZATION_REQUIRED

    def view(self, *, blockers: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
        return {
            "mode": LIVE,
            "authorization": self.authorization_state,
            "live_effective": self.live_effective,
            "account_fingerprint": self.session_account if self.live_effective else "",
            "authorized_at": _timestamp(self.confirmed_at),
            "confirmation_phrase": LIVE_CONFIRMATION_PHRASE,
            "blockers": [dict(item) for item in blockers],
            "last_change": self.last_change.audit_view() if self.last_change else {},
            "events": [dict(item) for item in self._events[-12:]],
            "persistence": "not persisted; restart requires a new explicit authorization",
        }

    def confirm_live(
        self,
        *,
        confirmation: str,
        account_fingerprint: str,
        blockers: Sequence[Mapping[str, Any]] = (),
    ) -> AuthorizationChange:
        """Authorize LIVE for one verified account, or fail without side effects."""

        now = (self.clock or _utc_now)()
        normalized_blockers = tuple(dict(item) for item in blockers if isinstance(item, Mapping))
        fingerprint = str(account_fingerprint or "").strip()
        phrase = str(confirmation or "").strip().upper()
        if normalized_blockers:
            return self._refuse(
                reason=REASON_PREFLIGHT_BLOCKED,
                message="LIVE readiness is blocked; resolve the listed checks before authorization.",
                account_fingerprint=fingerprint,
                blockers=normalized_blockers,
                at=now,
            )
        if not fingerprint:
            return self._refuse(
                reason=REASON_ACCOUNT_UNCONFIRMED,
                message="Verify the attached terminal account before authorizing LIVE.",
                blockers=(),
                at=now,
            )
        if phrase != LIVE_CONFIRMATION_PHRASE:
            return self._refuse(
                reason=REASON_CONFIRMATION_MISMATCH,
                message=f'Type "{LIVE_CONFIRMATION_PHRASE}" exactly to authorize LIVE execution.',
                account_fingerprint=fingerprint,
                blockers=(),
                at=now,
            )

        changed = not self.live_effective or self.session_account != fingerprint
        self.confirmed = True
        self.confirmed_at = now
        self.session_account = fingerprint
        self.session_account_at = now
        outcome = AuthorizationChange(
            authorized=True,
            changed=changed,
            reason=REASON_OPERATOR_AUTHORIZED,
            message="LIVE authorization recorded for this process. Review and start remain separate actions.",
            account_fingerprint=fingerprint,
            at=now,
        )
        self.last_change = outcome
        self._record("LIVE_AUTHORIZATION_GRANTED", outcome.audit_view())
        return outcome

    def revoke(
        self,
        *,
        reason: str = REASON_OPERATOR_REVOKED,
        detail: str = "",
    ) -> AuthorizationChange:
        """Withdraw in-process authority without touching terminal/account data."""

        now = (self.clock or _utc_now)()
        previous = self.session_account
        changed = bool(self.confirmed or self.session_account)
        self.confirmed = False
        self.confirmed_at = None
        self.session_account = ""
        self.session_account_at = None
        message = "LIVE authorization was withdrawn. No order can be sent until a new review and authorization."
        if detail:
            message = message + " " + str(detail)
        outcome = AuthorizationChange(
            authorized=False,
            changed=changed,
            reason=str(reason or REASON_OPERATOR_REVOKED),
            message=message,
            account_fingerprint=previous,
            at=now,
        )
        self.last_change = outcome
        self._record("LIVE_AUTHORIZATION_REVOKED", outcome.audit_view())
        return outcome

    def end_live(self, *, reason: str = REASON_SESSION_ENDED, detail: str = "") -> AuthorizationChange:
        """Called after a LIVE session stops; restart always needs fresh authority."""

        return self.revoke(reason=reason, detail=detail)

    def _refuse(
        self,
        *,
        reason: str,
        message: str,
        account_fingerprint: str = "",
        blockers: Sequence[Mapping[str, Any]],
        at: datetime,
    ) -> AuthorizationChange:
        outcome = AuthorizationChange(
            authorized=False,
            changed=False,
            reason=reason,
            message=message,
            account_fingerprint=account_fingerprint,
            blockers=tuple(dict(item) for item in blockers),
            at=at,
        )
        self.last_change = outcome
        self._record("LIVE_AUTHORIZATION_REFUSED", outcome.audit_view())
        return outcome

    def _record(self, event_type: str, fields: Mapping[str, Any]) -> None:
        payload = sanitize_audit_value({"event_type": event_type, **dict(fields)})
        if not isinstance(payload, dict):
            payload = {"event_type": event_type}
        self._events.append(payload)
        sink = self.audit_sink
        if sink is not None:
            try:
                sink.record(payload)
            except Exception:
                pass


def default_mode_view() -> dict[str, Any]:
    return ExecutionModeController().view()


def build_controller(*, sink: Any = None, clock: Any = None) -> ExecutionModeController:
    """Create a non-persistent LIVE authorization controller.

    Historical local mode documents are preserved by being neither read,
    rewritten, nor deleted. They cannot become LIVE authority.
    """

    return ExecutionModeController(audit_sink=sink, clock=clock)


__all__ = [
    "AUTHORIZED",
    "AUTHORIZATION_REQUIRED",
    "AuthorizationChange",
    "ExecutionModeController",
    "LIVE",
    "LIVE_CONFIRMATION_PHRASE",
    "REASON_ACCOUNT_UNCONFIRMED",
    "REASON_CONFIRMATION_MISMATCH",
    "REASON_OPERATOR_AUTHORIZED",
    "REASON_OPERATOR_REVOKED",
    "REASON_PREFLIGHT_BLOCKED",
    "REASON_SESSION_ENDED",
    "build_controller",
    "default_mode_view",
]
