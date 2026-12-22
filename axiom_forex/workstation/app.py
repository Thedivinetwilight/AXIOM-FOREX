"""The local, LIVE-only AXIOM workstation.

The HTTP surface is intentionally small.  It guides an operator through one
order of operations and has no local-fill, account-switch, password, or generic
order endpoint:

1. select one already-running MetaTrader 5 terminal;
2. attach to the account it already has signed in and verify a masked identity;
3. inspect LIVE readiness blockers;
4. explicitly authorize LIVE for that verified account;
5. separately arm and start an injected execution session.

A request never reconnects, authorizes, arms, starts, or submits by itself,
except for the explicit one-button Start LIVE flow, which performs a fresh
read-only attach before those guarded transitions.  The server accepts only
local requests by default and browser forms carry an in-process nonce.  This
module owns presentation and lifecycle sequencing; it does not construct a
broker adapter or a strategy worker.
"""

from __future__ import annotations

import re
import secrets
import threading
from dataclasses import dataclass, field, replace
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, urlparse

# The browser-facing service is bound only to loopback.  Host-header checks are
# the second transport boundary: a malicious website must not be able to turn
# an ordinary form POST into a cross-origin action against this local service.
LOOPBACK_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
MAX_HOST_HEADER_LENGTH = 255
_LOOPBACK_HOST = re.compile(
    r"^(?P<name>localhost|127\.0\.0\.1|\[::1\])(?::(?P<port>[0-9]{1,5}))?$",
    re.IGNORECASE,
)


def loopback_host_allowed(values: Any) -> bool:
    """Accept exactly one explicit loopback Host value, with an optional port.

    No DNS names, trailing dots, user-info, alternative IPv4 forms, or empty
    ports are accepted.  This intentionally small allowlist is preferable to
    resolving attacker-controlled hostnames in a local trading UI.
    """

    if isinstance(values, str):
        values = [values]
    try:
        supplied = list(values or [])
    except TypeError:
        return False
    if len(supplied) != 1:
        return False
    host = str(supplied[0])
    if not host or len(host) > MAX_HOST_HEADER_LENGTH or any(c.isspace() for c in host):
        return False
    match = _LOOPBACK_HOST.fullmatch(host)
    if match is None:
        return False
    port = match.group("port")
    return port is None or 1 <= int(port) <= 65535

from ..live.audit import sanitize_audit_value

from ..brokers.mt5.identity import account_fingerprint
from ..brokers.mt5.terminal import mt5_failure_diagnostic
from ..brokers.mt5.terminals import (
    MT5TerminalChoiceRefused,
    discovery_report,
    normalise_terminal_path,
    resolve as resolve_terminal_choice,
)
from ..config.mt5 import (
    MT5ExecutionMode,
    MT5Settings,
    mask_account_login,
    write_settings_file,
)
from .guided import (
    GUIDED_FIELDS,
    GUIDED_FORM_KEYS,
    GuidedSetupError,
    submitted_values,
    validate_guided_form,
    values_from_profile,
)
from .mode import ExecutionModeController, LIVE_CONFIRMATION_PHRASE, build_controller, default_mode_view
from .probes import TerminalCandidate as EnvironmentTerminalCandidate
from .review_binding import account_binding_complete, account_binding_from_status
from .session import ConnectionRefused, ExistingSessionIdentity, MT5ObservationSource
from .setup import SetupWizard

#: Every route the product exposes.  There are no legacy monitoring, local-fill,
#: command-center, mode-selector, or execution test routes.  The single starter
#: has its own read-only rules/configuration page.
GET_ROUTES: dict[str, tuple[str, str]] = {
    "/": ("workstation", "LIVE workstation"),
    "/setup": ("setup", "Attach MetaTrader 5"),
    "/live": ("live", "LIVE readiness and execution"),
    "/strategy": ("strategy", "Starter strategy"),
    "/history": ("history", "History import"),
    "/activity": ("activity", "Activity"),
}

#: Every state-changing product action.  Connecting, authorizing, arming, and
#: starting are intentionally distinct actions; none is an alias for another.
POST_ACTIONS: frozenset[str] = frozenset(
    {
        "select-terminal",
        "clear-terminal",
        "connect",
        "disconnect",
        "save-strategy",
        "import-history",
        "authorize-live",
        "revoke-live",
        "arm-live",
        "start-live",
        "stop-live",
        "emergency-stop",
    }
)

#: Browser field names that can never be accepted.  Setup reads the terminal's
#: existing identity; it does not receive an operator-declared identity or a
#: credential, even if a stale custom form posts one.
CREDENTIAL_FIELDS: frozenset[str] = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "pass",
        "login",
        "account",
        "account_id",
        "account_login",
        "account_number",
        "server",
        "investor_password",
        "token",
        "access_token",
        "market_access_token",
        "api_key",
        "secret",
        "vault",
        "vault_entry",
        "credential_vault",
        "profile",
        "mt5_password",
        "mt5_account_number",
        "mt5_server",
        "mt5_profile_mode",
        "remember_password",
    }
)

SETUP_ATTACH_FIELDS: frozenset[str] = frozenset(
    {"nonce", "setup_intent", "attach_confirmation"}
)
_RETIRED_SETUP_CONNECT_FIELDS: frozenset[str] = frozenset(
    {"mt5_server", "mt5_account_number", "mt5_profile_mode", "mt5_password", "remember_password"}
)
SETUP_CONNECT_FIELDS: frozenset[str] = SETUP_ATTACH_FIELDS | _RETIRED_SETUP_CONNECT_FIELDS
MAX_BODY_BYTES = 64 * 1024

CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src 'none'; "
    "script-src 'none'; connect-src 'none'; form-action 'self'; "
    "base-uri 'none'; frame-ancestors 'none'"
)


def csp_header() -> str:
    """Return the non-framable policy required for a local terminal workstation."""

    return CSP


def _feedback_tone(status: int, message: str) -> str:
    if int(status) >= 400:
        return "error"
    words = ("refused", "blocked", "not ", "could not", "invalid", "unavailable", "mismatch", "partial")
    return "warn" if any(word in str(message).lower() for word in words) else "ok"


def _safe_result(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _setup_initialize_diagnostic(error: Mapping[str, Any]) -> dict[str, Any]:
    """Only the bounded MT5 initialize diagnostic may reach a page."""

    if str(error.get("reason") or "") != "mt5_initialize_refused":
        return {}
    raw = error.get("diagnostic")
    if not isinstance(raw, Mapping) or str(raw.get("operation") or "") != "initialize":
        return {}
    return mt5_failure_diagnostic("initialize", raw.get("code"), raw.get("message")).audit_view()


@dataclass(frozen=True)
class _PendingSetupAttach:
    """A private identity read waiting for the operator's explicit confirmation."""

    server: str
    account_login: int = field(repr=False)
    terminal_key: str
    terminal_path: str = field(repr=False)
    terminal_label: str

    def view(self) -> dict[str, Any]:
        return {
            "server": str(self.server or "not available"),
            "account": mask_account_login(self.account_login),
            "terminal": str(self.terminal_label or "selected terminal"),
            "selected": True,
        }


@dataclass
class WorkstationApp:
    """State and explicit actions for one local LIVE workstation process."""

    wizard: SetupWizard
    version: str = "0.1.0"
    live: Any = None
    mode: ExecutionModeController | None = None
    settings: MT5Settings | None = None
    settings_reason: str = ""
    settings_path: Any = None
    nonce: str = field(default_factory=lambda: secrets.token_urlsafe(18))
    on_event: Callable[[str], None] | None = None
    audit_sink: Any = None
    lock: threading.RLock = field(default_factory=threading.RLock)
    setup_source_factory: Callable[[MT5Settings], Any] | None = None
    mt5_module: Any = None
    terminal_process_lister: Any = None
    terminal_title_lookup: Any = None
    setup_runtime_rebuilder: Callable[[MT5Settings], None] | None = None
    setup_terminal_key: str = ""
    #: Launch refresh is read-only.  It is used only to offer the explicit
    #: quick-start action after a complete saved review matches fresh facts.
    launch_refresh_attempted: bool = False
    launch_review: dict[str, Any] = field(default_factory=dict)
    setup_pending_attach: _PendingSetupAttach | None = field(default=None, repr=False)
    setup_observed_identity: dict[str, Any] = field(default_factory=dict)
    setup_result: dict[str, Any] = field(default_factory=dict)
    #: A refused guided submission remains visible on Strategy. These values are
    #: bounded form strings, never credentials or a browser-supplied profile.
    strategy_draft: dict[str, str] = field(default_factory=dict)
    strategy_draft_blockers: list[dict[str, str]] = field(default_factory=list)
    action_feedback: dict[str, Any] = field(default_factory=dict)
    #: The last local history report is rendered after the POST/redirect.  It
    #: contains only the importer's redacted provenance and coverage facts.
    history_report: dict[str, Any] = field(default_factory=dict)
    history_draft: dict[str, str] = field(default_factory=dict)
    activity: list[dict[str, str]] = field(default_factory=list)
    _setup_terminal_tokens: dict[str, str] = field(default_factory=dict, init=False, repr=False)
    _setup_terminal_token_by_key: dict[str, str] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.settings is None:
            candidate = getattr(getattr(self.wizard, "session", None), "source", None)
            loaded = getattr(candidate, "settings", None)
            if isinstance(loaded, MT5Settings):
                self.settings = loaded
        if self.mode is None:
            self.mode = build_controller(sink=self.audit_sink)

    # -- read models ----------------------------------------------------

    def connected_account_fingerprint(self) -> str:
        live = self.live
        getter = getattr(live, "account_fingerprint", None)
        if callable(getter):
            try:
                result = str(getter() or "")
            except Exception:
                result = ""
            if result:
                return result
        try:
            snapshot = dict(self.wizard.session.view().get("snapshot") or {})
        except Exception:
            return ""
        return str((snapshot.get("account") or {}).get("fingerprint") or "")

    def mode_view(self, blockers: Any = None) -> dict[str, Any]:
        if self.mode is None:
            return default_mode_view()
        return self.mode.view(blockers=blockers or ())

    def quick_start_view(self, live: Mapping[str, Any]) -> dict[str, Any]:
        """Describe the one-button flow without granting any authority."""

        blockers = [dict(item) for item in (live.get("blockers") or ()) if isinstance(item, Mapping)]
        other_blockers = [
            item for item in blockers
            if str(item.get("reason") or "") != "live_authorization_required"
        ]
        worker = getattr(self.live, "session", None)
        matched = bool(
            self.launch_refresh_attempted
            and self.launch_review.get("facts_match")
            and live.get("connected")
            and not live.get("authorized")
            and not live.get("armed")
            and not live.get("running")
            and getattr(worker, "settings", None) == self.settings
            and bool(getattr(worker, "operator_review_valid", False))
        )
        available = bool(
            matched
            and self.settings is not None
            and self.settings.trading_enabled
            and live.get("start_available")
            and not other_blockers
        )
        review = self.launch_review
        risk = self.settings.strategy_view() if self.settings is not None else {}
        risk_summary = " · ".join(
            (
                f"{risk.get('order_volume') or 'not set'} lots",
                f"loss/trade {risk.get('max_loss_per_trade') or 'not set'}",
                f"daily loss {risk.get('max_daily_loss') or 'not set'}",
                f"cost allowance {risk.get('cost_allowance') or 'not set'}",
            )
        )
        return {
            "available": available,
            "matched": matched,
            "account_fingerprint": str(review.get("account", {}).get("fingerprint") or live.get("account_fingerprint") or ""),
            "server": str(review.get("account", {}).get("server") or ""),
            "spec_version": str(review.get("spec_version") or ""),
            "risk_summary": risk_summary,
            "summary": (
                "Saved account and XAUUSD facts match. Start LIVE is your explicit authorization, arming, and execution confirmation."
                if available else
                "Saved account and XAUUSD facts match, but readiness blockers must be resolved."
                if matched else
                "Review the current MT5 account and XAUUSD facts before starting."
            ),
        }

    def live_view(self) -> dict[str, Any]:
        live = self.live
        if live is None:
            return {
                "configured": False,
                "connected": False,
                "authorized": False,
                "armed": False,
                "running": False,
                "ready": False,
                "account_fingerprint": self.connected_account_fingerprint(),
                "blockers": [
                    {
                        "reason": "live_adapter_unavailable",
                        "message": "No LIVE adapter is wired for this workstation.",
                        "hint": "Attach a deployment-approved LIVE adapter before starting execution.",
                    }
                ],
                "authorization": {"state": "AUTHORIZATION_REQUIRED", "confirmation_phrase": "ENABLE LIVE TRADING"},
                "next_signal_sends_real_order": False,
                "start_available": False,
            }
        reader = getattr(live, "view", None)
        if not callable(reader):
            return {
                "configured": True,
                "connected": False,
                "authorized": False,
                "armed": False,
                "running": False,
                "ready": False,
                "account_fingerprint": self.connected_account_fingerprint(),
                "blockers": [
                    {
                        "reason": "live_view_unavailable",
                        "message": "The LIVE execution controller does not provide a safe status view.",
                        "hint": "Do not authorize or start execution until the deployment wiring is repaired.",
                    }
                ],
                "authorization": {"state": "AUTHORIZATION_REQUIRED", "confirmation_phrase": "ENABLE LIVE TRADING"},
                "next_signal_sends_real_order": False,
                "start_available": False,
            }
        try:
            view = _safe_result(reader())
        except Exception:
            view = {}
        if not view:
            view = {
                "configured": True,
                "connected": False,
                "authorized": False,
                "armed": False,
                "running": False,
                "ready": False,
                "blockers": [
                    {
                        "reason": "live_view_unreadable",
                        "message": "LIVE readiness could not be read safely.",
                        "hint": "Reload after repairing the local execution wiring.",
                    }
                ],
            }
        view.setdefault("account_fingerprint", self.connected_account_fingerprint())
        view.setdefault("authorization", self.mode_view())
        view.setdefault("next_signal_sends_real_order", False)
        quick_start = self.quick_start_view(view)
        view["quick_start"] = quick_start
        # Authorization is the expected prompt for the one-button flow.  Every
        # other blocker remains visible and forces BLOCKED/disabled Start.
        view["ui_blockers"] = [
            item for item in (view.get("blockers") or ())
            if not (
                quick_start.get("available")
                and str(item.get("reason") or "") == "live_authorization_required"
            )
        ]
        return sanitize_audit_value(view)

    def strategy_view(self, live: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Safe starter rules, guided choices, and the next concrete action."""

        from ..strategies.m1_trend import STRATEGY_ID, STRATEGY_NAME, load_starter_config

        profile = self.settings if isinstance(self.settings, MT5Settings) else None
        session = getattr(self.live, "session", None)
        blockers: list[dict[str, str]] = []
        if profile is None:
            blockers.append(
                {
                    "reason": "strategy_profile_required",
                    "message": "No non-secret MT5 profile is configured.",
                    "hint": "Open Setup, select the existing terminal, and confirm its masked identity first.",
                }
            )
        elif session is None:
            blockers.append(
                {
                    "reason": "strategy_worker_unavailable",
                    "message": "No starter worker is injected into this workstation.",
                    "hint": "Repair the launcher execution wiring before authorization or Start.",
                }
            )
        else:
            reader = getattr(session, "readiness_blockers", None)
            if callable(reader):
                try:
                    blockers.extend(dict(item) for item in reader() if isinstance(item, Mapping))
                except Exception:
                    blockers.append(
                        {
                            "reason": "strategy_readiness_unavailable",
                            "message": "Starter readiness could not be read.",
                            "hint": "Repair the execution wiring before starting.",
                        }
                    )
        current_live = _safe_result(live if live is not None else self.live_view())
        fields = profile.strategy_view() if profile is not None else {}
        mode = str(profile.mode_value) if profile is not None else "NOT_CONFIGURED"
        session_state: dict[str, Any] = {}
        if session is not None and hasattr(session, "view"):
            try:
                session_state = _safe_result(session.view())
            except Exception:
                session_state = {}
        emergency = dict(session_state.get("emergency_stop") or {})
        review = dict(session_state.get("broker_review") or {})
        snapshot = dict(session_state.get("snapshot") or {})
        # The worker view does not own the observation snapshot; read it from
        # the session as well so the guided form can show account facts without
        # asking the operator to copy them.
        try:
            observation = _safe_result(self.wizard.session.view())
            snapshot = dict(observation.get("snapshot") or snapshot)
        except Exception:
            pass
        account = dict(snapshot.get("account") or {})
        fingerprint = self.connected_account_fingerprint()
        attach_ready = bool(
            self.wizard.session.connected
            and fingerprint
            and review.get("status") == "REVIEWED"
            and not review.get("attach_review_required")
        )
        operator_reviewed = bool(session_state.get("operator_reviewed"))
        guided_blockers: list[dict[str, str]] = [dict(item) for item in self.strategy_draft_blockers]
        if not guided_blockers and profile is not None:
            _config, config_blockers = load_starter_config(profile)
            guided_blockers.extend(dict(item) for item in config_blockers)
            if profile.trading_enabled and not operator_reviewed:
                guided_blockers.append(
                    {
                        "reason": "strategy_operator_review_required",
                        "message": "The guided account and broker review has not been recorded for this worker.",
                        "hint": "Save the guided form after reviewing the current MT5 facts; execution remains blocked.",
                    }
                )
        guided = {
            "fields": [
                {
                    "key": item.key,
                    "label": item.label,
                    "purpose": item.purpose,
                    "where": item.where,
                    "inputmode": item.inputmode,
                }
                for item in GUIDED_FIELDS
            ],
            "values": values_from_profile(profile, self.strategy_draft or None),
            "blockers": sanitize_audit_value(guided_blockers),
            "attach_ready": attach_ready,
            "operator_reviewed": operator_reviewed,
            "account": sanitize_audit_value(account),
            "account_fingerprint": fingerprint,
            "broker_symbol": str((profile.broker_symbol if profile is not None else "") or "XAUUSD"),
        }
        if profile is None:
            next_action = "Open Setup and attach one existing MT5 terminal before configuring the starter."
        elif emergency.get("active"):
            next_action = "Review the emergency-stop reason, then restart AXIOM before starting the starter again."
        elif any(item.get("reason") == "strategy_worker_unavailable" for item in blockers):
            next_action = "Repair the launcher execution wiring so the starter worker is injected; no order path is active."
        elif not current_live.get("connected") or not attach_ready:
            next_action = "Open Setup and attach LIVE, then review the MT5 account and XAUUSD facts on Strategy."
        elif mode == MT5ExecutionMode.TRADING_ENABLED.value and not operator_reviewed:
            next_action = "Resolve the listed guided values, review the current MT5 account and broker facts, and save the guided Strategy form to record operator review before authorization."
        elif guided_blockers:
            next_action = "Complete every missing or invalid value in the guided Strategy form; no order can be sent until it is complete."
        elif mode != MT5ExecutionMode.TRADING_ENABLED.value:
            next_action = "Review the guided Strategy form. Save OBSERVE_ONLY, or explicitly enable trading there before using the separate LIVE controls."
        elif not current_live.get("authorized"):
            next_action = "Open LIVE readiness and authorize the verified account; this sends nothing."
        elif not current_live.get("armed"):
            next_action = "Open LIVE readiness and arm broker authority after review; Start remains separate."
        elif not current_live.get("running"):
            next_action = "Open LIVE readiness and press Start execution explicitly."
        else:
            next_action = "Monitor Strategy and MT5; use Emergency stop immediately if the flow needs to stop."
        return {
            "id": STRATEGY_ID,
            "name": STRATEGY_NAME,
            "performance_status": "UNVALIDATED",
            "fields": fields,
            "guided": guided,
            "blockers": sanitize_audit_value(blockers),
            "mode": mode,
            "connected": bool(current_live.get("connected")),
            "authorized": bool(current_live.get("authorized")),
            "armed": bool(current_live.get("armed")),
            "running": bool(current_live.get("running")),
            "operator_reviewed": operator_reviewed,
            "operator_review": dict(session_state.get("operator_review") or {}),
            "emergency_stop": emergency,
            "last_signal": dict(session_state.get("last_signal") or {}),
            "last_outcome": dict(session_state.get("last_outcome") or {}),
            "last_risk": dict(session_state.get("last_risk") or {}),
            "broker_review": review,
            "next_action": next_action,
            "rules": (
                "Three consecutive completed M1 bid bars: strictly rising closes propose BUY; strictly falling closes propose SELL; otherwise no signal.",
                "Use the current MT5 ask for BUY or bid for SELL and the guided form's fixed lot quantity.",
                "Every entry carries the guided form's broker-side stop and must be echoed by MT5; the saved exit policy is shown below and is required for LIVE.",
            ),
            "external_inputs": (
                "The exact MT5 symbol and read-only symbol_info contract, volume, stop and filling metadata from the explicit attach; AXIOM validates them and does not copy them manually.",
                "At least three completed M1 bid bars plus current bid/ask and spread from that broker.",
                "Commission, swap/rollover, spread and expected slippage needed to review cost_allowance.",
                "Operator-chosen risk limits, position limits, quote-age limit and demo-account validation evidence.",
            ),
        }

    def workstation_view(self) -> dict[str, Any]:
        try:
            session = _safe_result(self.wizard.session.view())
        except Exception:
            session = {"state": "ERROR", "connected": False}
        setup = self.mt5_setup_view() if not bool(session.get("connected")) else self.mt5_setup_view()
        live = self.live_view()
        strategy = self.strategy_view(live=live)
        fingerprint = self.connected_account_fingerprint()
        stages = (
            {
                "number": 1,
                "title": "Select terminal",
                "complete": bool(setup.get("terminals", {}).get("selected_key")),
                "detail": "Choose the one MetaTrader 5 process already running on this workstation.",
                "href": "/setup",
            },
            {
                "number": 2,
                "title": "Attach and verify",
                "complete": bool(session.get("connected")) and bool(fingerprint),
                "detail": "Attach to the existing signed-in account and verify its masked identity. AXIOM does not sign in or switch accounts.",
                "href": "/setup",
            },
            {
                "number": 3,
                "title": "Review LIVE readiness",
                "complete": bool(live.get("connected")) and not [
                    item for item in live.get("blockers", []) if str(item.get("reason")) != "live_authorization_required"
                ],
                "detail": "Read blockers from the exact selected terminal and local execution adapter.",
                "href": "/live",
            },
            {
                "number": 4,
                "title": "Authorize LIVE",
                "complete": bool(live.get("authorized")),
                "detail": "Type the authorization phrase and the masked account fingerprint. Authorization does not arm or start execution.",
                "href": "/live",
            },
            {
                "number": 5,
                "title": "Arm and start",
                "complete": bool(live.get("running")),
                "detail": "Review, arm, then separately start the approved execution session.",
                "href": "/live",
            },
        )
        return {
            "session": session,
            "setup": setup,
            "live": live,
            "strategy": strategy,
            "next_action": strategy.get("next_action", ""),
            "mode": self.mode_view(blockers=live.get("blockers", ())),
            "stages": stages,
        }

    # -- opaque selected-process handling --------------------------------

    def _terminal_choice_token(self, raw_key: Any) -> str:
        key = str(raw_key or "")
        if not key:
            return ""
        token = self._setup_terminal_token_by_key.get(key)
        if token:
            return token
        token = "terminal-" + secrets.token_urlsafe(12)
        while token in self._setup_terminal_tokens:
            token = "terminal-" + secrets.token_urlsafe(12)
        self._setup_terminal_tokens[token] = key
        self._setup_terminal_token_by_key[key] = token
        return token

    def _raw_terminal_choice_key(self, token: Any) -> str:
        return str(self._setup_terminal_tokens.get(str(token or ""), "") or "")

    @staticmethod
    def _private_terminal_candidate(candidate: Any) -> dict[str, Any]:
        if isinstance(candidate, Mapping):
            return dict(candidate)
        return {
            "key": str(getattr(candidate, "key", "") or ""),
            "label": str(getattr(candidate, "label", "") or ""),
            "folder": str(getattr(candidate, "folder", "") or ""),
            "pid": int(getattr(candidate, "pid", 0) or 0),
            "state": str(getattr(candidate, "state", "") or ""),
            "ambiguous": bool(getattr(candidate, "ambiguous", False)),
            "path_known": bool(getattr(candidate, "path_known", False)),
            "selectable": bool(getattr(candidate, "selectable", False)),
            "processes": tuple(getattr(candidate, "processes", ()) or ()),
            "path_key": str(getattr(candidate, "path_key", "") or ""),
            "executable_path": str(getattr(candidate, "executable_path", "") or ""),
        }

    def _safe_terminal_candidate(self, candidate: Mapping[str, Any]) -> dict[str, Any]:
        item = dict(candidate or {})
        processes = tuple(item.get("processes") or ())
        return {
            "key": self._terminal_choice_token(str(item.get("key") or "")),
            "label": str(item.get("label") or item.get("folder") or "MetaTrader 5"),
            "folder": str(item.get("folder") or ""),
            "pid": int(item.get("pid") or 0),
            "state": str(item.get("state") or "unknown"),
            "ambiguous": bool(item.get("ambiguous")),
            "path_known": bool(item.get("path_known", False)),
            "selectable": bool(item.get("selectable")),
            "process_count": len(processes),
        }

    def terminal_choice_view(self) -> dict[str, Any]:
        """Read selected-process evidence without connecting or revealing paths."""

        session = self.wizard.session
        source = getattr(session, "source", None)
        kind = str(getattr(source, "kind", "") or "")
        configured_path = str(getattr(self.settings, "terminal_path", "") or "")
        if kind == "LIVE_TERMINAL":
            reader = getattr(source, "terminals", None)
            try:
                payload = dict(reader() or {}) if callable(reader) else {"candidates": [], "errors": []}
            except Exception:
                payload = {"candidates": [], "errors": [{"reason": "mt5_terminal_probe_failed"}]}
            private = tuple(getattr(source, "_candidates", ()) or ())
            if private:
                payload["candidates"] = [self._private_terminal_candidate(item) for item in private]
            selected_getter = getattr(source, "selected_terminal_key", None)
            payload["selected_key"] = str(
                payload.get("selected_key") or (selected_getter() if callable(selected_getter) else "") or ""
            )
        else:
            try:
                report = discovery_report(
                    configured_path=configured_path,
                    process_lister=self.terminal_process_lister,
                    title_lookup=self.terminal_title_lookup,
                )
                payload = {
                    "candidates": [self._private_terminal_candidate(item) for item in report["candidates"]],
                    "errors": [item.audit_view() for item in report["errors"]],
                    "selected_key": self.setup_terminal_key,
                }
            except Exception:
                payload = {
                    "candidates": [],
                    "errors": [{"reason": "mt5_terminal_probe_failed"}],
                    "selected_key": self.setup_terminal_key,
                }
        raw_candidates = tuple(payload.get("candidates") or ())
        candidates = tuple(self._safe_terminal_candidate(dict(item or {})) for item in raw_candidates)
        payload["candidates"] = candidates
        payload["running"] = tuple(item for item in candidates if int(item.get("process_count") or 0) > 0)
        payload["selected_key"] = self._terminal_choice_token(str(payload.get("selected_key") or ""))
        payload["errors"] = tuple(payload.get("errors") or ())
        payload.pop("configured_path", None)
        payload.pop("ambiguous_paths", None)
        return payload

    def mt5_setup_view(self, terminal_choice: Mapping[str, Any] | None = None) -> dict[str, Any]:
        choice = dict(terminal_choice or self.terminal_choice_view())
        current = self.settings if isinstance(self.settings, MT5Settings) else None
        source = getattr(self.wizard.session, "source", None)
        observation = dict(self.setup_observed_identity or getattr(source, "attach_observation", {}) or {})
        selected = str(choice.get("selected_key") or "")
        selected_label = ""
        for item in tuple(choice.get("candidates") or ()):
            row = dict(item or {})
            if str(row.get("key") or "") == selected:
                selected_label = str(row.get("label") or row.get("folder") or "")
                break
        pending = self.setup_pending_attach
        return {
            "profile": {
                "configured": current is not None,
                "server": str(current.server) if current is not None else "",
                "account": mask_account_login(current.account_login) if current is not None else "not saved",
                "mode": str(current.mode_value) if current is not None else "OBSERVE_ONLY",
            },
            "terminals": choice,
            "selected_terminal": selected_label,
            "observed_identity": observation,
            "pending_identity": pending.view() if pending is not None else {},
            "confirmation_required": pending is not None,
            "settings_reason": str(self.settings_reason or ""),
            "result": dict(self.setup_result or {}),
            "connected": bool(self.wizard.session.connected),
        }

    # -- attach-only Setup ------------------------------------------------

    def _terminal_choice_action(self, action: str, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        session = self.wizard.session
        source = getattr(session, "source", None)
        if session.connected:
            return HTTPStatus.CONFLICT, "/setup", "Disconnect before changing the selected terminal. AXIOM never swaps a process under an open session."
        chooser = getattr(source, "select_terminal", None)
        clearer = getattr(source, "clear_terminal_choice", None)
        if action == "clear-terminal":
            try:
                if callable(clearer):
                    clearer()
                self.setup_terminal_key = ""
                self.setup_pending_attach = None
                self.setup_observed_identity = {}
            except Exception:
                return HTTPStatus.CONFLICT, "/setup", "The selected terminal could not be cleared safely. Nothing connected or changed accounts."
            self._log("terminal selection cleared")
            return HTTPStatus.SEE_OTHER, "/setup", "Selection cleared. Choose one currently running terminal before attaching."
        key = self._raw_terminal_choice_key((form.get("terminal_key") or [""])[0])
        if not key:
            return HTTPStatus.CONFLICT, "/setup", "Terminal not selected. Reload Setup and choose one currently listed terminal."
        try:
            if callable(chooser):
                chooser(key)
                getter = getattr(source, "selected_terminal_key", None)
                self.setup_terminal_key = str(getter() if callable(getter) else key)
            else:
                report = discovery_report(
                    configured_path=str(getattr(self.settings, "terminal_path", "") or ""),
                    process_lister=self.terminal_process_lister,
                    title_lookup=self.terminal_title_lookup,
                )
                if tuple(report.get("errors") or ()):
                    raise ConnectionRefused("mt5_terminal_probe_failed")
                selected = resolve_terminal_choice(tuple(report["candidates"]), key)
                if selected is None:
                    raise ConnectionRefused("mt5_terminal_not_listed")
                self.setup_terminal_key = f"{selected.path_key}#{int(selected.pid or 0)}"
        except (MT5TerminalChoiceRefused, ConnectionRefused) as exc:
            reason = str(getattr(exc, "reason", "") or "mt5_terminal_selection_refused")
            self._log(f"terminal selection refused: {reason}")
            return HTTPStatus.CONFLICT, "/setup", f"Terminal was not selected: {reason}."
        except Exception:
            self._log("terminal selection refused")
            return HTTPStatus.CONFLICT, "/setup", "Terminal was not selected because the running-process check could not be verified."
        self.setup_pending_attach = None
        self.setup_observed_identity = {}
        self._log("terminal selected")
        return HTTPStatus.SEE_OTHER, "/setup", "Terminal selected. Attaching and verification remain separate explicit steps; nothing was authorized, armed, or started."

    def _setup_form_present(self, form: Mapping[str, list[str]]) -> bool:
        return bool((set(form) - {"nonce"}) & (SETUP_CONNECT_FIELDS - {"nonce"}))

    def _setup_selected_terminal_key(self) -> str:
        source = getattr(self.wizard.session, "source", None)
        getter = getattr(source, "selected_terminal_key", None)
        if callable(getter):
            try:
                selected = str(getter() or "")
            except Exception:
                selected = ""
            if selected:
                return selected
        return str(self.setup_terminal_key or "")

    def _setup_source(self, settings: MT5Settings) -> MT5ObservationSource:
        source = self.setup_source_factory(settings) if self.setup_source_factory is not None else MT5ObservationSource(
            settings=settings,
            module=self.mt5_module,
            process_lister=self.terminal_process_lister,
            title_lookup=self.terminal_title_lookup,
        )
        if not isinstance(source, MT5ObservationSource):
            raise TypeError("mt5_setup_source_invalid")
        return source

    def _settings_change_blocker(self) -> str:
        """Fail closed before a profile write when old LIVE authority remains."""

        if self.wizard.session.connected:
            return "Disconnect before changing the connection profile."
        live = self.live
        if live is None:
            return ""
        try:
            view = _safe_result(getattr(live, "view", lambda: {})())
        except Exception:
            return "LIVE execution status is unreadable. Stop and verify it before changing the connection profile."
        if view.get("armed") or view.get("running") or view.get("next_signal_sends_real_order"):
            return "Stop and disarm LIVE execution before changing the connection profile."
        return ""

    def _refresh_setup_environment(self, settings: MT5Settings) -> None:
        environment = self.wizard.environment
        candidates = list(getattr(environment, "terminal_candidates", ()) or ())
        known = {str(getattr(item, "path", "")).replace("\\", "/").lower() for item in candidates}
        path_key = str(settings.terminal_path).replace("\\", "/").lower()
        if path_key not in known:
            candidates.insert(0, EnvironmentTerminalCandidate(path=str(settings.terminal_path), exists=True, origin="settings"))
        self.wizard.environment = replace(
            environment,
            terminal_candidates=tuple(candidates),
            settings_present=True,
            settings_error="",
            settings_server=str(settings.server),
            settings_login_present=bool(settings.account_login),
            settings_has_secret=False,
        )

    def _retire_profile_runtime(self) -> str:
        """Invalidate authority before a replacement settings document is written."""

        live = self.live
        if live is not None:
            invalidator = getattr(live, "invalidate_for_profile_replacement", None)
            if not callable(invalidator):
                return "profile_authority_invalidation_unavailable"
            try:
                if invalidator() is not True:
                    reason = str(getattr(live, "profile_retirement_reason", "") or "")
                    return reason or "profile_authority_invalidation_unavailable"
            except Exception:
                return "profile_authority_invalidation_unavailable"
        if self.mode is not None:
            try:
                self.mode.revoke(reason="setup_profile_changed")
            except Exception:
                return "profile_authority_disarm_unavailable"
        source = getattr(self.wizard.session, "source", None)
        clear = getattr(source, "clear_terminal_choice", None)
        if callable(clear):
            try:
                clear()
            except Exception:
                return "profile_terminal_binding_clear_unavailable"
        self.setup_terminal_key = ""
        self.live = None
        self.setup_pending_attach = None
        self.setup_observed_identity = {}
        reset = getattr(self.wizard, "reset_for_profile_change", None)
        if callable(reset):
            reset()
        return ""

    def _rebuild_profile_runtime(self, settings: MT5Settings) -> str:
        rebuilder = self.setup_runtime_rebuilder
        if rebuilder is None:
            return ""
        try:
            rebuilder(settings)
        except Exception:
            self.live = None
            self._log("profile runtime rebuild unavailable")
            return "profile_runtime_rebuild_unavailable"
        return ""

    def _setup_selected_running_terminal(self) -> tuple[str, Any]:
        key = self._setup_selected_terminal_key()
        if not key:
            raise ConnectionRefused("mt5_terminal_selection_required")
        source = getattr(self.wizard.session, "source", None)
        report = discovery_report(
            configured_path="",
            process_lister=self.terminal_process_lister if self.terminal_process_lister is not None else getattr(source, "process_lister", None),
            title_lookup=self.terminal_title_lookup if self.terminal_title_lookup is not None else getattr(source, "title_lookup", None),
        )
        errors = tuple(report.get("errors") or ())
        if errors:
            first = errors[0]
            raise ConnectionRefused(str(getattr(first, "reason", "") or "mt5_terminal_probe_failed"))
        selected = resolve_terminal_choice(tuple(report["candidates"]), key)
        if selected is None:
            raise ConnectionRefused("mt5_terminal_not_listed")
        return key, selected

    def _observe_setup_existing_identity(self, terminal_key: str, selected: Any) -> ExistingSessionIdentity:
        current = self.settings if isinstance(self.settings, MT5Settings) else None
        if current is None:
            seed = MT5Settings(
                terminal_path=str(selected.executable_path),
                server="AXIOM_ATTACH_ONLY",
                account_login=1,
                mode=MT5ExecutionMode.OBSERVE_ONLY,
            )
        else:
            seed = replace(current, terminal_path=str(selected.executable_path))
        source = self._setup_source(seed)
        try:
            source.select_terminal(terminal_key)
            observer = getattr(source, "observe_existing_selected_identity", None)
            if not callable(observer):
                raise ConnectionRefused("mt5_attach_unavailable")
            identity = observer()
            if not isinstance(identity, ExistingSessionIdentity):
                raise ConnectionRefused("mt5_attach_unavailable")
            return identity
        finally:
            try:
                source.disconnect()
            except Exception:
                pass

    @staticmethod
    def _attach_key(selected: Any) -> str:
        return f"{str(getattr(selected, 'path_key', '') or '')}#{int(getattr(selected, 'pid', 0) or 0)}"

    @staticmethod
    def _identity_matches_settings(identity: ExistingSessionIdentity, settings: MT5Settings) -> bool:
        return int(identity.account_login) == int(settings.account_login) and str(identity.server) == str(settings.server)

    @staticmethod
    def _settings_from_attached_identity(selected: Any, identity: ExistingSessionIdentity) -> MT5Settings | None:
        candidate = MT5Settings(
            terminal_path=str(getattr(selected, "executable_path", "") or ""),
            server=str(identity.server or ""),
            account_login=int(identity.account_login or 0),
            mode=MT5ExecutionMode.OBSERVE_ONLY,
            use_existing_session=True,
        )
        return candidate if candidate.validate().valid else None

    def _record_setup_attach_refusal(
        self,
        reason: str,
        *,
        clear_pending: bool = True,
        observation: Mapping[str, Any] | None = None,
    ) -> None:
        if observation is not None:
            self.setup_observed_identity = dict(observation)
        if clear_pending:
            self.setup_pending_attach = None
        self.setup_result = {"state": "refused", "reason": str(reason or "mt5_attach_refused")}
        self._log(f"attach refused: {self.setup_result['reason']}")

    def _setup_attach_action(self) -> tuple[int, str, str]:
        if self.wizard.session.connected:
            return HTTPStatus.CONFLICT, "/setup", "Disconnect before attaching another terminal identity. AXIOM never swaps a process under an open session."
        try:
            terminal_key, selected = self._setup_selected_running_terminal()
            identity = self._observe_setup_existing_identity(terminal_key, selected)
        except (MT5TerminalChoiceRefused, ConnectionRefused) as exc:
            reason = str(getattr(exc, "reason", "") or "mt5_attach_refused")
            self._record_setup_attach_refusal(reason)
            diagnostic = getattr(exc, "diagnostic", None)
            if diagnostic is not None and hasattr(diagnostic, "audit_view"):
                safe = _setup_initialize_diagnostic({"reason": reason, "diagnostic": diagnostic.audit_view()})
                if safe:
                    self.setup_result["diagnostic"] = safe
            return HTTPStatus.CONFLICT, "/setup", f"The selected terminal was refused ({reason}). AXIOM remains disconnected and unarmed; no login, account switch, or order was attempted."
        except Exception:
            self._record_setup_attach_refusal("mt5_attach_refused")
            return HTTPStatus.CONFLICT, "/setup", "The selected terminal could not be read safely. AXIOM remains disconnected and unarmed; no login, account switch, or order was attempted."
        observation = identity.view()
        self.setup_observed_identity = dict(observation)
        current = self.settings if isinstance(self.settings, MT5Settings) else None
        if current is not None and not self._identity_matches_settings(identity, current):
            self._record_setup_attach_refusal("mt5_saved_identity_mismatch", observation=observation)
            return HTTPStatus.CONFLICT, "/setup", "The selected terminal reports a different saved identity. Change the account inside MetaTrader 5, then attach again. AXIOM did not overwrite the profile, log in, or switch accounts."
        if current is None and self._settings_from_attached_identity(selected, identity) is None:
            self._record_setup_attach_refusal("mt5_attach_identity_invalid", observation=observation)
            return HTTPStatus.CONFLICT, "/setup", "The selected terminal did not report a usable server and account identity. No profile was saved; resolve it inside MetaTrader 5 and attach again."
        self.setup_pending_attach = _PendingSetupAttach(
            server=str(identity.server),
            account_login=int(identity.account_login),
            terminal_key=self._attach_key(selected),
            terminal_path=str(selected.executable_path),
            terminal_label=str(getattr(selected, "label", "") or "selected terminal"),
        )
        self.setup_result = {"state": "attached", "reason": "identity_observed"}
        self._log("masked terminal identity observed")
        return HTTPStatus.SEE_OTHER, "/setup", "AXIOM read the account already open in the selected terminal. Review the masked identity and explicitly confirm it before a profile is saved. Nothing was authorized, armed, started, or sent."

    def _attach_live_adapter(self) -> str:
        """Let a wired adapter adopt the verified observation session, if present."""

        live = self.live
        if live is None:
            return ""
        connector = getattr(live, "connect", None)
        if not callable(connector):
            return " The LIVE adapter is unavailable for this process; no execution can start."
        try:
            result = connector()
        except Exception:
            return " The LIVE adapter did not attach; no execution can start."
        view = _safe_result(getattr(result, "view", lambda: result)()) if result is not None else {}
        if view and not bool(view.get("ok", True)):
            return " The LIVE adapter did not attach; review its readiness blocker before authorizing."
        return ""

    def _setup_confirm_existing_profile(self, current: MT5Settings, pending: _PendingSetupAttach) -> tuple[int, str, str]:
        source = getattr(self.wizard.session, "source", None)
        if not isinstance(source, MT5ObservationSource) or source.settings != current:
            self._record_setup_attach_refusal("mt5_attach_source_unavailable")
            return HTTPStatus.CONFLICT, "/setup", "The saved profile source is unavailable for confirmation. No profile was changed; restart and attach again."
        try:
            source.select_terminal(pending.terminal_key)
        except Exception:
            self._record_setup_attach_refusal("mt5_terminal_selection_lost")
            return HTTPStatus.CONFLICT, "/setup", "The selected terminal could not be revalidated. No profile was changed; select it and attach again."
        view = self.wizard.session.connect()
        if not view.get("connected"):
            error = _safe_result(view.get("error"))
            reason = str(error.get("reason") or "mt5_attach_refused")
            safe = _setup_initialize_diagnostic(error)
            try:
                self.wizard.session.disconnect()
            except Exception:
                pass
            self._record_setup_attach_refusal(reason)
            if safe:
                self.setup_result["diagnostic"] = safe
            return HTTPStatus.SEE_OTHER, "/setup", f"The confirmation recheck was not verified ({reason}). AXIOM left the saved profile unchanged, disconnected, and unarmed; no login or order was attempted."
        self.setup_pending_attach = None
        self.setup_result = {"state": "connected", "reason": "saved_identity_verified"}
        self._log("saved selected-terminal identity verified")
        return HTTPStatus.SEE_OTHER, "/live", "Attached to the already-open selected terminal after a fresh identity recheck. LIVE authorization and Start remain separate." + self._attach_live_adapter()

    def _setup_confirm_new_profile(self, settings: MT5Settings, pending: _PendingSetupAttach) -> tuple[int, str, str]:
        blocker = self._settings_change_blocker()
        if blocker:
            return HTTPStatus.CONFLICT, "/setup", blocker
        if not self.settings_path:
            return HTTPStatus.CONFLICT, "/setup", "This workstation has no local settings location configured, so the confirmed profile was not saved."
        try:
            replacement = self._setup_source(settings)
            replacement.select_terminal(pending.terminal_key)
        except Exception:
            self._record_setup_attach_refusal("mt5_terminal_selection_lost")
            return HTTPStatus.CONFLICT, "/setup", "The selected terminal could not be prepared for the confirmed profile. No settings were changed; attach again after resolving the selection."
        retirement = self._retire_profile_runtime()
        if retirement:
            self.setup_result = {"state": "refused", "reason": retirement}
            self._log(f"profile retirement refused: {retirement}")
            return HTTPStatus.CONFLICT, "/setup", "The prior profile authority could not be retired safely. No settings were changed; resolve the named LIVE authority blocker before trying again."
        try:
            write_settings_file(Path(self.settings_path), settings)
        except Exception:
            self._record_setup_attach_refusal("mt5_settings_write_refused")
            return HTTPStatus.CONFLICT, "/setup", "The confirmed connection profile was not saved. Previous authority remains retired; check local file permissions and attach again."
        self.settings = settings
        self.settings_reason = ""
        try:
            self.wizard.session.replace_source(replacement)
        except Exception:
            try:
                self.wizard.session.disconnect()
                self.wizard.session.replace_source(replacement)
            except Exception:
                self.setup_terminal_key = ""
                self._record_setup_attach_refusal("mt5_attach_source_unavailable")
                return HTTPStatus.CONFLICT, "/setup", "The confirmed profile was saved, but its observation source could not be replaced. AXIOM remains disconnected and unarmed; restart before attaching."
        self.setup_terminal_key = str(replacement.selected_terminal_key() or pending.terminal_key)
        self._refresh_setup_environment(settings)
        runtime = self._rebuild_profile_runtime(settings)
        view = self.wizard.session.connect()
        if not view.get("connected"):
            error = _safe_result(view.get("error"))
            reason = str(error.get("reason") or "mt5_attach_refused")
            safe = _setup_initialize_diagnostic(error)
            try:
                self.wizard.session.disconnect()
            except Exception:
                pass
            self._record_setup_attach_refusal(reason)
            if safe:
                self.setup_result["diagnostic"] = safe
            note = " The LIVE adapter remains unavailable until the deployment wiring is restored." if runtime else ""
            return HTTPStatus.SEE_OTHER, "/setup", f"The confirmed profile was saved, but the final selected-terminal recheck was not verified ({reason}). AXIOM remains disconnected and unarmed; no login or order was attempted.{note}"
        self.setup_pending_attach = None
        self.setup_result = {"state": "connected", "reason": "identity_confirmed", "runtime": runtime or "ready"}
        self._log("new selected-terminal profile verified")
        note = " The LIVE adapter remains unavailable until the deployment wiring is restored." if runtime else ""
        return HTTPStatus.SEE_OTHER, "/live", "Attached to the account already open in the selected terminal after explicit identity confirmation. LIVE authorization and Start remain separate." + self._attach_live_adapter() + note

    def _setup_confirm_attach_action(self) -> tuple[int, str, str]:
        pending = self.setup_pending_attach
        if pending is None:
            return HTTPStatus.CONFLICT, "/setup", "Attach to one selected already-running terminal first. AXIOM will not save a profile without a fresh masked identity readback."
        if self.wizard.session.connected:
            self._record_setup_attach_refusal("mt5_terminal_already_connected")
            return HTTPStatus.CONFLICT, "/setup", "Disconnect before confirming another terminal identity. AXIOM never swaps a process under an open session."
        try:
            terminal_key, selected = self._setup_selected_running_terminal()
        except (MT5TerminalChoiceRefused, ConnectionRefused) as exc:
            self._record_setup_attach_refusal(str(getattr(exc, "reason", "") or "mt5_terminal_selection_lost"))
            return HTTPStatus.CONFLICT, "/setup", "The selected terminal could not be revalidated. No profile was saved; select it again and make a new attach request."
        if self._attach_key(selected) != pending.terminal_key:
            self._record_setup_attach_refusal("mt5_attach_identity_changed")
            return HTTPStatus.CONFLICT, "/setup", "The selected terminal process changed after the attach read. No profile was saved; select the intended terminal and attach again."
        try:
            identity = self._observe_setup_existing_identity(terminal_key, selected)
        except Exception:
            self._record_setup_attach_refusal("mt5_attach_refused")
            return HTTPStatus.CONFLICT, "/setup", "The confirmation attach could not be completed safely. AXIOM remains disconnected and unarmed; no profile was saved."
        observation = identity.view()
        self.setup_observed_identity = dict(observation)
        if str(identity.server) != pending.server or int(identity.account_login) != int(pending.account_login):
            self._record_setup_attach_refusal("mt5_attach_identity_changed", observation=observation)
            return HTTPStatus.CONFLICT, "/setup", "The selected terminal identity changed after the attach read. No profile was saved; attach again and confirm a fresh masked identity."
        current = self.settings if isinstance(self.settings, MT5Settings) else None
        if current is not None:
            if not self._identity_matches_settings(identity, current):
                self._record_setup_attach_refusal("mt5_saved_identity_mismatch", observation=observation)
                return HTTPStatus.CONFLICT, "/setup", "The selected terminal reports a different saved identity. Change the account inside MetaTrader 5, then attach again. AXIOM did not overwrite the profile, log in, or switch accounts."
            return self._setup_confirm_existing_profile(current, pending)
        settings = self._settings_from_attached_identity(selected, identity)
        if settings is None:
            self._record_setup_attach_refusal("mt5_attach_identity_invalid", observation=observation)
            return HTTPStatus.CONFLICT, "/setup", "The selected terminal did not report a usable server and account identity. No profile was saved; resolve it inside MetaTrader 5 and attach again."
        return self._setup_confirm_new_profile(settings, pending)

    def _setup_connect_action(self, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        if set(form) - SETUP_ATTACH_FIELDS or any(not isinstance(values, (list, tuple)) or len(values) != 1 for values in form.values()):
            return HTTPStatus.BAD_REQUEST, "/setup", "The Setup attach form is invalid. AXIOM accepts no server, account, password, vault, or account-switch fields here."
        intent = str((form.get("setup_intent") or [""])[0]).strip().lower()
        confirmation = str((form.get("attach_confirmation") or [""])[0])
        if intent == "attach":
            if "attach_confirmation" in form:
                return HTTPStatus.BAD_REQUEST, "/setup", "The attach request is invalid. Review identity only after AXIOM reads it from the selected terminal."
            return self._setup_attach_action()
        if intent == "confirm":
            if confirmation != "1":
                return HTTPStatus.CONFLICT, "/setup", "Tick the explicit identity confirmation before AXIOM can save a non-secret profile."
            return self._setup_confirm_attach_action()
        return HTTPStatus.BAD_REQUEST, "/setup", "Choose Attach to read the existing terminal identity or Confirm to verify it. No profile was saved and no login was attempted."

    # -- Guided starter setup -------------------------------------------

    def _guided_context_blockers(self, current: MT5Settings) -> tuple[list[dict[str, str]], dict[str, Any]]:
        """Return fresh, redacted attach/review facts or safe refusal reasons."""

        blockers: list[dict[str, str]] = []
        session = self.wizard.session
        observation = _safe_result(session.view())
        snapshot = dict(observation.get("snapshot") or {})
        account = dict(snapshot.get("account") or {})
        fingerprint = self.connected_account_fingerprint()
        if not session.connected:
            blockers.append(
                {
                    "reason": "strategy_attach_required",
                    "message": "Attach the selected existing MT5 terminal before using the guided form.",
                    "hint": "Use Setup; AXIOM will not save broker facts or enable execution while disconnected.",
                }
            )
        live = self.live_view()
        if not live.get("connected"):
            blockers.append(
                {
                    "reason": "strategy_live_attach_required",
                    "message": "The LIVE adapter must adopt the attached terminal before broker facts can be reviewed.",
                    "hint": "Attach from Setup and review Strategy; no order is sent by attaching.",
                }
            )

        # Do not rely on a stale page snapshot when deciding whether a profile
        # can be replaced. This is a read-only status read; it never logs in,
        # changes the account, arms, or sends. Raw login remains local to this
        # check and is never added to the browser account mapping.
        fresh_status = None
        if session.connected:
            try:
                terminal = session.market_data_source()
                if terminal is not None:
                    fresh_status = terminal.status()
            except Exception:
                fresh_status = None
            if fresh_status is None:
                blockers.append(
                    {
                        "reason": "strategy_account_facts_unavailable",
                        "message": "MT5 could not provide a fresh account identity for guided setup.",
                        "hint": "Reconnect the intended existing terminal and review it again.",
                    }
                )
            else:
                try:
                    fresh_login = int(getattr(fresh_status, "account_login", 0) or 0)
                    fresh_server = str(getattr(fresh_status, "account_server", "") or "")
                except (TypeError, ValueError):
                    fresh_login, fresh_server = 0, ""
                expected_fingerprint = account_fingerprint(current.account_login)
                fresh_fingerprint = account_fingerprint(fresh_login)
                if (
                    fresh_login != current.account_login
                    or fresh_server != current.server
                    or not fresh_fingerprint
                    or fresh_fingerprint != expected_fingerprint
                    or (fingerprint and fingerprint != fresh_fingerprint)
                ):
                    blockers.append(
                        {
                            "reason": "strategy_account_identity_changed",
                            "message": "The freshly read MT5 account no longer matches the saved terminal identity.",
                            "hint": "Change the account inside MT5 if needed, then disconnect and attach again.",
                        }
                    )
                if not bool(getattr(fresh_status, "connected", False)) or not bool(getattr(fresh_status, "terminal_connected", False)):
                    blockers.append(
                        {
                            "reason": "strategy_terminal_not_connected",
                            "message": "The selected terminal is no longer connected to its broker.",
                            "hint": "Reconnect inside MT5 and attach again; no profile was changed.",
                        }
                    )
                account = {
                    "server": fresh_server,
                    "currency": str(getattr(fresh_status, "account_currency", "") or ""),
                    "leverage": getattr(fresh_status, "leverage", None),
                    "trade_mode": str(getattr(fresh_status, "trade_mode_name", "") or ""),
                    "margin_mode": str(getattr(fresh_status, "margin_mode_name", "") or ""),
                }
                fingerprint = fresh_fingerprint

        worker = getattr(self.live, "session", None)
        worker_view: dict[str, Any] = {}
        if worker is not None:
            refresher = getattr(worker, "refresh_broker_review", None)
            if callable(refresher):
                try:
                    refresher()
                except Exception:
                    blockers.append(
                        {
                            "reason": "strategy_broker_review_failed",
                            "message": "The current MT5 broker review could not be refreshed.",
                            "hint": "Reconnect and review the XAUUSD facts again; no profile was changed.",
                        }
                    )
            if callable(getattr(worker, "view", None)):
                try:
                    worker_view = _safe_result(worker.view())
                except Exception:
                    worker_view = {}
        review = dict(worker_view.get("broker_review") or {})
        if (
            (review.get("status") != "REVIEWED" or review.get("attach_review_required"))
            and (current.reviewed_account or current.reviewed_spec_version)
        ):
            # Submitting the guided form is the operator's explicit request to
            # review changed facts.  Start a new review cycle instead of letting
            # the old saved binding permanently block that recovery.
            begin = getattr(worker, "begin_broker_review", None)
            if callable(begin):
                try:
                    begin(reuse_saved_review=False)
                    worker_view = _safe_result(worker.view())
                    review = dict(worker_view.get("broker_review") or {})
                except Exception:
                    blockers.append(
                        {
                            "reason": "strategy_broker_rereview_failed",
                            "message": "The changed MT5 facts could not be prepared for a new guided review.",
                            "hint": "Reconnect and review the account and XAUUSD facts again.",
                        }
                    )
        if review.get("status") != "REVIEWED" or review.get("attach_review_required"):
            blockers.append(
                {
                    "reason": "strategy_broker_attach_review_required",
                    "message": "A valid, current MT5 XAUUSD symbol review is required before guided setup can be saved.",
                    "hint": "Attach LIVE and review the displayed broker facts; unavailable metadata is never invented.",
                }
            )
        return blockers, account

    def _guided_refusal(
        self,
        values: Mapping[str, str],
        blockers: list[dict[str, str]] | tuple[dict[str, str], ...],
        message: str,
    ) -> tuple[int, str, str]:
        self.strategy_draft = {key: str(value) for key, value in values.items() if key in GUIDED_FORM_KEYS and key != "nonce"}
        self.strategy_draft_blockers = [dict(item) for item in blockers]
        self._log("guided starter setup refused")
        detail = " ".join(str(item.get("message") or "") for item in blockers if item.get("message"))
        return HTTPStatus.CONFLICT, "/strategy", message + ((" " + detail) if detail else "")

    def _save_guided_strategy_action(self, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        current = self.settings if isinstance(self.settings, MT5Settings) else None
        binding_note = ""
        try:
            values = submitted_values(form)
        except GuidedSetupError as exc:
            return self._guided_refusal({}, exc.blockers, exc.message)
        if current is None:
            return self._guided_refusal(
                values,
                [{"reason": "strategy_profile_required", "message": "Confirm an existing MT5 identity in Setup before using the guided form.", "hint": ""}],
                "The guided form needs a confirmed terminal profile.",
            )
        if str(values.get("mode") or "").upper() == MT5ExecutionMode.TRADING_ENABLED.value:
            worker = getattr(self.live, "session", None)
            if not callable(getattr(worker, "mark_operator_reviewed", None)):
                return self._guided_refusal(
                    values,
                    [{"reason": "strategy_operator_review_unavailable", "message": "The starter worker cannot record the required guided review; trading-enabled setup was refused.", "hint": "Use the stock launcher wiring; no profile was changed."}],
                    "Guided setup was refused safely.",
                )
        context_blockers, account = self._guided_context_blockers(current)
        try:
            candidate = validate_guided_form(current, values, account=account)
            expected_symbol = current.broker_symbol.strip() or "XAUUSD"
            if candidate.broker_symbol != expected_symbol or candidate.broker_symbol != "XAUUSD":
                raise GuidedSetupError(
                    ({"reason": "strategy_broker_symbol_changed", "message": "This starter accepts only the reviewed exact XAUUSD symbol; AXIOM will not guess or substitute a symbol.", "hint": ""},)
                )
            if context_blockers:
                raise GuidedSetupError(tuple(context_blockers))
            # Persist the same fresh facts that the operator just reviewed.  Do
            # this without calling mark_operator_reviewed: the existing
            # post-rebuild review check must retain its current failure semantics.
            worker = getattr(self.live, "session", None)
            broker_review = getattr(worker, "broker_review", None)
            terminal = self.wizard.session.market_data_source()
            fresh_status = terminal.status() if terminal is not None else None
            reviewed_account = account_binding_from_status(fresh_status)
            reviewed_spec = str(getattr(broker_review, "spec_version", "") or "")
            actual_fingerprint = self.connected_account_fingerprint()
            if (
                not reviewed_spec
                or not actual_fingerprint
                or (reviewed_account and reviewed_account.get("fingerprint") != actual_fingerprint)
                or getattr(broker_review, "valid", False) is not True
            ):
                raise GuidedSetupError(
                    ({"reason": "strategy_review_binding_incomplete", "message": "The fresh account and XAUUSD review is incomplete; the guided profile was not saved.", "hint": "Reattach and review all required MT5 facts again."},)
                )
            if account_binding_complete(reviewed_account):
                candidate = replace(
                    candidate,
                    reviewed_account=reviewed_account,
                    reviewed_spec_version=reviewed_spec,
                )
            else:
                # Do not turn an unavailable optional/legacy account field into
                # a reusable fact.  The reviewed risk choices can still be saved;
                # the next launch will require a complete fresh binding.
                candidate = replace(candidate, reviewed_account={}, reviewed_spec_version="")
                binding_note = " The profile has no reusable account/spec binding; a complete fresh guided review is required before quick start."
            if not candidate.validate().valid:
                raise GuidedSetupError(
                    ({"reason": "strategy_review_binding_invalid", "message": "The reviewed profile could not be saved safely.", "hint": ""},)
                )
        except GuidedSetupError as exc:
            # Include attach/review failures and every form error in one response.
            combined = list(context_blockers) + [dict(item) for item in exc.blockers]
            unique = list({str(item.get("reason")): item for item in combined}.values())
            return self._guided_refusal(values, unique, "Guided setup was refused; nothing was authorized, armed, started, or sent.")
        except Exception:
            return self._guided_refusal(
                values,
                [{"reason": "strategy_review_binding_unavailable", "message": "The fresh review binding could not be read; the guided profile was not saved.", "hint": ""}],
                "Guided setup was refused safely; nothing was authorized, armed, started, or sent.",
            )
        if not self.settings_path:
            return self._guided_refusal(values, [{"reason": "strategy_settings_path_unavailable", "message": "No local settings location is configured; the guided profile was not saved.", "hint": ""}], "Guided setup was refused safely.")
        try:
            terminal_key, selected = self._setup_selected_running_terminal()
            if normalise_terminal_path(current.terminal_path) != normalise_terminal_path(selected.executable_path):
                raise ConnectionRefused("mt5_terminal_path_mismatch")
            replacement = self._setup_source(candidate)
            replacement.select_terminal(terminal_key)
        except Exception:
            return self._guided_refusal(values, [{"reason": "strategy_terminal_revalidation_failed", "message": "The selected terminal could not be revalidated; the profile was not changed.", "hint": "Select and attach the intended existing terminal again."}], "Guided setup was refused safely.")

        # The old adapter and worker must lose authority before the profile is
        # replaced. replace_source() itself remains connected-session refusing;
        # this explicit disconnect is the only supported guided transition.
        retirement = self._retire_profile_runtime()
        if retirement:
            return self._guided_refusal(values, [{"reason": retirement, "message": "Prior LIVE authority could not be retired; the profile was not changed.", "hint": "Stop and disarm LIVE, then try again."}], "Guided setup was refused safely.")
        try:
            self.wizard.session.disconnect()
        except Exception:
            return self._guided_refusal(values, [{"reason": "strategy_observation_disconnect_failed", "message": "The old observation session could not be disconnected; the profile was not changed.", "hint": ""}], "Guided setup was refused safely.")
        try:
            write_settings_file(Path(self.settings_path), candidate)
        except Exception:
            return self._guided_refusal(values, [{"reason": "strategy_settings_write_refused", "message": "The guided profile could not be written; previous authority remains retired and no order can be sent.", "hint": "Check local file permissions and attach again."}], "Guided setup was not saved.")
        self.settings = candidate
        self.settings_reason = ""
        try:
            self.wizard.session.replace_source(replacement)
        except Exception:
            self.setup_terminal_key = ""
            return HTTPStatus.CONFLICT, "/strategy", "The guided profile was saved, but the observation source could not be replaced. AXIOM is disconnected and unarmed; restart and attach again."
        self.setup_terminal_key = str(replacement.selected_terminal_key() or terminal_key)
        self._refresh_setup_environment(candidate)
        runtime = self._rebuild_profile_runtime(candidate)
        view = self.wizard.session.connect()
        if not view.get("connected"):
            self.setup_pending_attach = None
            return HTTPStatus.SEE_OTHER, "/strategy", "The guided profile was saved, but the final selected-terminal attach was not verified. AXIOM is disconnected and unarmed; no order was sent."
        self.setup_pending_attach = None
        self.strategy_draft = {}
        self.strategy_draft_blockers = []
        self._log(f"guided starter profile saved: {candidate.mode_value}")
        note = " The LIVE adapter could not be rebuilt; no execution path is active." if runtime else ""
        attach_note = self._attach_live_adapter()
        review_note = ""
        if candidate.trading_enabled:
            worker = getattr(self.live, "session", None)
            marker = getattr(worker, "mark_operator_reviewed", None)
            review_result: Mapping[str, Any] = {}
            if callable(marker):
                try:
                    review_result = _safe_result(marker(account_fingerprint=self.connected_account_fingerprint()))
                except Exception:
                    review_result = {}
            if not review_result.get("ok"):
                # A trading-enabled profile without a review binding must not
                # leave an embedding worker able to authorize or start. Retire
                # the new wiring and leave only the read-only observation page.
                try:
                    live = self.live
                    if live is not None:
                        stopper = getattr(live, "stop_session", None)
                        if callable(stopper):
                            stopper(reason="guided_operator_review_unavailable", close=True)
                        disconnector = getattr(live, "disconnect", None)
                        if callable(disconnector):
                            disconnector(reason="guided_operator_review_unavailable")
                    self.wizard.session.disconnect()
                except Exception:
                    pass
                self.live = None
                if self.mode is not None:
                    try:
                        self.mode.revoke(reason="guided_operator_review_unavailable")
                    except Exception:
                        pass
                review_note = " The operator review could not be bound to the fresh account and broker facts; the new LIVE wiring was disabled and no order can be sent."
            message = "Guided setup saved with TRADING_ENABLED. This declares capability only: authorization, arming, and Start remain separate, and no order was sent."
        else:
            message = "Guided setup saved in OBSERVE_ONLY. No trading capability, authorization, arming, Start, or order was enabled."
        return HTTPStatus.SEE_OTHER, "/strategy", message + note + attach_note + review_note + binding_note

    # -- LIVE controls ---------------------------------------------------

    def _quick_start_action(self) -> tuple[int, str, str]:
        """Run the explicit one-button flow after a completely fresh review."""

        live = self.live
        if live is None:
            return HTTPStatus.CONFLICT, "/live", "No LIVE adapter is wired. Nothing was authorized, armed, started, or sent."
        if not self.launch_refresh_attempted or not self.launch_review.get("facts_match"):
            return HTTPStatus.CONFLICT, "/live", "The saved account and XAUUSD facts have not passed a fresh launch review. Review Setup and Strategy again; nothing was sent."
        if live.authorized or live.armed or live.execution_session_running():
            return HTTPStatus.CONFLICT, "/live", "LIVE authority is already in use. Use the separate Stop or LIVE controls; no order was sent."
        try:
            # Re-adopt and re-read immediately before the explicit action.  A
            # matching launch screenshot is never sufficient by itself.
            attached = live.connect()
            attached_view = _safe_result(getattr(attached, "view", lambda: attached)()) if attached is not None else {}
            if not attached_view.get("ok", False):
                return HTTPStatus.CONFLICT, "/live", str(attached_view.get("message") or "The fresh LIVE attach was refused. Nothing was authorized, armed, started, or sent.")
            worker = getattr(live, "session", None)
            if (
                not isinstance(self.settings, MT5Settings)
                or getattr(worker, "settings", None) != self.settings
                or not bool(getattr(worker, "operator_review_valid", False))
            ):
                return HTTPStatus.CONFLICT, "/live", "The fresh account or XAUUSD facts no longer match the saved review. Review Setup and Strategy again; nothing was authorized, armed, started, or sent."
            blockers = live.readiness(include_authorization=False)
            if blockers:
                first = blockers[0]
                return HTTPStatus.CONFLICT, "/live", f"LIVE readiness is blocked ({first.reason}). Nothing was authorized, armed, started, or sent."
            fingerprint = live.account_fingerprint()
            if not fingerprint:
                return HTTPStatus.CONFLICT, "/live", "The fresh MT5 account identity is unavailable. Nothing was authorized, armed, started, or sent."
            # The button itself is the explicit confirmation.  The existing
            # methods still perform their phrase, identity, readiness, gate,
            # router, and order-submission checks; no browser value is trusted.
            authorized = live.authorize(
                confirmation=LIVE_CONFIRMATION_PHRASE,
                account_fingerprint=fingerprint,
            )
            auth_view = _safe_result(getattr(authorized, "view", lambda: authorized)())
            if not auth_view.get("ok", False):
                return HTTPStatus.CONFLICT, "/live", str(auth_view.get("message") or "LIVE authorization was refused. Nothing was armed, started, or sent.")
            armed = live.arm(
                confirmation=LIVE_CONFIRMATION_PHRASE,
                account_fingerprint=fingerprint,
                reviewed=True,
            )
            arm_view = _safe_result(getattr(armed, "view", lambda: armed)())
            if not arm_view.get("ok", False):
                return HTTPStatus.CONFLICT, "/live", str(arm_view.get("message") or "LIVE arming was refused. Start was not attempted and nothing was sent.")
            started = live.start_session()
            start_view = _safe_result(getattr(started, "view", lambda: started)())
            ok = bool(start_view.get("ok", False))
            message = str(start_view.get("message") or ("LIVE started." if ok else "LIVE Start was refused. Nothing was sent."))
            self._log(f"LIVE quick start: {'accepted' if ok else 'refused'}")
            return (HTTPStatus.SEE_OTHER if ok else HTTPStatus.CONFLICT), "/live", message
        except Exception:
            self._log("LIVE quick start refused safely")
            return HTTPStatus.CONFLICT, "/live", "The quick-start review or LIVE transition was refused safely. Nothing was sent."

    def _history_output_root(self) -> Path:
        """Local export root; never a browser-supplied path."""

        base = Path(self.settings_path).parent if self.settings_path else Path.cwd()
        return base / "data" / "history"

    def _history_import_action(self, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        from ..brokers.mt5.history_import import (
            HistoryImportRefused,
            import_xauusd_history,
        )

        if set(form) - {"nonce", "start", "end"}:
            return HTTPStatus.BAD_REQUEST, "/history", "History import accepts only UTC start and end. Symbol, account, profile, and output path are server-controlled."
        start = self._field(form, "start")
        end = self._field(form, "end")
        self.history_draft = {"start": start, "end": end}
        try:
            report = import_xauusd_history(
                self.wizard.session,
                self._history_output_root(),
                start,
                end,
            )
        except HistoryImportRefused as exc:
            self.history_report = exc.view()
            self._log(f"history import refused: {exc.reason}")
            return (
                HTTPStatus.CONFLICT,
                "/history",
                f"History import refused ({exc.reason}). No account, setting, or order was changed; use the manual-export fallback shown below.",
            )
        except Exception:
            self.history_report = {
                "ok": False,
                "status": "REFUSED",
                "reason": "history_import_failed",
                "hint": "No dataset was written. Use the manual-export fallback; no account, setting, or order was changed.",
            }
            self._log("history import failed safely")
            return HTTPStatus.CONFLICT, "/history", "History import failed safely. No dataset was written and no order was sent."
        self.history_report = report
        status = str(report.get("status") or "PARTIAL")
        message = (
            f"{status} XAUUSD history import: {report.get('coverage', {}).get('bars', {}).get('received', 0)} M1 bars and "
            f"{report.get('coverage', {}).get('ticks', {}).get('received', 0)} bid/ask ticks. "
            + ("Coverage gaps and manual-export fallback are shown below." if status != "COMPLETE" else "Local digests are shown below.")
        )
        self._log(f"history import: {status}")
        return HTTPStatus.SEE_OTHER, "/history", message

    def _field(self, form: Mapping[str, list[str]], name: str) -> str:
        raw = form.get(name) or [""]
        return str(raw[0] if raw else "").strip()

    def _workflow_action(self, name: str, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        live = self.live
        if live is None:
            return HTTPStatus.CONFLICT, "/live", "No LIVE adapter is wired for this workstation. Nothing was authorized, armed, started, or sent."
        try:
            if name == "authorize-live":
                method = getattr(live, "authorize", None)
                result = method(
                    confirmation=self._field(form, "confirmation"),
                    account_fingerprint=self._field(form, "account_confirmation"),
                ) if callable(method) else None
            elif name == "revoke-live":
                method = getattr(live, "revoke_authorization", None)
                result = method(reason="operator_revoked_live") if callable(method) else None
            elif name == "arm-live":
                method = getattr(live, "arm", None)
                result = method(
                    confirmation=self._field(form, "confirmation"),
                    account_fingerprint=self._field(form, "account_confirmation"),
                    reviewed=self._field(form, "reviewed") == "yes",
                ) if callable(method) else None
            elif name == "start-live":
                if self._field(form, "quick_start") == "1":
                    return self._quick_start_action()
                method = getattr(live, "start_session", None)
                result = method() if callable(method) else None
            elif name == "stop-live":
                method = getattr(live, "stop_session", None)
                result = method(reason="operator_stop", close=False) if callable(method) else None
            elif name == "emergency-stop":
                session = getattr(live, "session", None)
                method = getattr(session, "emergency_stop", None)
                if callable(method):
                    result = method(reason="operator_emergency_stop")
                else:
                    # A non-worker injected session still gets the same safe
                    # authority revocation, without a position-close action.
                    method = getattr(live, "stop_session", None)
                    result = method(reason="operator_emergency_stop", close=False) if callable(method) else None
            else:
                return HTTPStatus.NOT_FOUND, "/live", "Unknown LIVE action."
        except Exception:
            self._log(f"LIVE action refused: {name}")
            return HTTPStatus.CONFLICT, "/live", "The LIVE action was refused safely. Nothing was sent."
        view = _safe_result(getattr(result, "view", lambda: result)()) if result is not None else {}
        if name == "revoke-live":
            message = str(view.get("message") or "LIVE authorization was withdrawn and broker authority was disarmed. No order can be sent until a new explicit authorization and Start.")
            self._log("LIVE authorization revoked")
            return HTTPStatus.SEE_OTHER, "/live", message
        if name == "emergency-stop":
            self._log("emergency stop: local authority revoked")
            return HTTPStatus.SEE_OTHER, "/live", "Emergency stop revoked local broker authority. No broker position was closed or changed; review the reason before restarting."
        ok = bool(view.get("ok", False))
        message = str(view.get("message") or ("LIVE action completed." if ok else "The LIVE action was refused. Nothing was sent."))
        self._log(f"LIVE {name}: {'accepted' if ok else str(view.get('reason') or 'refused')}")
        return (HTTPStatus.SEE_OTHER if ok else HTTPStatus.CONFLICT), "/live", message

    def _disconnect_action(self) -> tuple[int, str, str]:
        live = self.live
        if live is not None:
            method = getattr(live, "disconnect", None)
            if callable(method):
                try:
                    method(reason="operator_disconnect")
                except Exception:
                    self._log("LIVE adapter disconnect refused")
        try:
            self.wizard.session.disconnect()
        except Exception:
            return HTTPStatus.CONFLICT, "/setup", "The observation session could not be disconnected safely. LIVE authority has been revoked; no order can be sent."
        if self.mode is not None:
            self.mode.revoke(reason="operator_disconnect")
        self._log("terminal disconnected")
        return HTTPStatus.SEE_OTHER, "/", "Disconnected. AXIOM will not reconnect automatically, and no order can be sent."

    # -- action dispatch -------------------------------------------------

    def act(self, action: str, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        if action not in POST_ACTIONS:
            return HTTPStatus.NOT_FOUND, "/", "Unknown action."
        if str((form.get("nonce") or [""])[0]) != self.nonce:
            return HTTPStatus.FORBIDDEN, "/", "This form is stale; reload the page and try again."
        setup_connect = action == "connect" and self._setup_form_present(form)
        credential_fields = set(form) & CREDENTIAL_FIELDS
        setup_fields = (set(form) - {"nonce"}) & (SETUP_CONNECT_FIELDS - {"nonce"})
        if credential_fields:
            return HTTPStatus.BAD_REQUEST, "/setup", "This workstation never accepts passwords, account identifiers, server names, vault data, or browser-declared profiles. Change an account inside MetaTrader 5, then attach again."
        if setup_fields and not setup_connect:
            return HTTPStatus.BAD_REQUEST, "/setup", "Setup attach fields are accepted only by the explicit Attach or Confirm action."
        with self.lock:
            try:
                result = self._dispatch(action, form)
            except Exception:
                self._log(f"action failed safely: {action}")
                result = HTTPStatus.INTERNAL_SERVER_ERROR, "/", "The action failed safely. Nothing was sent."
            self._record_feedback(action, result)
            return result

    def _dispatch(self, action: str, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        if action in {"select-terminal", "clear-terminal"}:
            return self._terminal_choice_action(action, form)
        if action == "connect":
            if self._setup_form_present(form):
                return self._setup_connect_action(form)
            return HTTPStatus.BAD_REQUEST, "/setup", "Use Setup to select a terminal and explicitly attach to the account already open in MetaTrader 5."
        if action == "disconnect":
            return self._disconnect_action()
        if action == "save-strategy":
            return self._save_guided_strategy_action(form)
        if action == "import-history":
            return self._history_import_action(form)
        return self._workflow_action(action, form)

    def _record_feedback(self, action: str, result: tuple[int, str, str]) -> None:
        status, path, message = result
        if not message:
            self.action_feedback = {}
            return
        target = path if path in GET_ROUTES else "/"
        tone = "error" if int(status) >= 400 else _feedback_tone(int(status), message)
        # Refused guided forms stay on Strategy with their draft and all
        # validation messages. Other refusals likewise remain visible on their
        # named route instead of disappearing into a generic error page.
        self.action_feedback = {"path": target, "action": action, "tone": tone, "message": str(message)}

    def _log(self, event: str) -> None:
        entry = {"event": str(event)[:180], "at": "this session"}
        self.activity.append(entry)
        self.activity[:] = self.activity[-40:]
        if self.on_event is not None:
            try:
                self.on_event(entry["event"])
            except Exception:
                pass

    # -- rendering -------------------------------------------------------

    def page(self, path: str, query: Mapping[str, Any] | None = None) -> tuple[int, str]:
        del query
        route = GET_ROUTES.get(path)
        if route is None:
            return HTTPStatus.NOT_FOUND, _render_document(self, "Route unavailable", "unavailable", {})
        key, title = route
        with self.lock:
            feedback = {}
            if self.action_feedback.get("path") == path:
                feedback = dict(self.action_feedback)
                self.action_feedback = {}
            return HTTPStatus.OK, _render_document(self, title, key, feedback)


# -- HTML presentation -------------------------------------------------------


def _e(value: Any) -> str:
    return escape(str(value if value is not None else ""), quote=True)


def _form(app: WorkstationApp, action: str, body: str, *, tone: str = "") -> str:
    return (
        f'<form class="action-form {_e(tone)}" method="post" action="/actions/{_e(action)}">'
        f'<input type="hidden" name="nonce" value="{_e(app.nonce)}">{body}</form>'
    )


def _button(label: str, *, kind: str = "primary", disabled: bool = False) -> str:
    disabled_attribute = " disabled" if disabled else ""
    return f'<button class="button {_e(kind)}" type="submit"{disabled_attribute}>{_e(label)}</button>'


def _blockers(items: Any) -> str:
    rows = []
    for item in items or ():
        row = dict(item or {}) if isinstance(item, Mapping) else {}
        reason = _e(row.get("reason") or "check_required")
        message = _e(row.get("message") or "A required check is unavailable.")
        hint = _e(row.get("hint") or "")
        rows.append(f'<li><strong>{reason}</strong><span>{message}</span>{("<small>" + hint + "</small>") if hint else ""}</li>')
    return "<ul class=\"blockers\">" + "".join(rows) + "</ul>" if rows else '<p class="muted">No blockers reported.</p>'


def _identity(identity: Mapping[str, Any] | None) -> str:
    value = dict(identity or {})
    if not value:
        return '<p class="muted">No terminal identity has been read yet.</p>'
    return (
        '<dl class="facts">'
        f'<div><dt>Terminal</dt><dd>{_e(value.get("terminal") or "selected terminal")}</dd></div>'
        f'<div><dt>Broker server</dt><dd>{_e(value.get("server") or "not available")}</dd></div>'
        f'<div><dt>Account</dt><dd>{_e(value.get("account") or "not available")}</dd></div>'
        "</dl>"
    )


def _feedback(feedback: Mapping[str, Any]) -> str:
    if not feedback:
        return ""
    tone = _e(feedback.get("tone") or "ok")
    return f'<section class="notice {tone}"><strong>{"Action complete" if tone == "ok" else "Action needs attention"}</strong><p>{_e(feedback.get("message"))}</p></section>'


def _render_home(app: WorkstationApp, view: Mapping[str, Any]) -> str:
    stages = []
    for stage in view["stages"]:
        state = "complete" if stage["complete"] else "pending"
        stages.append(
            f'<a class="stage {state}" href="{_e(stage["href"])}">'
            f'<span class="stage-no">{int(stage["number"])}</span>'
            f'<span><strong>{_e(stage["title"])}</strong><small>{_e(stage["detail"])}</small></span>'
            f'<em>{"Complete" if stage["complete"] else "Open"}</em></a>'
        )
    live = view["live"]
    ui_blockers = live.get("ui_blockers", live.get("blockers") or ())
    status = (
        "BLOCKED" if ui_blockers or ((live.get("quick_start") or {}).get("matched") and not (live.get("quick_start") or {}).get("available")) else
        "READY FOR START LIVE" if (live.get("quick_start") or {}).get("available") else
        "RUNNING" if live.get("running") else
        "ARMED" if live.get("armed") else
        "AUTHORIZED" if live.get("authorized") else
        "NOT AUTHORIZED"
    )
    sending = "Yes — a qualifying signal may reach the broker." if live.get("next_signal_sends_real_order") else "No — a broker order cannot be sent from the current state."
    session = view["session"]
    return (
        '<section class="hero"><div><p class="eyebrow">AXIOM · LIVE CONTROL ROOM</p>'
        '<h1>One terminal. One verified account. One deliberate execution path.</h1>'
        '<p>Follow the sequence below. Connecting never submits an order, and LIVE never starts automatically.</p>'
        '</div><div class="hero-status"><span>Execution state</span><strong>' + _e(status) + '</strong><small>' + _e(sending) + '</small></div></section>'
        '<section class="next-action"><span>NEXT CONCRETE ACTION</span><strong>' + _e(view.get("next_action") or "Open Setup to continue.") + '</strong><a class="text-link" href="/strategy">Review starter & configuration →</a></section>'
        '<section class="stage-list">' + "".join(stages) + '</section>'
        '<section class="grid two"><article class="panel"><p class="eyebrow">ATTACHED TERMINAL</p>'
        f'<h2>{"Connected" if session.get("connected") else "Disconnected"}</h2>'
        '<p>' + _e("The selected terminal is attached; continue to LIVE readiness." if session.get("connected") else "Select and attach an already-running MetaTrader 5 terminal from Setup.") + '</p>'
        f'<a class="text-link" href="/setup">Open Setup →</a></article>'
        '<article class="panel"><p class="eyebrow">LIVE READINESS</p><h2>' + _e("Ready for review" if live.get("connected") else "Waiting for terminal") + '</h2>'
        f'<p>{_e(str(len(live.get("blockers") or [])))} active readiness check(s).</p><a class="text-link" href="/live">Review LIVE controls →</a></article></section>'
    )


def _render_setup(app: WorkstationApp, view: Mapping[str, Any]) -> str:
    setup = view["setup"]
    terminals = dict(setup.get("terminals") or {})
    rows = []
    for item in terminals.get("candidates") or ():
        candidate = dict(item or {})
        selected = str(candidate.get("key")) == str(terminals.get("selected_key"))
        label = _e(candidate.get("label") or "MetaTrader 5")
        pid = _e(candidate.get("pid") or "—")
        state = _e(candidate.get("state") or "unknown")
        if candidate.get("selectable"):
            body = f'<input type="hidden" name="terminal_key" value="{_e(candidate.get("key"))}">{_button("Selected" if selected else "Select terminal", kind="secondary" if selected else "primary")}'
        else:
            body = '<span class="unavailable">Not selectable</span>'
        rows.append(f'<li class="terminal {"selected" if selected else ""}"><div><strong>{label}</strong><small>PID {pid} · {state}</small></div>{_form(app, "select-terminal", body)}</li>')
    terminal_list = '<ul class="terminal-list">' + "".join(rows) + '</ul>' if rows else '<p class="empty">No eligible running MetaTrader 5 terminal was found. Start and sign in to the intended terminal first, then reload this page.</p>'
    selection_control = _form(app, "clear-terminal", _button("Clear selection", kind="quiet")) if terminals.get("selected_key") else ""
    pending = dict(setup.get("pending_identity") or {})
    observed = dict(setup.get("observed_identity") or {})
    attach_form = _form(app, "connect", '<input type="hidden" name="setup_intent" value="attach">' + _button("Read existing terminal identity"))
    confirm_form = ""
    if setup.get("confirmation_required"):
        confirm_form = _form(
            app,
            "connect",
            '<input type="hidden" name="setup_intent" value="confirm">'
            '<label class="check"><input type="checkbox" name="attach_confirmation" value="1"> I verified this masked identity is the account currently open in the selected terminal.</label>'
            + _button("Confirm identity and attach"),
        )
    profile = dict(setup.get("profile") or {})
    return (
        '<section class="page-head"><p class="eyebrow">STEP 1–2 · ATTACH ONLY</p><h1>Select and verify an existing MT5 session</h1>'
        '<p>AXIOM does not ask for a broker password, call MT5 login, switch accounts, or infer a terminal from a title. If the account is wrong, change it inside MetaTrader 5, then return here.</p></section>'
        '<section class="grid two"><article class="panel wide"><header><p class="eyebrow">RUNNING TERMINALS</p><h2>Choose exactly one process</h2></header>' + terminal_list + selection_control + '</article>'
        '<article class="panel"><p class="eyebrow">SAVED PROFILE</p><h2>' + _e("Profile present" if profile.get("configured") else "No profile yet") + '</h2>'
        '<dl class="facts"><div><dt>Broker server</dt><dd>' + _e(profile.get("server") or "not saved") + '</dd></div><div><dt>Account</dt><dd>' + _e(profile.get("account") or "not saved") + '</dd></div><div><dt>Profile state</dt><dd>' + _e(profile.get("mode") or "OBSERVE_ONLY") + '</dd></div></dl><a class="text-link" href="/strategy">Review starter configuration →</a></article></section>'
        '<section class="grid two"><article class="panel"><p class="eyebrow">ATTACH</p><h2>Read what MT5 already has open</h2>' + _identity(observed) + attach_form + '</article>'
        '<article class="panel"><p class="eyebrow">VERIFY</p><h2>Confirm the masked identity</h2>' + _identity(pending) + (confirm_form or '<p class="muted">Read an identity from the selected terminal before confirmation becomes available.</p>') + '</article></section>'
    )


def _render_live(app: WorkstationApp, view: Mapping[str, Any]) -> str:
    live = dict(view["live"])
    strategy = dict(view.get("strategy") or {})
    account = dict(live.get("account") or {})
    fingerprint = str(live.get("account_fingerprint") or "")
    authorization = dict(live.get("authorization") or {})
    phrase = str(authorization.get("confirmation_phrase") or "ENABLE LIVE TRADING")
    blockers = list(live.get("ui_blockers", live.get("blockers") or ()))
    quick_start = dict(live.get("quick_start") or {})
    quick_available = bool(quick_start.get("available"))
    quick_matched = bool(quick_start.get("matched"))
    state = (
        "BLOCKED" if blockers or (quick_matched and not quick_available) else
        "READY FOR START LIVE" if quick_available else
        "RUNNING" if live.get("running") else
        "ARMED" if live.get("armed") else
        "AUTHORIZED" if live.get("authorized") else
        "NOT AUTHORIZED"
    )
    auth_form = _form(
        app,
        "authorize-live",
        '<label>Type authorization phrase<input name="confirmation" autocomplete="off" spellcheck="false" placeholder="' + _e(phrase) + '"></label>'
        '<label>Repeat masked account fingerprint<input name="account_confirmation" autocomplete="off" spellcheck="false" placeholder="' + _e(fingerprint or "available after attach") + '"></label>'
        + _button("Authorize LIVE"),
    )
    arm_form = _form(
        app,
        "arm-live",
        '<label>Type arming phrase<input name="confirmation" autocomplete="off" spellcheck="false" placeholder="' + _e(phrase) + '"></label>'
        '<label>Repeat masked account fingerprint<input name="account_confirmation" autocomplete="off" spellcheck="false" placeholder="' + _e(fingerprint or "available after attach") + '"></label>'
        '<label class="check"><input type="checkbox" name="reviewed" value="yes"> I reviewed the attached account, MT5 broker facts, readiness checks, and understand Start is separate.</label>'
        + _button("Arm broker authority", kind="danger"),
    )
    start_form = _form(
        app,
        "start-live",
        _button(
            "Start execution",
            kind="danger",
            disabled=bool(blockers) or not (live.get("authorized") and live.get("armed")),
        ),
    )
    quick_form = _form(
        app,
        "start-live",
        '<input type="hidden" name="quick_start" value="1">'
        + _button("Start LIVE", kind="danger", disabled=not quick_available),
    )
    stop_form = _form(app, "stop-live", _button("Stop and disarm", kind="quiet"))
    revoke_form = _form(app, "revoke-live", _button("Withdraw LIVE authorization", kind="quiet"))
    emergency_form = _form(app, "emergency-stop", _button("EMERGENCY STOP — revoke authority", kind="danger"))
    if quick_matched:
        action_panel = (
            '<section class="panel"><p class="eyebrow">SAVED SETUP · READY</p><h2>Start LIVE</h2>'
            '<p>' + _e(quick_start.get("summary") or "Saved facts match.") + '</p>'
            '<dl class="facts"><div><dt>Account fingerprint</dt><dd>' + _e(quick_start.get("account_fingerprint") or fingerprint or "not available") + '</dd></div>'
            '<div><dt>Broker server</dt><dd>' + _e(quick_start.get("server") or account.get("server") or "not available") + '</dd></div>'
            '<div><dt>XAUUSD specification</dt><dd>' + _e(quick_start.get("spec_version") or "not available") + '</dd></div></dl>'
            '<p><strong>Saved risk choices:</strong> ' + _e(quick_start.get("risk_summary") or "not available") + '</p>'
            + quick_form + '</section>'
        )
    else:
        action_panel = (
            '<section class="grid three"><article class="panel step-card"><p class="eyebrow">4A · AUTHORIZE</p><h2>Authorize this process</h2><p>Names this verified account only. It sends nothing.</p>' + auth_form + revoke_form + '</article>'
            '<article class="panel step-card"><p class="eyebrow">4B · ARM</p><h2>Arm after review</h2><p>Adapter validation only. It sends no broker order.</p>' + arm_form + '</article>'
            '<article class="panel step-card"><p class="eyebrow">5 · START</p><h2>Start execution separately</h2><p>Start remains unavailable until attach, readiness, authorization, and arming all succeed.</p>' + start_form + stop_form + '</article></section>'
        )
    return (
        '<section class="page-head"><p class="eyebrow">STEP 3–5 · LIVE ONLY</p><h1>Readiness, authorization, and execution</h1>'
        '<p>Authorization, arming, and Start remain guarded transitions. The one-button Start LIVE action is available only after the saved account and XAUUSD facts pass a fresh review.</p></section>'
        '<section class="state-banner"><div><span>LIVE state</span><strong>' + _e(state) + '</strong></div><div><span>Verified account</span><strong>' + _e(fingerprint or "not attached") + '</strong></div><div><span>Order path</span><strong>' + _e("enabled" if live.get("next_signal_sends_real_order") else "blocked") + '</strong></div></section>'
        '<section class="emergency-panel"><div><p class="eyebrow">STARTER SAFETY</p><h2>' + _e(strategy.get("name") or "AXIOM M1 Trend Starter") + ' · ' + _e(strategy.get("performance_status") or "UNVALIDATED") + '</h2><p>' + _e(strategy.get("next_action") or "Review the starter configuration.") + '</p></div><div>' + emergency_form + '<a class="text-link" href="/strategy">Rules and configuration →</a></div></section>'
        '<section class="grid two"><article class="panel"><p class="eyebrow">ATTACHED IDENTITY</p><h2>Terminal-reported facts</h2><dl class="facts"><div><dt>Server</dt><dd>' + _e(account.get("server") or "not available") + '</dd></div><div><dt>Account</dt><dd>' + _e(account.get("login_masked") or fingerprint or "not available") + '</dd></div><div><dt>Terminal permits trade</dt><dd>' + _e("yes" if account.get("trading_allowed") else "not verified") + '</dd></div></dl></article>'
        '<article class="panel"><p class="eyebrow">READINESS BLOCKERS</p><h2>Resolve before starting</h2>' + _blockers(blockers) + '</article></section>'
        + action_panel
    )


def _render_strategy(app: WorkstationApp, view: Mapping[str, Any]) -> str:
    strategy = dict(view.get("strategy") or {})
    fields = dict(strategy.get("fields") or {})
    review = dict(strategy.get("broker_review") or {})
    facts = review.get("facts") or {}
    labels = {
        "pair": "Canonical FX pair (FX instruments only)",
        "instrument_type": "Instrument type",
        "instrument_id": "Exact broker symbol",
        "calculation": "Calculation mode",
        "sector": "Sector / category",
        "tick_size": "Tick size",
        "tick_value": "Tick value",
        "execution": "Execution mode",
        "filling": "Reported filling policies",
        "commission": "Commission specification",
        "commission_min": "Commission minimum",
        "swap_type": "Swap type",
        "swap_basis": "Swap basis",
        "friday_multiplier": "Friday multiplier (API unconfirmed)",
        "digits": "Price digits",
        "point": "Point size",
        "contract_size": "Contract size",
        "volume_min_lots": "Minimum volume (lots)",
        "volume_step_lots": "Volume step (lots)",
        "volume_max_lots": "Maximum volume (lots)",
        "currency_base": "Base currency",
        "currency_profit": "Profit currency",
        "currency_margin": "Margin currency",
        "trade_mode": "Trade mode",
        "filling_mode": "Filling mode",
        "spread_points": "Current spread (points)",
        "swap_long": "Long swap field",
        "swap_short": "Short swap field",
        "minimum_stop_distance_points": "Broker minimum stop (points)",
        "minimum_stop_distance_price": "Broker minimum stop (price units)",
        "freeze_level": "Freeze level (points)",
        "bid": "Current bid",
        "ask": "Current ask",
        "quote_time": "Quote time",
        "source": "Fact source",
    }
    fact_rows = []
    for key, value in facts.items():
        if key == "api_unconfirmed":
            continue  # Render the full status/note list below instead.
        label = labels.get(key, key.replace("_", " ").title())
        shown = "NOT REPORTED" if value is None or value == "" else str(value)
        fact_rows.append(f'<div><dt>{_e(label)}</dt><dd>{_e(shown)}</dd></div>')
    if not fact_rows:
        fact_rows.append('<div><dt>Broker review</dt><dd>ATTACH REQUIRED — no symbol facts read</dd></div>')
    unconfirmed_items = review.get("unconfirmed") or []
    unconfirmed_html = ''.join(
        '<li><strong>' + _e(item.get("field", "")) + '</strong>: '
        + _e(item.get("status", "")) + ' — ' + _e(item.get("note", "")) + '</li>'
        for item in unconfirmed_items
    )
    cost_items = review.get("costs")
    if not cost_items:
        from ..brokers.mt5.review import COST_CAVEATS

        cost_items = COST_CAVEATS
    costs = ''.join(
        '<li><strong>' + _e(item.get("item", "")) + '</strong>: '
        + _e(item.get("status", "")) + ' — ' + _e(item.get("note", "")) + '</li>'
        for item in cost_items
    )
    guided = dict(strategy.get("guided") or {})
    guided_values = dict(guided.get("values") or {})
    guided_fields = list(guided.get("fields") or ())
    guided_blockers = list(guided.get("blockers") or ())
    form_rows: list[str] = []
    for item in guided_fields:
        key = str(item.get("key") or "")
        value = str(guided_values.get(key, "") or "")
        form_rows.append(
            '<div class="guided-field"><label for="guided-' + _e(key) + '">' + _e(item.get("label") or key) + '</label>'
            '<p class="muted">' + _e(item.get("purpose") or "") + '</p>'
            '<p class="muted"><strong>Where to find it:</strong> ' + _e(item.get("where") or "") + '</p>'
            '<input id="guided-' + _e(key) + '" name="' + _e(key) + '" value="' + _e(value) + '" '
            'inputmode="' + _e(item.get("inputmode") or "text") + '" autocomplete="off" spellcheck="false"></div>'
        )
    saved_exit_policy = str(fields.get("exit_policy") or "").strip().upper()
    exit_policy = saved_exit_policy or str(guided_values.get("exit_policy") or "").upper()
    if saved_exit_policy:
        exit_effect = (
            "MT5 is asked to set and verify a broker-side take-profit target; AXIOM does not issue a separate automatic close."
            if saved_exit_policy == "TAKE_PROFIT"
            else "No take-profit target is set; the operator must close in MT5 and AXIOM does not close automatically."
        )
        exit_control = (
            '<div class="guided-field"><label>Exit policy (saved once)</label>'
            '<p class="muted">This operator choice is immutable in this form. <strong>' + _e(saved_exit_policy) + '</strong>: '
            + _e(exit_effect) + '</p>'
            '<input type="hidden" name="exit_policy" value="' + _e(saved_exit_policy) + '"></div>'
        )
    else:
        exit_control = (
            '<div class="guided-field"><label for="guided-exit-policy">Exit policy (required; choose once)</label>'
            '<p class="muted">Choose once and save it. TAKE_PROFIT sets and verifies a broker-side target; MANUAL_CLOSE means the operator must close in MT5 and AXIOM will not close automatically. It cannot be replaced by a later save.</p>'
            '<select id="guided-exit-policy" name="exit_policy">'
            '<option value=""' + (" selected" if not exit_policy else "") + '>Choose an exit policy</option>'
            '<option value="TAKE_PROFIT"' + (" selected" if exit_policy == "TAKE_PROFIT" else "") + '>TAKE_PROFIT — broker-side target</option>'
            '<option value="MANUAL_CLOSE"' + (" selected" if exit_policy == "MANUAL_CLOSE" else "") + '>MANUAL_CLOSE — operator closes in MT5</option>'
            '</select></div>'
        )
    broker_symbol = str(guided.get("broker_symbol") or "XAUUSD")
    symbol_control = (
        '<div class="guided-field"><label for="guided-broker-symbol">Exact MT5 symbol</label>'
        '<p class="muted">This is the starter selection, not a request to guess a suffix. AXIOM reads the exact symbol_info from MT5.</p>'
        '<input id="guided-broker-symbol" name="broker_symbol" value="' + _e(broker_symbol) + '" readonly></div>'
    )
    mode = str(guided_values.get("mode") or strategy.get("mode") or "OBSERVE_ONLY")
    mode_control = (
        '<label for="guided-mode">Execution declaration</label>'
        '<select id="guided-mode" name="mode">'
        '<option value="OBSERVE_ONLY"' + (" selected" if mode == "OBSERVE_ONLY" else "") + '>OBSERVE_ONLY — review only (default)</option>'
        '<option value="TRADING_ENABLED"' + (" selected" if mode == "TRADING_ENABLED" else "") + '>TRADING_ENABLED — declare capability only</option>'
        '</select><p class="muted">Saving never authorizes, arms, starts, or sends. Those remain separate LIVE actions.</p>'
    )
    emergency_checked = " checked" if guided_values.get("emergency_stop_enabled") == "yes" else ""
    emergency_control = (
        '<label class="check"><input type="checkbox" name="emergency_stop_enabled" value="yes"' + emergency_checked + '> '
        'Enable the local emergency-stop/latch control. It must be enabled for this guided setup; emergency stop does not close broker positions.</label>'
    )
    account = dict(guided.get("account") or {})
    fingerprint = str(guided.get("account_fingerprint") or "")
    review_name = str(review.get("symbol") or broker_symbol)
    review_controls = (
        '<label class="check"><input type="checkbox" name="account_reviewed" value="yes"' + (" checked" if guided_values.get("account_reviewed") == "yes" else "") + '> '
        'I reviewed the MT5-reported account' + (_e(" " + fingerprint) if fingerprint else "") + ' and broker server ' + _e(account.get("server") or "not available") + '.</label>'
        '<label class="check"><input type="checkbox" name="broker_reviewed" value="yes"' + (" checked" if guided_values.get("broker_reviewed") == "yes" else "") + '> '
        'I reviewed the MT5-reported ' + _e(review_name) + ' contract facts above.</label>'
        '<label class="check"><input type="checkbox" name="costs_reviewed" value="yes"' + (" checked" if guided_values.get("costs_reviewed") == "yes" else "") + '> '
        'I reviewed the unavailable/unreliable costs and explicitly accept the cost allowance I entered.</label>'
        '<label class="check"><input type="checkbox" name="exit_policy_reviewed" value="yes"' + (" checked" if guided_values.get("exit_policy_reviewed") == "yes" else "") + '> '
        'I reviewed the selected exit policy and understand whether MT5 closes at a target or I must close manually.</label>'
    )
    trading_checked = " checked" if guided_values.get("trading_enabled") == "yes" else ""
    trading_control = (
        '<label class="check"><input type="checkbox" name="trading_enabled" value="yes"' + trading_checked + '> '
        'Explicitly enable trading capability in this saved profile. This is not LIVE authorization, arming, or Start.</label>'
    )
    missing_panel = (
        '<section class="notice warn"><strong>Missing or invalid values — resolve together</strong>'
        + _blockers(guided_blockers) + '</section>'
        if guided_blockers else
        '<p class="muted">All required values are present. The review checkboxes and execution choice still require your explicit confirmation.</p>'
    )
    guided_form = _form(
        app,
        "save-strategy",
        symbol_control + exit_control + "".join(form_rows) + emergency_control + review_controls + mode_control + trading_control + _button("Save guided setup"),
    )
    account_rows = ''.join(
        '<div><dt>' + _e(label) + '</dt><dd>' + _e(value) + '</dd></div>'
        for label, value in (
            ("Broker server (MT5)", account.get("server") or "NOT REPORTED"),
            ("Account fingerprint (MT5)", fingerprint or "NOT AVAILABLE"),
            ("Account currency (MT5)", account.get("currency") or "NOT REPORTED"),
            ("Leverage (MT5)", account.get("leverage") if account.get("leverage") is not None else "NOT REPORTED"),
            ("Trade mode (MT5)", account.get("trade_mode") or "NOT REPORTED"),
            ("Margin mode (MT5)", account.get("margin_mode") or "NOT REPORTED"),
        )
    )
    rules = ''.join(f'<li>{_e(item)}</li>' for item in strategy.get("rules") or ())
    blockers = _blockers(strategy.get("blockers"))
    outcome = dict(strategy.get("last_outcome") or {})
    signal = dict(strategy.get("last_signal") or {})
    outcome_text = "No signal or order attempted yet."
    if outcome:
        outcome_text = f"{outcome.get('state', 'UNKNOWN')}: {outcome.get('reason', '')}"
    signal_text = "No signal recorded."
    if signal:
        signal_text = f"{signal.get('state', 'UNKNOWN')} · {signal.get('side', '')} · bar {signal.get('bar_timestamp', '')}"
    return (
        '<section class="page-head"><p class="eyebrow">STARTER · TECHNICAL PATH ONLY</p>'
        '<h1>' + _e(strategy.get("name") or "AXIOM M1 Trend Starter") + '</h1>'
        '<p>Performance is <strong>UNVALIDATED</strong>. This starter does not claim profitability. Attaching is read-only; review the MT5 facts below, then complete the single guided form.</p></section>'
        '<section class="next-action"><span>NEXT CONCRETE ACTION</span><strong>' + _e(strategy.get("next_action") or "Review the configuration.") + '</strong><a class="text-link" href="/live">Open LIVE readiness →</a></section>'
        '<section class="panel"><p class="eyebrow">ATTACHED ACCOUNT · READ ONLY</p><h2>Account and broker facts reported by MT5</h2><dl class="facts">' + account_rows + '</dl></section>'
        '<section class="panel"><p class="eyebrow">OPERATOR-INITIATED ATTACH · READ ONLY</p><h2>Broker-reported ' + _e(review.get("symbol") or strategy.get("broker_symbol") or "XAUUSD") + ' facts</h2>'
        '<p class="muted">Status: ' + _e(review.get("status") or "NOT REVIEWED") + ' · Instrument: ' + _e(review.get("instrument_type") or "FX") + ' · Exact symbol: ' + _e(review.get("instrument_id") or review.get("symbol") or "not available") + ' · Current specification: ' + _e(review.get("spec_version") or "not available") + ' · Reviewed specification: ' + _e(review.get("reviewed_spec_version") or "not accepted") + '. These are MT5 metadata, not guaranteed future execution terms. Changed contract metadata requires a new explicit attach review.</p><dl class="facts">' + ''.join(fact_rows) + '</dl></section>'
        + ('<section class="panel"><p class="eyebrow">API CONFIRMATION</p><h2>Explicitly unconfirmed or alias-supplied fields</h2><ul class="rules">' + unconfirmed_html + '</ul></section>' if unconfirmed_html else '')
        + '<section class="panel"><p class="eyebrow">COST LIMITATIONS</p><h2>What MT5 cannot reliably report</h2><ul class="rules">' + costs + '</ul></section>'
        '<section class="grid two"><article class="panel"><p class="eyebrow">RULES & ASSUMPTIONS</p><h2>Three completed M1 bid bars</h2><ul class="rules">' + rules + '</ul>'
        '<p class="muted">Daily loss is scoped to this strategy magic and symbol, using broker deals plus open-position P&amp;L. It is not an account-wide loss guarantee. No cost allowance guarantees a maximum loss.</p></article></section>'
        '<section class="panel"><p class="eyebrow">ONE GUIDED AXIOM FORM · NO JSON EDITS</p><h2>Complete every operator choice</h2>'
        '<p class="muted">Broker contract, volume, stop-distance, account currency and leverage are read from MT5 when available; they are not manual setup inputs. Blank or invalid choices are listed together below. AXIOM never chooses risk limits or costs for you.</p>'
        '<p class="muted">Guided operator-review binding: ' + _e("RECORDED for the current account and broker specification" if guided.get("operator_reviewed") else "REQUIRED — save this form after review") + '</p>'
        + missing_panel + guided_form + '</section>'
        '<section class="grid two"><article class="panel"><p class="eyebrow">READINESS</p><h2>Resolve these blockers</h2>' + blockers + '</article>'
        '<article class="panel"><p class="eyebrow">LAST ACTIVITY</p><h2>Signal</h2><p>' + _e(signal_text) + '</p><h2>Order outcome</h2><p>' + _e(outcome_text) + '</p></article></section>'
        '<section class="panel"><p class="eyebrow">VALIDATION</p><p>The straightforward broker-demo path is in <code>docs/STARTER_STRATEGY.md</code>. Automated rejection, attach and drift tests use only FakeMT5.</p></section>'
    )


def _render_history(app: WorkstationApp) -> str:
    draft = dict(app.history_draft or {})
    form = _form(
        app,
        "import-history",
        '<label>UTC start (ISO-8601, whole minute)<input name="start" required autocomplete="off" spellcheck="false" placeholder="2026-03-01T12:00:00Z" value="' + _e(draft.get("start") or "") + '"></label>'
        '<label>UTC end (exclusive, whole minute)<input name="end" required autocomplete="off" spellcheck="false" placeholder="2026-03-01T13:00:00Z" value="' + _e(draft.get("end") or "") + '"></label>'
        + _button("Import available XAUUSD history"),
    )
    report = _safe_result(app.history_report)
    if not report:
        report_html = (
            '<section class="panel"><p class="eyebrow">READ-ONLY EXPORT</p><h2>Attached terminal only</h2>'
            '<p>Choose a half-open UTC range. AXIOM reads exact XAUUSD M1 bars and bid/ask ticks from the already-connected terminal; it does not connect, log in, switch accounts, change settings, or send orders.</p>'
            '<p class="muted">A partial export preserves returned rows and reports exact gaps. A refused read writes no dataset. Strategy performance remains UNVALIDATED.</p></section>'
        )
        return '<section class="page-head"><p class="eyebrow">LOCAL HISTORY · READ ONLY</p><h1>Import XAUUSD history</h1><p>Exact symbol, explicit UTC evidence, coverage, provenance, and local SHA-256 digests.</p></section><section class="panel">' + form + '</section>' + report_html

    status = str(report.get("status") or "REFUSED")
    if not bool(report.get("ok", False)):
        report_html = (
            '<section class="panel"><p class="eyebrow">IMPORT REFUSED</p><h2>' + _e(status) + '</h2>'
            '<p><strong>' + _e(report.get("reason") or "history_import_refused") + '</strong></p>'
            '<p>' + _e(report.get("detail") or "The read-only import could not be completed.") + '</p>'
            '<p>' + _e(report.get("hint") or report.get("manual_export") or "Use the manual-export fallback.") + '</p>'
            '<p class="muted">No account, setting, or order was changed. No dataset was written for a refused read.</p></section>'
        )
        return '<section class="page-head"><p class="eyebrow">LOCAL HISTORY · READ ONLY</p><h1>Import XAUUSD history</h1></section><section class="panel">' + form + '</section>' + report_html

    coverage = _safe_result(report.get("coverage"))
    bars = _safe_result(coverage.get("bars"))
    ticks = _safe_result(coverage.get("ticks"))
    source = _safe_result(report.get("source"))
    broker = _safe_result(source.get("broker"))
    symbol = _safe_result(source.get("symbol"))
    files = _safe_result(report.get("files"))
    digest = _safe_result(report.get("digest"))

    def gap_list(items: Any) -> str:
        rows = []
        for item in list(items or [])[:20]:
            row = _safe_result(item)
            rows.append(
                '<li><strong>' + _e(row.get("kind") or "GAP") + '</strong> '
                + _e(row.get("start") or "") + ' → ' + _e(row.get("end") or "")
                + ' · ' + _e(row.get("minutes") or 0) + ' minute(s)</li>'
            )
        if len(list(items or [])) > 20:
            rows.append('<li class="muted">Additional gaps are retained in manifest.json.</li>')
        return '<ul class="rules">' + ''.join(rows) + '</ul>' if rows else '<p class="muted">No missing intervals reported.</p>'

    file_rows = ''.join(
        '<div><dt>' + _e(name) + '</dt><dd>' + _e(item.get("path") or "") + ' · '
        + _e(item.get("rows") or 0) + ' rows · SHA-256 ' + _e(item.get("sha256") or "") + '</dd></div>'
        for name, item in files.items()
        if isinstance(item, Mapping)
    )
    report_html = (
        '<section class="panel"><p class="eyebrow">IMPORT ' + _e(status) + '</p><h2>'
        + _e("Complete requested coverage" if status == "COMPLETE" else "Available rows imported with explicit gaps")
        + '</h2><p>Exact symbol: <strong>' + _e(report.get("symbol") or "XAUUSD") + '</strong> · Timeframe: M1 · '
        + _e(report.get("requested_range", {}).get("start") or coverage.get("requested_start") or "") + ' → '
        + _e(report.get("requested_range", {}).get("end") or coverage.get("requested_end") or "") + ' UTC (end exclusive)</p>'
        '<dl class="facts">'
        '<div><dt>M1 bars</dt><dd>' + _e(bars.get("received") or 0) + ' received / ' + _e(bars.get("expected") or 0) + ' expected · missing ' + _e(bars.get("missing") or 0) + '</dd></div>'
        '<div><dt>Bid/ask ticks</dt><dd>' + _e(ticks.get("received") or 0) + ' received · ' + _e(ticks.get("minutes_with_ticks") or 0) + ' minutes with ticks</dd></div>'
        '<div><dt>Broker</dt><dd>' + _e(broker.get("company") or "not reported") + ' · ' + _e(broker.get("server") or "not reported") + '</dd></div>'
        '<div><dt>Account fingerprint</dt><dd>' + _e(broker.get("account_fingerprint") or "not reported") + '</dd></div>'
        '<div><dt>Symbol</dt><dd>' + _e(symbol.get("name") or "XAUUSD") + ' · ' + _e(symbol.get("description") or "") + '</dd></div>'
        '<div><dt>Output</dt><dd>' + _e(report.get("output_directory") or "local history directory") + '</dd></div>'
        '</dl></section>'
        '<section class="grid two"><article class="panel"><p class="eyebrow">M1 BAR COVERAGE</p><h2>Missing UTC intervals</h2>' + gap_list(bars.get("gaps")) + '</article>'
        '<article class="panel"><p class="eyebrow">TICK COVERAGE</p><h2>Minutes with no ticks returned</h2>' + gap_list(ticks.get("gaps")) + '<p class="muted">' + _e(ticks.get("interpretation") or "") + '</p></article></section>'
        '<section class="panel"><p class="eyebrow">LOCAL DIGESTS</p><h2>Verify these exact files</h2><dl class="facts">' + file_rows
        + '<div><dt>Combined dataset</dt><dd>SHA-256 ' + _e(digest.get("dataset") or "") + '</dd></div></dl>'
        '<p class="muted">Combined digest input: ' + _e(digest.get("dataset_input") or "") + '. Files: m1_bars.csv, ticks.csv, manifest.json.</p></section>'
        '<section class="panel"><p class="eyebrow">INCOMPLETE DATA / MANUAL FALLBACK</p><h2>Export the same range directly from MT5</h2><p>' + _e(report.get("manual_export") or "Use MetaTrader 5 to export exact XAUUSD M1 bars and bid/ask ticks for the same UTC range.") + '</p>'
        '<p class="muted">M1 bars are BID_ONLY. Ticks retain separate bid and ask values. Strategy performance is UNVALIDATED; no profitability or order-submission verification is claimed.</p></section>'
    )
    return '<section class="page-head"><p class="eyebrow">LOCAL HISTORY · READ ONLY</p><h1>Import XAUUSD history</h1><p>Available rows, exact coverage, broker/symbol provenance, and local SHA-256 digests.</p></section><section class="panel">' + form + '</section>' + report_html


def _render_activity(app: WorkstationApp) -> str:
    events = list(reversed(app.activity))
    rows = ''.join(f'<li><span>{_e(item.get("at"))}</span><strong>{_e(item.get("event"))}</strong></li>' for item in events)
    return '<section class="page-head"><p class="eyebrow">LOCAL ACTIVITY</p><h1>Safe operator events</h1><p>This view records local lifecycle events only. It never includes terminal paths, credentials, raw account identifiers, or exception text.</p></section><section class="panel"><ul class="activity">' + (rows or '<li class="muted">No local events yet.</li>') + '</ul></section>'


def _render_document(app: WorkstationApp, title: str, page: str, feedback: Mapping[str, Any]) -> str:
    view = app.workstation_view()
    if page == "workstation":
        content = _render_home(app, view)
    elif page == "setup":
        content = _render_setup(app, view)
    elif page == "live":
        content = _render_live(app, view)
    elif page == "strategy":
        content = _render_strategy(app, view)
    elif page == "history":
        content = _render_history(app)
    elif page == "activity":
        content = _render_activity(app)
    else:
        content = '<section class="page-head"><p class="eyebrow">NOT FOUND</p><h1>Route unavailable</h1><p>Use the workstation navigation to continue.</p></section>'
    connected = bool(view["session"].get("connected"))
    live = view["live"]
    ui_blockers = live.get("ui_blockers", live.get("blockers") or ())
    top_status = (
        "BLOCKED" if ui_blockers or ((live.get("quick_start") or {}).get("matched") and not (live.get("quick_start") or {}).get("available")) else
        "READY FOR START LIVE" if (live.get("quick_start") or {}).get("available") else
        "RUNNING" if live.get("running") else
        "ARMED" if live.get("armed") else
        "AUTHORIZED" if live.get("authorized") else
        "SAFE"
    )
    disconnect = _form(app, "disconnect", _button("Disconnect", kind="top-quiet")) if connected else ""
    nav = ''.join(
        f'<a href="{_e(path)}" class="{"active" if page == key else ""}">{_e(label)}</a>'
        for path, (key, label) in GET_ROUTES.items()
    )
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)} · AXIOM</title><style>{_STYLES}</style></head><body>
<div class="app"><aside><a class="brand" href="/"><span>AX</span><b>AXIOM</b><small>LIVE WORKSTATION</small></a><nav>{nav}</nav><div class="side-note"><span>Terminal</span><strong>{"ATTACHED" if connected else "NOT ATTACHED"}</strong><span>LIVE</span><strong>{_e(top_status)}</strong></div></aside>
<main><header class="topbar"><div><span class="crumb">LOCAL · ATTACH-ONLY MT5</span></div><div class="top-actions"><a href="/activity">Activity</a>{disconnect}</div></header>{_feedback(feedback)}{content}</main></div></body></html>'''


_STYLES = r'''
:root{--bg:#081018;--surface:#101b27;--surface2:#152334;--line:#273b4f;--text:#edf3f9;--muted:#9db0c4;--accent:#44d7a8;--amber:#f6bd60;--danger:#ff6b73;--blue:#77b7ff;font-family:Inter,ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:var(--text);background:var(--bg)}*{box-sizing:border-box}body{margin:0;background:radial-gradient(circle at 90% 0,#14283d 0,transparent 35rem),var(--bg);font-size:15px;line-height:1.5}.app{min-height:100vh;display:grid;grid-template-columns:252px minmax(0,1fr)}aside{border-right:1px solid var(--line);padding:25px 16px;background:rgba(7,14,22,.82);display:flex;flex-direction:column;gap:32px}.brand{display:grid;grid-template-columns:36px auto;column-gap:10px;align-items:center;color:var(--text);text-decoration:none;letter-spacing:.07em}.brand span{grid-row:span 2;width:34px;height:34px;display:grid;place-items:center;background:var(--accent);color:#07221b;font-weight:900;border-radius:9px}.brand b{font-size:17px}.brand small{font-size:9px;color:var(--muted);font-weight:700}nav{display:grid;gap:5px}nav a{padding:10px 12px;border-radius:8px;color:var(--muted);font-weight:650;text-decoration:none}nav a:hover,nav a.active{background:var(--surface2);color:var(--text)}.side-note{margin-top:auto;border:1px solid var(--line);padding:14px;border-radius:10px;display:grid;gap:3px;background:var(--surface)}.side-note span,.eyebrow,.crumb{color:var(--muted);font-size:10px;font-weight:800;letter-spacing:.1em;text-transform:uppercase}.side-note strong{font-size:12px;margin-bottom:8px;color:var(--accent)}main{width:min(1320px,100%);padding:0 42px 52px;margin:0 auto}.topbar{height:75px;border-bottom:1px solid var(--line);display:flex;justify-content:space-between;align-items:center;margin-bottom:34px}.top-actions{display:flex;align-items:center;gap:18px}.top-actions a,.text-link{color:var(--blue);text-decoration:none;font-weight:700}.action-form{margin:14px 0}.top-actions .action-form{margin:0}.button{border:0;border-radius:8px;padding:10px 14px;background:var(--accent);color:#06231b;font-weight:800;cursor:pointer;font:inherit}.button:hover{filter:brightness(1.08)}.button.secondary{background:var(--blue);color:#071a2d}.button.quiet,.button.top-quiet{background:transparent;color:var(--muted);border:1px solid var(--line)}.button.danger{background:var(--danger);color:#2b0810}.button.top-quiet{padding:7px 10px;font-size:12px}.hero{display:flex;justify-content:space-between;align-items:stretch;gap:24px;padding:38px;border:1px solid #295168;border-radius:16px;background:linear-gradient(120deg,#0f2434,#102136 62%,#163748)}h1{font-size:clamp(29px,4vw,46px);letter-spacing:-.045em;line-height:1.08;margin:8px 0 15px;max-width:760px}h2{font-size:20px;letter-spacing:-.025em;margin:4px 0 9px}.hero p,.page-head>p{max-width:800px;color:#c8d6e3;margin:0}.hero-status{min-width:240px;display:grid;align-content:center;border-left:1px solid rgba(255,255,255,.15);padding-left:26px}.hero-status span,.state-banner span{font-size:10px;color:var(--muted);font-weight:800;text-transform:uppercase;letter-spacing:.09em}.hero-status strong{font-size:24px;color:var(--accent);margin:4px 0}.hero-status small{color:var(--muted)}.stage-list{display:grid;gap:1px;background:var(--line);border:1px solid var(--line);border-radius:12px;overflow:hidden;margin:27px 0}.stage{background:var(--surface);padding:16px 18px;color:var(--text);text-decoration:none;display:grid;grid-template-columns:37px 1fr auto;align-items:center;gap:14px}.stage:hover{background:var(--surface2)}.stage-no{width:29px;height:29px;border:1px solid var(--line);border-radius:50%;display:grid;place-items:center;color:var(--muted);font-size:12px;font-weight:800}.stage.complete .stage-no{background:var(--accent);color:#09251e;border-color:var(--accent)}.stage small{display:block;color:var(--muted);margin-top:2px}.stage em{font-style:normal;font-size:11px;font-weight:800;color:var(--amber)}.stage.complete em{color:var(--accent)}.grid{display:grid;gap:18px;margin:24px 0}.grid.two{grid-template-columns:repeat(2,minmax(0,1fr))}.grid.three{grid-template-columns:repeat(3,minmax(0,1fr))}.panel{background:rgba(16,27,39,.9);border:1px solid var(--line);border-radius:12px;padding:23px}.panel.wide{min-width:0}.page-head{margin-bottom:24px}.state-banner{border:1px solid #31526c;background:#0d1c2a;border-radius:10px;display:grid;grid-template-columns:repeat(3,1fr);padding:15px 20px;gap:14px}.state-banner strong{display:block;margin-top:3px;color:var(--accent);font-size:16px}.facts{display:grid;gap:10px;margin:16px 0}.facts div{display:flex;justify-content:space-between;gap:16px;padding-bottom:9px;border-bottom:1px solid rgba(157,176,196,.15)}.facts dt{color:var(--muted)}.facts dd{margin:0;text-align:right;font-weight:700;overflow-wrap:anywhere}.terminal-list,.blockers,.activity{list-style:none;padding:0;margin:16px 0}.terminal{display:flex;justify-content:space-between;align-items:center;gap:15px;border-top:1px solid rgba(157,176,196,.14);padding:13px 0}.terminal:first-child{border-top:0}.terminal small{display:block;color:var(--muted)}.terminal .action-form{margin:0}.terminal.selected strong{color:var(--accent)}.unavailable,.muted,.empty{color:var(--muted)}.blockers li{border-left:3px solid var(--amber);background:#201f1a;padding:10px 12px;margin:8px 0}.blockers strong{display:block;font-size:12px;color:var(--amber)}.blockers span,.blockers small{display:block;margin-top:3px}.blockers small{color:var(--muted)}label{display:grid;gap:6px;margin:11px 0;font-weight:700;font-size:13px}input,select{border:1px solid var(--line);background:#071018;color:var(--text);border-radius:7px;padding:10px;font:inherit;width:100%}.guided-field{margin:18px 0;padding-bottom:14px;border-bottom:1px solid rgba(157,176,196,.14)}.guided-field p{margin:4px 0}.check{display:flex;align-items:flex-start;gap:9px;font-weight:500;color:#c9d7e4}.check input{width:auto;margin-top:4px}.next-action{display:flex;flex-direction:column;gap:5px;border:1px solid #31526c;border-left:4px solid var(--accent);background:#0d1c2a;padding:15px 18px;border-radius:10px;margin:24px 0}.next-action span{font-size:10px;font-weight:800;letter-spacing:.1em;color:var(--muted)}.next-action strong{font-size:16px}.next-action a{align-self:flex-start;margin-top:5px}.emergency-panel{display:flex;justify-content:space-between;gap:20px;align-items:center;border:1px solid #6b3540;background:#251419;padding:16px 20px;border-radius:10px;margin:18px 0}.emergency-panel h2{margin:3px 0}.emergency-panel p{margin:0;color:#d8c3c7}.emergency-panel .action-form{margin:0 0 8px}.rules{padding-left:20px;color:#c8d6e3}.rules li{margin:9px 0}code{color:var(--blue);overflow-wrap:anywhere}.notice{border:1px solid var(--line);border-left:4px solid var(--blue);background:var(--surface);padding:12px 16px;margin-bottom:21px;border-radius:8px}.notice p{margin:3px 0 0}.notice.warn{border-left-color:var(--amber)}.notice.error{border-left-color:var(--danger)}.step-card{display:flex;flex-direction:column}.step-card .action-form:last-child{margin-top:auto}.activity li{display:flex;gap:15px;padding:12px 0;border-bottom:1px solid rgba(157,176,196,.15)}.activity span{color:var(--muted);font-size:12px;min-width:90px}@media(max-width:900px){.app{grid-template-columns:1fr}aside{border-right:0;border-bottom:1px solid var(--line);padding:15px;gap:15px}.brand{width:max-content}nav{grid-template-columns:repeat(6,1fr);overflow:auto}.side-note{display:none}main{padding:0 18px 35px}.hero{padding:26px;display:block}.hero-status{margin-top:25px;border-left:0;border-top:1px solid rgba(255,255,255,.15);padding:18px 0 0}.grid.two,.grid.three{grid-template-columns:1fr}.state-banner{grid-template-columns:1fr}.topbar{margin-bottom:23px}.terminal{align-items:flex-start;flex-direction:column}}@media(max-width:560px){nav a{font-size:12px;padding:7px}.topbar{height:auto;padding:15px 0;gap:12px}.top-actions{gap:9px}.stage{grid-template-columns:30px 1fr}.stage em{display:none}.facts div{display:block}.facts dd{text-align:left;margin-top:2px}}
'''


# -- HTTP transport ----------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    server: "WorkstationServer"

    def _send(self, status: int, body: bytes = b"", headers: Mapping[str, str] | None = None) -> None:
        self.send_response(int(status))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", csp_header())
        for key, value in (headers or {}).items():
            self.send_header(str(key), str(value))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def _html(self, status: int, html: str, headers: Mapping[str, str] | None = None) -> None:
        self._send(status, html.encode("utf-8"), {"Content-Type": "text/html; charset=utf-8", **(headers or {})})

    def _loopback_request(self) -> bool:
        if loopback_host_allowed(self.headers.get_all("Host")):
            return True
        self._send(
            HTTPStatus.FORBIDDEN,
            b"Loopback Host header required.\n",
            {"Content-Type": "text/plain; charset=utf-8"},
        )
        return False

    def do_GET(self) -> None:  # noqa: N802
        if not self._loopback_request():
            return
        parsed = urlparse(self.path)
        status, html = self.server.app.page(parsed.path, parse_qs(parsed.query, keep_blank_values=True))
        self._html(status, html)

    def do_HEAD(self) -> None:  # noqa: N802
        if not self._loopback_request():
            return
        parsed = urlparse(self.path)
        status, html = self.server.app.page(parsed.path, parse_qs(parsed.query, keep_blank_values=True))
        self._html(status, html)

    def do_POST(self) -> None:  # noqa: N802
        if not self._loopback_request():
            return
        parsed = urlparse(self.path)
        prefix = "/actions/"
        if not parsed.path.startswith(prefix) or "/" in parsed.path[len(prefix):]:
            self._html(HTTPStatus.NOT_FOUND, _render_document(self.server.app, "Route unavailable", "unavailable", {}))
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = MAX_BODY_BYTES + 1
        if length < 0 or length > MAX_BODY_BYTES:
            self._html(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, _render_document(self.server.app, "Request refused", "unavailable", {}))
            return
        body = self.rfile.read(length).decode("utf-8", errors="replace")
        form = parse_qs(body, keep_blank_values=True)
        action = parsed.path[len(prefix):]
        status, path, message = self.server.app.act(action, form)
        if int(status) in (HTTPStatus.SEE_OTHER, HTTPStatus.FOUND):
            self._send(status, headers={"Location": path})
            return
        route = GET_ROUTES.get(path)
        if route is not None:
            self._html(status, _render_document(self.server.app, "Action refused", route[0], {"tone": "error", "message": message}))
        else:
            self._html(status, _render_document(self.server.app, "Action refused", "unavailable", {"tone": "error", "message": message}))

    def do_PUT(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_PATCH(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_DELETE(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def _method_not_allowed(self) -> None:
        if not self._loopback_request():
            return
        self._send(HTTPStatus.METHOD_NOT_ALLOWED, headers={"Allow": "GET, HEAD, POST"})

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class WorkstationServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], app: WorkstationApp) -> None:
        self.app = app
        super().__init__(address, _Handler)


def make_server(app: WorkstationApp, *, host: str = "127.0.0.1", port: int = 0) -> WorkstationServer:
    """Build a loopback-only server for the local terminal workstation."""

    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("remote_bind_refused")
    return WorkstationServer((host, int(port)), app)


__all__ = [
    "CREDENTIAL_FIELDS",
    "GET_ROUTES",
    "MAX_BODY_BYTES",
    "POST_ACTIONS",
    "WorkstationApp",
    "WorkstationServer",
    "csp_header",
    "make_server",
]
