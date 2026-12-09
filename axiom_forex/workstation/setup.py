"""Attach-only Setup state for the LIVE workstation.

Setup owns no order path.  It retains only operator facts needed to prove that an
already-running MetaTrader 5 terminal was selected and attached deliberately.
Identity persistence itself is handled by :mod:`axiom_forex.workstation.app` in
a two-phase read/confirm flow; this module never receives a password, account
number, server value, or broker credential from the browser.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .probes import EnvironmentReport, prerequisite_help
from .session import ObservationSession

COMPLETE = "complete"
ACTION_REQUIRED = "action_required"
BLOCKED = "blocked"
PENDING = "pending"
STEP_ORDER: tuple[str, ...] = ("environment", "attach", "identity", "ready")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class SetupChoices:
    """Non-secret operator acknowledgements associated with one profile."""

    selected_symbols: tuple[str, ...] = ()
    confirmed: bool = False
    configured_at: datetime | None = None

    def with_symbols(self, names: Sequence[str]) -> "SetupChoices":
        cleaned = tuple(sorted({str(name).strip() for name in names if str(name).strip()}))
        return replace(self, selected_symbols=cleaned, confirmed=self.confirmed if cleaned == self.selected_symbols else False)


@dataclass(frozen=True)
class SetupStep:
    id: str
    number: int
    title: str
    summary: str
    status: str
    detail: str = ""
    action: str = ""
    action_label: str = ""

    @property
    def complete(self) -> bool:
        return self.status == COMPLETE

    def audit_view(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "number": self.number,
            "title": self.title,
            "summary": self.summary,
            "status": self.status,
            "detail": self.detail,
            "action": self.action,
            "action_label": self.action_label,
        }


@dataclass
class SetupWizard:
    """Read-only observation state around a selected MT5 process."""

    environment: EnvironmentReport
    session: ObservationSession
    choices: SetupChoices = field(default_factory=SetupChoices)
    clock: Any = None

    def choose_symbols(self, names: Sequence[str]) -> SetupChoices:
        """Retained as a non-execution observation preference for embedding callers."""

        self.choices = self.choices.with_symbols(names)
        return self.choices

    def confirm(self) -> SetupChoices:
        if not self.live_terminal:
            raise ValueError("confirm_requires_live_terminal")
        if not self.session.account():
            raise ValueError("confirm_requires_observed_account")
        self.choices = replace(self.choices, confirmed=True, configured_at=(self.clock or _utc_now)())
        return self.choices

    def reset_confirmation(self) -> SetupChoices:
        self.choices = replace(self.choices, confirmed=False, configured_at=None)
        return self.choices

    def reset_for_profile_change(self) -> SetupChoices:
        """Discard assertions whose facts belonged to the previous terminal profile."""

        self.choices = SetupChoices()
        return self.choices

    @property
    def connected(self) -> bool:
        return bool(self.session.connected)

    @property
    def live_terminal(self) -> bool:
        return bool(getattr(self.session.source, "kind", "") == "LIVE_TERMINAL" and self.session.connected)

    @property
    def account(self) -> Mapping[str, Any]:
        return self.session.account()

    @property
    def detected_symbols(self) -> tuple[str, ...]:
        return tuple(str(item.get("name") or "").strip() for item in self.session.symbols() if str(item.get("name") or "").strip())

    @property
    def blockers(self) -> tuple[str, ...]:
        reasons = list(getattr(self.environment, "blocking", ()) or ())
        if not self.connected:
            reasons.append("not_connected")
        return tuple(dict.fromkeys(reasons))

    def steps(self) -> tuple[SetupStep, ...]:
        attached = self.live_terminal
        return (
            SetupStep(
                "environment", 1, "Check this machine",
                "Windows, the official MetaTrader5 package, and a running terminal are required.",
                COMPLETE if self.environment.ready_to_connect else ACTION_REQUIRED,
                "" if self.environment.ready_to_connect else "Resolve the listed workstation prerequisites.",
            ),
            SetupStep(
                "attach", 2, "Select an already-running terminal",
                "Setup never starts or guesses a terminal process.",
                COMPLETE if attached else ACTION_REQUIRED,
                "Selected-process binding is required before AXIOM can attach.",
            ),
            SetupStep(
                "identity", 3, "Verify masked identity",
                "AXIOM reads the existing signed-in account and requires a separate confirmation.",
                COMPLETE if attached else PENDING,
                "A wrong account must be changed inside MetaTrader 5 before reconnecting.",
            ),
            SetupStep(
                "ready", 4, "Ready for LIVE review",
                "Connection establishes observation only. Authorization and Start remain separate controls.",
                COMPLETE if attached else PENDING,
            ),
        )

    def view(self) -> dict[str, Any]:
        return {
            "steps": [step.audit_view() for step in self.steps()],
            "connected": self.connected,
            "live_terminal": self.live_terminal,
            "blockers": list(self.blockers),
            "account": dict(self.account),
            "symbols_detected": list(self.detected_symbols),
            "symbols_selected": list(self.choices.selected_symbols),
            "confirmed": self.choices.confirmed,
            "environment": self.environment.audit_view(),
            "prerequisites": prerequisite_help(self.environment),
            "session": self.session.view(),
            "safety": safety_statement(),
            "trading_capability": "none",
        }


def safety_statement() -> dict[str, Any]:
    """The displayable guarantees for attach-only Setup and LIVE execution."""

    return {
        "trading_controls": ["live_authorization", "live_arm", "live_start"],
        "execution_modes": ["LIVE"],
        "order_entry": False,
        "arming": "separate_explicit_action",
        "auto_reconnect": False,
        "stores_credentials": "never",
        "asks_for_mt5_password": "never",
        "lines": (
            "Setup attaches only after an operator selects, reads, and confirms a running terminal identity.",
            "AXIOM never asks for a broker password, calls MT5 login, or changes the account selected in MetaTrader 5.",
            "Connecting does not authorize, arm, start, or submit an order.",
            "LIVE authorization, adapter arming, and execution start are separate explicit actions.",
            "A different account must be changed inside MetaTrader 5 and attached again.",
        ),
    }


__all__ = [
    "ACTION_REQUIRED",
    "BLOCKED",
    "COMPLETE",
    "PENDING",
    "STEP_ORDER",
    "SetupChoices",
    "SetupStep",
    "SetupWizard",
    "safety_statement",
]
