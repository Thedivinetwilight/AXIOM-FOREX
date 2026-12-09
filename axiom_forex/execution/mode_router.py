"""The single LIVE dispatch boundary for an injected execution session.

The router has no fallback, no local-fill implementation, and no automatic
connection path. It is intentionally useful only to an execution session that
the operator explicitly started through :class:`axiom_forex.live.LiveExecutionWorkflow`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

LIVE = "LIVE"
LIVE_MODE_REQUIRED = "live_mode_not_active"
LIVE_NOT_CONFIRMED = "live_authorization_required"
LIVE_NOT_ARMED = "live_session_not_armed"
LIVE_NOT_STARTED = "live_execution_not_started"
LIVE_SESSION_NOT_RUNNING = "live_execution_session_not_running"
LIVE_UNAVAILABLE = "live_execution_unavailable"


class LiveRouteRefused(RuntimeError):
    """A guarded LIVE route was unavailable; no broker request was submitted."""

    def __init__(self, reason: str) -> None:
        self.reason = str(reason)
        super().__init__(self.reason)


def _read_authorization(mode: Any) -> tuple[str, bool]:
    if mode is None:
        return "", False
    if isinstance(mode, Mapping):
        return str(mode.get("mode", "")).upper(), bool(mode.get("live_effective", False))
    return str(getattr(mode, "mode", "")).upper(), bool(getattr(mode, "live_effective", False))


@dataclass
class ExecutionRouter:
    """Send a gate-approved order through one Start-gated LIVE adapter only."""

    mode: Any
    live: Any = None
    audit: Any = None
    #: The workflow owns this predicate; a router without it is deliberately
    #: unable to dispatch even if a caller holds a reference to the adapter.
    session_active: Callable[[], bool] | None = None
    routed: list[dict[str, Any]] = field(default_factory=list)

    @property
    def mode_name(self) -> str:
        return _read_authorization(self.mode)[0]

    @property
    def live_effective(self) -> bool:
        return _read_authorization(self.mode)[1]

    def describe(self) -> dict[str, Any]:
        return {
            "mode": self.mode_name or "UNKNOWN",
            "live_effective": self.live_effective,
            "live_path_available": self.live is not None,
            "execution_active": bool(getattr(self.live, "execution_active", False)),
            "fallback": "none",
        }

    def route_live(self, decision: Any, intent: Any, *, spec: Any = None) -> Any:
        """Submit one order only while the explicitly started session is active."""

        self._require_live()
        receipt = self.live.submit(decision, intent, spec=spec, route=self)
        self._audit(
            {
                "event_type": "LIVE_EXECUTION_ROUTED",
                "live": True,
                "order_sent": True,
                "request_id": str(getattr(receipt, "request_id", "") or ""),
                "request_state": str(getattr(receipt, "state", "") or ""),
            }
        )
        return receipt

    def route_live_protection(self, **action: Any) -> Any:
        """Dispatch one Start-gated broker protection amendment."""

        self._require_live()
        modify = getattr(self.live, "modify_position_protection", None)
        if not callable(modify):
            self._refuse("live_protection_management_unavailable")
        receipt = modify(route=self, **action)
        view = receipt if isinstance(receipt, Mapping) else {}
        self._audit(
            {
                "event_type": "LIVE_PROTECTION_ROUTED",
                "live": True,
                "broker_action_sent": bool(view.get("sent")),
                "request_id": str(action.get("request_id") or ""),
                "state": str(view.get("state") or ""),
            }
        )
        return receipt

    def _require_live(self) -> None:
        mode_name, confirmed = _read_authorization(self.mode)
        if mode_name != LIVE:
            self._refuse(LIVE_MODE_REQUIRED)
        if not confirmed:
            self._refuse(LIVE_NOT_CONFIRMED)
        if self.live is None:
            self._refuse(LIVE_UNAVAILABLE)
        if getattr(self.live, "armed", None) is not True:
            self._refuse(LIVE_NOT_ARMED)
        if getattr(self.live, "execution_active", None) is not True:
            self._refuse(LIVE_NOT_STARTED)
        active = self.session_active
        if not callable(active):
            self._refuse(LIVE_SESSION_NOT_RUNNING)
        try:
            running = bool(active())
        except Exception:
            running = False
        if not running:
            self._refuse(LIVE_SESSION_NOT_RUNNING)

    def _refuse(self, reason: str) -> None:
        self._audit(
            {
                "event_type": "LIVE_EXECUTION_ROUTE_REFUSED",
                "reason": reason,
                "live": False,
                "order_sent": False,
            }
        )
        raise LiveRouteRefused(reason)

    def _audit(self, payload: Mapping[str, Any]) -> None:
        self.routed.append(dict(payload))
        sink = self.audit
        if sink is None:
            return
        try:
            sink.record(dict(payload))
        except Exception:
            pass


__all__ = [
    "ExecutionRouter",
    "LIVE",
    "LIVE_MODE_REQUIRED",
    "LIVE_NOT_ARMED",
    "LIVE_NOT_CONFIRMED",
    "LIVE_NOT_STARTED",
    "LIVE_SESSION_NOT_RUNNING",
    "LIVE_UNAVAILABLE",
    "LiveRouteRefused",
]
