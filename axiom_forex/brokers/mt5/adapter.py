"""The MT5 trading adapter: the only place AXIOM may place a real order.

Order of gates, in the order they are checked on every submission:

1. **local configuration** -- valid MT5 settings and ``TRADING_ENABLED``;
2. **local arming** -- an explicit in-process call that names the account and
   server; it never survives a restart and is dropped on any doubt;
3. **connection health** -- live terminal, trading allowed, exact account and
   server match;
4. **reconciliation health** -- no unresolved or in-flight MT5 order;
5. **strategy lifecycle** -- the owning strategy must be APPROVED *and* active;
6. **the existing hard-risk gate** -- ``LiveApprovalDecision.allowed`` with an intent
   that matches the one being submitted, field for field;
7. **instrument terms** -- catalog spec agrees with the broker's symbol;
8. **price and margin** -- fresh tick within the drift allowance, margin
   computable and coverable;
9. **protective stop** -- a configured broker-side stop distance, no open
   position of ours left unprotected, and, after the send, the broker's own
   position record echoing that stop back.  An entry whose stop cannot be
   attached is refused; one whose stop the broker does not report is recorded
   as unconfirmed, trading is disarmed, and no further entry is sent.

Only then is the write-ahead record persisted, exactly one ``order_send`` is
issued, and the answer is classified.  An unanswered order is recorded as
``UNRESOLVED``, trading is disarmed, and nothing further is sent until
reconciliation explains it.

Connecting, loading data, and starting the application never send an order:
:meth:`connect` has no submission path, and ``_armed`` starts ``False``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from functools import wraps
from threading import RLock
from typing import Any, Callable, Mapping, Sequence

from ...live.approval import LiveApprovalDecision, LiveOrderIntent
from ...live.instruments import CurrencyPairSpec
from ...request_id import is_safe_request_id

from ...config.mt5 import (
    MT5ExecutionMode,
    MT5Settings,
    MT5SettingsError,
    MT5TradingNotAuthorised,
    mask_account_login,
    normalise_pair_key,
    parse_stop_distance,
)
from .conformance import conformance_requirements
from .account import AccountTerms, account_terms, margin_for_order
from .identity import account_fingerprint as fingerprint_for_login
from .orders import (
    MT5OrderCheck,
    MT5OrderOutcome,
    MT5Position,
    MT5ProtectionOutcome,
    TRADE_ACTION_SLTP,
    broker_comment,
    build_market_request,
    check_order,
    close_volume_check,
    filling_for,
    netting_conflict,
    open_positions,
    protective_stop_price,
    send_order,
    send_protection_modification,
    stop_distance_points,
    stop_loss_confirmed,
    take_profit_price,
)
from .reconcile import (
    MT5_BLOCKING_STATES,
    MT5_FINAL_STATES,
    PositionReconciliation,
    RecoveryResult,
    reconcile_positions,
    reconcile_record,
)
from .symbols import (
    SymbolCrossCheck,
    broker_terms_candidate,
    require_data,
    require_trading,
    to_broker_volume,
)
from .terminal import (
    ACCOUNT_MODE_UNCONFIRMED,
    TIME_BASIS_UNCONFIRMED,
    TIME_BASIS_UTC,
    MT5DataRefused,
    MT5Error,
    MT5Terminal,
    MT5TerminalStatus,
    quote_age_seconds,
)

CAPABILITY_VERSION = "1"

# Protection amendments are mutations too, but they do not have fill volume.
# Keep their journal separate from market-order recovery records.  A pending or
# unreadable journal entry is a broker-mutation blocker, never permission to
# replay an SL/TP request.
PROTECTION_SNAPSHOT_KIND = "mt5_protection_modification"
PROTECTION_JOURNAL_BLOCKER = "__protection_journal_unavailable__"
PROTECTION_FINAL_STATES = frozenset({"CONFIRMED", "REJECTED", "REFUSED"})
BROKER_ID = "mt5_terminal"

#: A durable epoch marks an identity-authority boundary before a connection
#: profile can be replaced. The value is account-free: it records only that
#: previously armed local authority was retired.
PROFILE_AUTHORITY_EPOCH_ID = "axiom-profile-authority-epoch"
PROFILE_AUTHORITY_EPOCH_KIND = "MT5_PROFILE_AUTHORITY_EPOCH"

# Stable, non-sensitive diagnostics for the profile-replacement authority
# boundary. These never contain a database path, terminal identity, account, or
# exception message: callers may safely map them to an operator-facing Setup
# refusal without leaking an implementation detail.
PROFILE_AUTHORITY_RUNTIME_CLEAR_UNAVAILABLE = "mt5_profile_authority_runtime_clear_unavailable"
PROFILE_AUTHORITY_EPOCH_CLOCK_UNAVAILABLE = "mt5_profile_authority_epoch_clock_unavailable"
PROFILE_AUTHORITY_EPOCH_WRITE_UNAVAILABLE = "mt5_profile_authority_epoch_write_unavailable"
PROFILE_AUTHORITY_AUDIT_UNAVAILABLE = "mt5_profile_authority_audit_unavailable"


@dataclass(frozen=True)
class MT5BrokerCapabilities:
    """What the official MT5 adapter can do under the LIVE safety gates."""

    broker_id: str = BROKER_ID
    capability_version: str = CAPABILITY_VERSION
    execution_mode: str = "LIVE_TRADING"
    supports_live_orders: bool = True
    supports_partial_fills: bool = True
    supports_netting: bool = True
    supports_hedging: bool = True
    order_types: frozenset[str] = frozenset(
        {"MARKET_DEAL", "CLOSE_POSITION", "MODIFY_POSITION_PROTECTION"}
    )
    provider: str = "official_metatrader5_python"
    requires_installed_terminal: bool = True
    calendar_source: str = "broker_symbol_and_terminal"

    def audit_view(self) -> dict[str, Any]:
        return {
            "broker_id": self.broker_id,
            "capability_version": self.capability_version,
            "execution_mode": self.execution_mode,
            "supports_live_orders": self.supports_live_orders,
            "supports_partial_fills": self.supports_partial_fills,
            "supports_netting": self.supports_netting,
            "supports_hedging": self.supports_hedging,
            "order_types": sorted(self.order_types),
            "provider": self.provider,
            "requires_installed_terminal": self.requires_installed_terminal,
            "calendar_source": self.calendar_source,
        }


@dataclass(frozen=True)
class MT5OrderReceipt:
    """Durable record of one live submission attempt."""

    submission_id: str
    request_id: str
    state: str
    live: bool
    mode: str
    account_fingerprint: str
    account_server: str
    created_at: datetime
    decision_id: str
    outcome: MT5OrderOutcome
    capabilities: MT5BrokerCapabilities
    preflight: Mapping[str, Any] = field(default_factory=dict)

    def audit_view(self) -> dict[str, Any]:
        return {
            "submission_id": self.submission_id,
            "request_id": self.request_id,
            "state": self.state,
            "live": self.live,
            "mode": self.mode,
            "account_fingerprint": self.account_fingerprint,
            "account_server": self.account_server,
            "created_at": self.created_at,
            "decision_id": self.decision_id,
            "outcome": self.outcome.audit_view(),
            "preflight": dict(self.preflight),
            "capabilities": self.capabilities.audit_view(),
        }


class MT5SubmitRefused(MT5Error):
    """A live order was refused before submission.  Nothing was sent."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _account_serialized(method):
    """Keep account readback, arming, and broker mutation mutually exclusive.

    MT5 has one process-wide Python connection. A terminal-side identity change
    must not interleave with an order path authorized for the prior identity.
    ``RLock`` deliberately permits guarded public methods to call helpers.
    """

    @wraps(method)
    def guarded(self, *args, **kwargs):
        with self.account_identity_lock:
            return method(self, *args, **kwargs)

    return guarded


class MT5TradingAdapter:
    """Metadata, market data, and live execution over one MT5 terminal."""

    def __init__(
        self,
        *,
        settings: MT5Settings,
        repository: Any,
        audit_log: Any,
        lifecycle_lookup: Callable[[str], Any] | None = None,
        clock: Callable[[], datetime] | None = None,
        capabilities: MT5BrokerCapabilities | None = None,
        account_profile_check: Callable[[AccountTerms], Sequence[str]] | None = None,
        terminal_factory: Callable[[], Any] | None = None,
        terminal_selection_factory: Callable[[], dict[str, Any] | None] | None = None,
    ):
        # All adapter-side account readback, arming, and execution routes share
        # one re-entrant critical section. AXIOM never asks MT5 to sign in or
        # change the account selected in the terminal.
        self.account_identity_lock = RLock()
        #: True only while the account identity read at Connect remains the one
        #: this adapter is willing to authorize.  A later terminal-side account
        #: change is reported truthfully but requires disconnect/reconnect.
        self._identity_verified = True
        self.settings = settings
        self.repository = repository
        self.audit_log = audit_log
        # Set only to one of the stable PROFILE_AUTHORITY_* codes while Setup is
        # retiring a profile. It is deliberately separate from generic broker
        # errors so the UI never needs to inspect exception text.
        self.profile_authority_invalidation_reason = ""
        self.lifecycle_lookup = lifecycle_lookup
        self.clock = clock or _utc_now
        self.capabilities = capabilities or MT5BrokerCapabilities()
        self._terminal: MT5Terminal | None = None
        self._status: MT5TerminalStatus | None = None
        self._terms: AccountTerms | None = None
        #: Trading authorisation is the operator's local setting plus an
        #: explicit arming call.  It deliberately does NOT name an account:
        #: the account is whichever one the terminal has selected.
        self._armed = False
        self._armed_fingerprint: str | None = None
        #: An armed adapter is still unable to submit until the workstation has
        #: explicitly started its injected execution session.  This closes the
        #: gap between "arm" (a readiness validation) and "start" (the only
        #: lifecycle transition that may permit a broker mutation).
        self._execution_active = False
        #: The workflow binds itself once by object identity.  A browser action
        #: cannot manufacture this in-process capability, and an embedding that
        #: does not provide the gate remains fail-closed.
        self._execution_controller: object | None = None
        #: Every broker mutation must also arrive through the workflow-owned
        #: router.  This prevents an injected worker from treating a successful
        #: Start as permission to call the low-level adapter directly.
        self._execution_router: object | None = None
        #: Login alone is not sufficient identity: the same numeric login on a
        #: different server or account mode must never retain an old arm.
        self._armed_identity: tuple[int, str, int] | None = None
        self._account_validated: dict[str, Any] | None = None
        self.account_profile_check = account_profile_check
        #: When supplied, :meth:`connect` adopts the terminal this callable
        #: returns **if it is already connected** instead of opening a second
        #: session to the same terminal process.  One process, one terminal
        #: connection: a second ``initialize``/``shutdown`` pair would belong to
        #: the same process-wide session and could tear down the operator's
        #: observation connection underneath them.
        self.terminal_factory = terminal_factory
        #: Adoption is bound to one selected process: the adopted session's
        #: terminal must report the selected executable's folder, and order
        #: submission re-checks that binding. A missing selection fails closed;
        #: this adapter never falls back to a configured path alone.
        self.terminal_selection_factory = terminal_selection_factory
        self._selection_binding: dict[str, Any] | None = None
        self._symbol_cache: dict[str, tuple[str, Any]] = {}
        self._last_recovery: tuple[RecoveryResult, ...] = ()
        #: ``(login, server, trade_mode)`` of the account last observed.
        self._account_identity: tuple[int, str, int] | None = None
        self._account_changes: tuple[dict[str, Any], ...] = ()
        #: Last observed account fingerprint, kept across a disconnect so order
        #: records can still be attributed during reporting.
        self._fingerprint_cache: str = ""
        #: Request-id idempotency for non-volume SL/TP actions. Unresolved
        #: outcomes are reconciled against the position read-back, never resent.
        self._protection_modification_results: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        self._protection_journal_error = ""
        self._load_protection_modification_journal()

    # -- connection -----------------------------------------------------

    @property
    def terminal(self) -> MT5Terminal:
        if self._terminal is None:
            raise MT5Error("mt5_not_connected")
        return self._terminal

    @property
    def connected(self) -> bool:
        return self._terminal is not None and self._terminal.connected

    @property
    def armed(self) -> bool:
        return self._armed

    @property
    def execution_active(self) -> bool:
        """Whether the bound workflow has explicitly started execution.

        This is deliberately stricter than local arming.  It is checked at the
        beginning of every broker mutation so no caller can turn a successful
        attach, authorization, or arm action into an early order.
        """

        return bool(self._execution_active and self._armed)

    @_account_serialized
    def bind_execution_controller(self, controller: object) -> None:
        """Bind the one LIVE workflow allowed to open the execution gate.

        Binding is process-local and identity based.  It sends nothing, does not
        connect a terminal, and refuses replacement while authority could exist.
        """

        if controller is None:
            raise MT5SubmitRefused("mt5_execution_controller_invalid")
        current = self._execution_controller
        if current is not None and current is not controller:
            raise MT5SubmitRefused("mt5_execution_controller_already_bound")
        if self._execution_active:
            raise MT5SubmitRefused("mt5_execution_already_started")
        self._execution_controller = controller

    @_account_serialized
    def bind_execution_router(self, router: object) -> None:
        """Bind the workflow-owned dispatch route required for broker mutation.

        This is a local capability binding only. It does not attach, arm, start,
        read a terminal, or send a request. Replacing a router while execution is
        active is refused instead of silently changing the submission path.
        """

        if router is None:
            raise MT5SubmitRefused("mt5_execution_router_invalid")
        current = self._execution_router
        if current is not None and current is not router:
            raise MT5SubmitRefused("mt5_execution_router_already_bound")
        if self._execution_active:
            raise MT5SubmitRefused("mt5_execution_already_started")
        self._execution_router = router

    @property
    def execution_router_bound(self) -> bool:
        return self._execution_router is not None

    @_account_serialized
    def activate_execution(self, *, controller: object) -> None:
        """Open the mutation gate immediately before an explicit Start.

        Only the workflow object registered above can perform this transition.
        The method performs no broker call; it merely records the final local
        precondition that :meth:`submit` and protection amendments require.
        """

        if controller is not self._execution_controller:
            raise MT5SubmitRefused("mt5_execution_controller_unrecognized")
        if not self._armed or not self.armed_account_matches_current:
            raise MT5SubmitRefused("mt5_execution_not_armed")
        if not self.account_is_demo or not self.account_mode_confirmed:
            raise MT5SubmitRefused("mt5_demo_account_required")
        session = getattr(controller, "session", None)
        strategy_id = str(getattr(session, "strategy_id", "") or "").strip()
        if strategy_id == "axiom_m1_trend_starter_v1" or self._starter_risk_fields_present():
            # Start is a broker-mutation boundary for every route, including
            # closes and SL/TP amendments.  Do not let an incomplete starter
            # profile open that boundary merely because the worker is injected.
            # The exact starter identity is checked too: blank risk fields must
            # not turn a missing policy into an apparently ready Start action.
            self._exit_policy(strategy_id)
        selection_problem = self._selection_problem(self._terminal)
        if selection_problem is not None:
            raise MT5SubmitRefused(*selection_problem)
        self._execution_active = True
        self._audit("MT5_EXECUTION_GATE_OPENED", allowed=True, live=False)

    @_account_serialized
    def deactivate_execution(self, *, reason: str = "operator") -> None:
        """Close the mutation gate before stopping, disconnecting, or disarming."""

        was_active = self._execution_active
        self._execution_active = False
        if was_active:
            self._audit(
                "MT5_EXECUTION_GATE_CLOSED",
                allowed=False,
                reason=str(reason or "operator"),
                live=False,
            )

    @_account_serialized
    def connect(self) -> MT5TerminalStatus:
        """Open the terminal and run recovery.  Never sends an order."""

        validation = self.settings.validate()
        if not validation.valid:
            raise MT5SubmitRefused("mt5_settings_invalid", validation.reason)
        if not self.settings.use_existing_session:
            raise MT5SubmitRefused(
                "mt5_existing_session_required",
                "AXIOM only adopts a terminal the operator already opened and signed in",
            )
        self.disarm(reason="connect")
        # The adapter never opens its own path-only MT5 session. It must adopt
        # the already-connected observation session for one operator-selected
        # PID/path binding; otherwise the official API could resolve a path to a
        # different process (or start one) between observation and execution.
        self._selection_binding = self._read_selection_binding()
        if self._selection_binding is None:
            raise MT5SubmitRefused(
                "mt5_selected_terminal_required",
                "select one running terminal in Setup before attaching the LIVE adapter",
            )
        adopted = self._adoptable_terminal()
        if adopted is None:
            raise MT5SubmitRefused(
                "mt5_selected_terminal_not_connected",
                "the selected observation terminal is not available to share",
            )
        return self._finish_connect(adopted, adopted.status())

    def _adoptable_terminal(self) -> Any:
        """The already-connected terminal to share, or ``None``.

        When the operator selected one running terminal, only *that* process may
        be adopted: the session's terminal reports the folder it runs from, and a
        different folder is refused.  The observation source, this adapter and
        every order route then share one session -- one process, never two.
        """

        if self.terminal_factory is None:
            return None
        try:
            candidate = self.terminal_factory()
        except Exception:
            return None
        if candidate is None or not getattr(candidate, "connected", False):
            return None
        if self._selection_binding is not None:
            problem = self._selection_problem(candidate)
            if problem is not None:
                raise MT5SubmitRefused(*problem)
        return candidate

    def _selection_problem(self, terminal: Any) -> tuple[str, str] | None:
        """Does this connected session run the selected terminal's executable?

        The terminal reports the folder it runs from (``terminal_info().path``)
        and the process id (``terminal_info().process_id`` or ``terminal_pid``).
        Nothing is claimed when that is unavailable; when it is available and
        names another folder or pid, the session and the selection disagree and the
        adapter refuses rather than trading through an unnamed process.
        """

        # The binding is captured at connect.  Re-reading it on every order is a
        # tamper/race check, not an opportunity to silently adopt a new choice:
        # a changed or cleared selection must disconnect and reconnect first.
        binding = self._selection_binding
        if self.terminal_selection_factory is not None:
            current = self._read_selection_binding()
            if current != binding:
                # A fresh process-table refusal is stronger and more useful than
                # a generic changed-binding label.  In particular, a second
                # process with this executable path makes the official API
                # ambiguous even though the original PID/path tuple still reads
                # the same.
                current_problem = (
                    str(current.get("problem") or "")
                    if isinstance(current, Mapping)
                    else ""
                )
                if current_problem:
                    return (
                        current_problem,
                        str(
                            current.get("problem_detail")
                            or "the selected terminal is no longer safe to use"
                        ),
                    )
                if binding is not None and current is None:
                    return (
                        "mt5_terminal_selection_lost",
                        "the connected session no longer has its terminal selection",
                    )
                return (
                    "mt5_terminal_selection_changed",
                    "disconnect before changing the terminal selection",
                )
        if binding is None or terminal is None:
            return None
        binding_problem = str(binding.get("problem") or "")
        if binding_problem:
            return (
                binding_problem,
                str(binding.get("problem_detail") or "the selected terminal is no longer safe to use"),
            )
        from .terminals import SelectionError, TerminalChoice, attach_path_problem

        try:
            info = terminal.status()
        except Exception as exc:
            return ("mt5_terminal_status_unavailable", type(exc).__name__)
        choice = TerminalChoice(
            configured_path="",
            executable_path=str(binding.get("executable_path") or ""),
            pid=int(binding.get("pid") or 0),
            label=str(binding.get("label") or ""),
        )
        problem: SelectionError | None = attach_path_problem(choice, info)
        return (problem.reason, problem.detail) if problem is not None else None

    @staticmethod
    def _selection_audit_view(binding: Mapping[str, Any] | None) -> dict[str, Any]:
        """Expose only safe selected-process facts outside the binding guard.

        The private binding retains the executable path so order routes can prove
        the official API did not attach elsewhere. Status/audit callers receive
        a label, PID, and stable refusal category only; a local filesystem path
        never crosses that boundary.
        """

        if not isinstance(binding, Mapping):
            return {}
        view: dict[str, Any] = {
            "selected": bool(binding),
            "label": str(binding.get("label") or "selected terminal"),
            "pid": int(binding.get("pid") or 0),
        }
        problem = str(binding.get("problem") or "")
        if problem:
            view["problem"] = problem
        return view

    def _read_selection_binding(self) -> dict[str, Any] | None:
        if self.terminal_selection_factory is None:
            return None
        try:
            binding = self.terminal_selection_factory()
        except Exception as exc:
            # An unreadable process proof is distinct from no selection, but both
            # fail closed before adoption, arming, or every broker mutation.
            return {
                "problem": "mt5_terminal_probe_failed",
                "problem_detail": type(exc).__name__,
            }
        return dict(binding) if isinstance(binding, Mapping) else None

    def _finish_connect(self, terminal: Any, status: MT5TerminalStatus) -> MT5TerminalStatus:
        self._terminal = terminal
        # Keep terminal quote freshness on the same UTC clock as adapter gates;
        # tests can inject deterministic clocks and production uses real UTC.
        terminal.clock = self.clock
        self._status = status
        self._terms = account_terms(status)
        self._account_identity = (
            status.account_login,
            status.account_server,
            status.trade_mode,
        )
        # The account was just read back from the exact terminal the observation
        # source connected.  It is the only point that restores execution
        # eligibility after a terminal-side account change.
        self._identity_verified = True
        self._account_validated = None
        self._fingerprint_cache = self.account_fingerprint(status.account_login)
        self._symbol_cache.clear()
        self._audit(
            "MT5_TERMINAL_CONNECTED",
            allowed=True,
            account_login=status.account_login,
            account_server=status.account_server,
            trade_mode=status.trade_mode_name,
            margin_mode=status.margin_mode_name,
            trade_allowed=status.trade_allowed,
            mode=self.settings.mode_value,
            account_mode=status.account_mode,
            live=False,
        )
        self.validate_account_terms()
        self.recover()
        return status

    @_account_serialized
    def disconnect(self, *, reason: str = "operator") -> None:
        self.disarm(reason=reason)
        if self._terminal is not None:
            self._terminal.disconnect()
        self._audit("MT5_TERMINAL_DISCONNECTED", allowed=True, reason=reason, live=False)
        self._terminal = None
        self._status = None
        self._terms = None
        self._identity_verified = False
        self._selection_binding = None
        self._symbol_cache.clear()

    # -- profile authority invalidation ------------------------------------

    def _clear_profile_runtime(self) -> None:
        """Drop in-memory authority tied to the current attached identity.

        This never asks MetaTrader 5 to authenticate, change accounts, or close a
        broker position.  It is used before Setup replaces a profile so stale
        caches and an armed adapter cannot cross an identity boundary.
        """

        self.disarm(reason="profile_authority_invalidated")
        self._status = None
        self._terms = None
        self._account_identity = None
        self._fingerprint_cache = ""
        self._account_validated = None
        self._symbol_cache.clear()
        self._last_recovery = ()
        self._protection_modification_results.clear()
        self._protection_journal_error = ""
        self._load_protection_modification_journal()
        self._identity_verified = False

    def _write_authority_invalidation_epoch(self) -> bool:
        """Durably consume approvals before a connection profile changes."""

        self.profile_authority_invalidation_reason = ""
        try:
            now = self.clock()
        except Exception:
            self.profile_authority_invalidation_reason = PROFILE_AUTHORITY_EPOCH_CLOCK_UNAVAILABLE
            return False
        if not isinstance(now, datetime):
            self.profile_authority_invalidation_reason = PROFILE_AUTHORITY_EPOCH_CLOCK_UNAVAILABLE
            return False
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        else:
            now = now.astimezone(timezone.utc)
        payload = {"kind": PROFILE_AUTHORITY_EPOCH_KIND, "at": now.isoformat()}
        try:
            with self.repository.transaction():
                self.repository.save_snapshot(
                    PROFILE_AUTHORITY_EPOCH_ID,
                    PROFILE_AUTHORITY_EPOCH_KIND,
                    payload,
                )
        except Exception:
            self.profile_authority_invalidation_reason = PROFILE_AUTHORITY_EPOCH_WRITE_UNAVAILABLE
            return False
        try:
            self._audit(
                "MT5_PROFILE_APPROVALS_INVALIDATED",
                allowed=False,
                reason="setup_connection_profile_replaced",
                live=False,
            )
        except Exception:
            self.profile_authority_invalidation_reason = PROFILE_AUTHORITY_AUDIT_UNAVAILABLE
            return False
        return True

    @_account_serialized
    def invalidate_profile_authority(self) -> bool:
        """Revoke old-profile authority before Setup writes a replacement.

        Failure is deliberate and fail-closed: callers must refuse the settings
        write rather than carrying authorization to another selected terminal.
        """

        self.profile_authority_invalidation_reason = ""
        try:
            self._clear_profile_runtime()
        except Exception:
            self.profile_authority_invalidation_reason = PROFILE_AUTHORITY_RUNTIME_CLEAR_UNAVAILABLE
            return False
        self._selection_binding = None
        return self._write_authority_invalidation_epoch()

    # -- account mode and redaction -------------------------------------

    @property
    def armed_account_matches_current(self) -> bool:
        """Would an order go to the account arming was confirmed for?"""

        if not self._armed or not self._armed_fingerprint:
            return False
        if self._status is None or not self._identity_verified:
            return False
        # A retained arm is never an execution authorization when the selected
        # process cannot currently be proven.  The mutation routes repeat this
        # check immediately before broker calls; exposing the same fact here
        # keeps status/UI from claiming authority in the intervening state.
        if self._selection_problem(self._terminal) is not None:
            return False
        return (
            self.account_fingerprint() == self._armed_fingerprint
            and self._armed_identity == self._account_identity
        )

    @property
    def account_mode(self) -> str:
        """The account mode the terminal reports right now, if known."""

        if self._status is None:
            return ACCOUNT_MODE_UNCONFIRMED
        return self._status.account_mode

    @property
    def account_mode_confirmed(self) -> bool:
        return bool(self._status and self._status.account_mode_confirmed)

    @property
    def account_is_demo(self) -> bool:
        """True only for a positively reported, confirmed DEMO mode."""

        return self.account_mode == "DEMO" and self.account_mode_confirmed

    def account_fingerprint(self, login: int | None = None) -> str:
        """Stable, non-reversible account identifier for audits and reports."""

        if login is None:
            if self._status is not None:
                login = self._status.account_login
            elif self._account_identity is not None:
                login = self._account_identity[0]
            else:
                return ""
        return fingerprint_for_login(login)

    def redacted_account(self) -> dict[str, Any]:
        """The account facts an operator or report may see.  No identifiers."""

        if self._status is None or self._terms is None:
            return {
                "identified": False,
                "account_mode": ACCOUNT_MODE_UNCONFIRMED,
                "account_mode_confirmed": False,
                "balance_reporting": "withheld",
            }
        return {
            "identified": True,
            "login": "<redacted>",
            "account_fingerprint": self.account_fingerprint(),
            "server": self._status.account_server,
            "account_mode": self._status.account_mode,
            "account_mode_confirmed": self._status.account_mode_confirmed,
            "trade_mode": self._status.trade_mode,
            "is_demo": self.account_is_demo,
            "currency": self._terms.currency,
            "leverage": self._terms.leverage,
            "margin_mode": self._terms.margin_mode,
            "position_accounting": self._terms.position_accounting,
            "trade_allowed": self._terms.trade_allowed,
            # Balances, equity, margin, and free margin are never reported.
            "balance_reporting": "withheld",
            "profit_reporting": "withheld",
        }

    def validate_account_terms(self) -> dict[str, Any]:
        """Validate the *currently selected* account's own terms.

        Nothing here is inherited from another account: currency, leverage,
        margin/position accounting, and any declared profile are read from the
        terminal for this account and checked on their own.  This deployment
        is strictly demo-only: an unconfirmed or real account invalidates the
        terms and therefore also blocks authorization and every order route.
        """

        problems: list[str] = []
        notes: list[str] = []
        if self._status is None or self._terms is None:
            report = {
                "valid": False,
                "problems": ["account_terms_unavailable"],
                "notes": notes,
                "account": self.redacted_account(),
                "validated_at": self.clock(),
            }
            self._account_validated = report
            return report

        terms = self._terms
        if not terms.currency:
            problems.append("account_currency_missing")
        if terms.leverage <= 0:
            problems.append("account_leverage_missing")
        if str(terms.position_accounting).startswith("UNSUPPORTED"):
            problems.append("position_accounting_unsupported")
        if not terms.trade_allowed:
            problems.append("terminal_trading_not_allowed")
        if not self.account_is_demo or not self.account_mode_confirmed:
            problems.append(
                "real_account_forbidden"
                if self._status.account_mode == "REAL"
                else "account_mode_not_confirmed_demo"
            )

        declared_currency = self.settings.declared_account_currency
        if declared_currency and terms.currency != declared_currency.strip().upper():
            problems.append("account_currency_mismatch")
        declared_leverage = self.settings.declared_leverage
        if declared_leverage is not None and int(declared_leverage) != terms.leverage:
            problems.append("account_leverage_mismatch")
        if self.account_profile_check is not None:
            try:
                problems.extend(str(item) for item in self.account_profile_check(terms))
            except Exception as exc:
                problems.append(f"account_profile_check_failed:{type(exc).__name__}")

        report = {
            "valid": not problems,
            "problems": sorted(set(problems)),
            "notes": notes,
            "account": self.redacted_account(),
            "account_id": self.account_fingerprint(),
            "declared_account_currency": declared_currency,
            "declared_leverage": declared_leverage,
            "validated_at": self.clock(),
        }
        self._account_validated = report
        self._audit(
            "MT5_ACCOUNT_TERMS_VALIDATED",
            allowed=report["valid"],
            reason=",".join(report["problems"]) or "valid",
            account_mode=self._status.account_mode,
            account_server=self._status.account_server,
            account_currency=terms.currency,
            live=False,
        )
        return report

    @_account_serialized
    def _ensure_account_current(self) -> dict[str, Any]:
        """Read the current terminal identity without accepting a replacement.

        The status read is reflected in AXIOM's redacted account view, so an
        operator is never shown a stale identity. It is not authorization to
        trade through a changed terminal identity: any change revokes arming and
        remains unverified until an explicit disconnect/reconnect re-reads the
        selected terminal under the configured identity.
        """

        if not self.connected or self._terminal is None:
            raise MT5SubmitRefused("mt5_not_connected")
        # Account identity is also process-bound.  A refresh must not turn an
        # arbitrary MT5 session into the displayed account merely because a
        # selected process disappeared, changed, or became path-ambiguous after
        # Connect.  This gate is read-only but is deliberately shared with the
        # mutation routes below: no account readback is accepted off-binding.
        selection_problem = self._selection_problem(self._terminal)
        if selection_problem is not None:
            raise MT5SubmitRefused(*selection_problem)
        try:
            fresh = self._terminal.status()
        except MT5Error as exc:
            self._audit(
                "MT5_ACCOUNT_REFRESH_FAILED",
                allowed=False,
                reason=exc.reason,
                live=False,
            )
            raise MT5SubmitRefused("mt5_account_refresh_failed", exc.reason) from exc

        previous = self._account_identity
        identity = (fresh.account_login, fresh.account_server, fresh.trade_mode)
        changed = previous is not None and identity != previous
        previous_fingerprint = self._armed_fingerprint
        was_armed = self._armed
        # Record the terminal's actual answer first so every status/UI read is
        # truthful.  A changed identity is deliberately not made executable.
        self._status = fresh
        self._account_identity = identity
        self._fingerprint_cache = self.account_fingerprint(fresh.account_login)
        if changed:
            self._identity_verified = False
            self.disarm(reason="terminal_account_changed")
        try:
            self._terms = account_terms(fresh)
        except MT5Error as exc:
            self._terms = None
            self._account_validated = None
            self._audit(
                "MT5_ACCOUNT_TERMS_REFUSED",
                allowed=False,
                reason=exc.reason,
                account_mode=fresh.account_mode,
                live=False,
            )
            raise MT5SubmitRefused("mt5_account_terms_refused", exc.reason) from exc

        if changed:
            # Instrument resolution, cached specs, and reconciliation baselines
            # belong to the previous account.  Clearing them is not an adoption
            # of the new account; Connect is the only re-verification boundary.
            self._symbol_cache.clear()
            self._account_validated = None
            self._last_recovery = ()
            entry = {
                "to_mode": fresh.account_mode,
                "to_server": fresh.account_server,
                "account_fingerprint": self.account_fingerprint(),
                "previous_account_fingerprint": previous_fingerprint or "",
                "trading_authorisation": "revoked" if was_armed else "unverified",
                "state_reset": ["symbol_cache", "account_validation", "recovery_view"],
                "changed_at": self.clock(),
            }
            self._account_changes = self._account_changes + (entry,)
            self._audit(
                "MT5_ACCOUNT_CHANGED",
                allowed=False,
                reason="terminal_account_changed_reconnect_required",
                account_mode=fresh.account_mode,
                account_server=fresh.account_server,
                live=False,
            )
        return self.validate_account_terms()

    def account_state(self) -> dict[str, Any]:
        """Everything account-scoped, for audits and reports."""

        validation = self._account_validated or {
            "valid": False,
            "problems": ["account_not_validated"],
            "notes": [],
        }
        return {
            "account": self.redacted_account(),
            "account_id": self.account_fingerprint() if self._status else "",
            # The trading setting is separate from authorization; a confirmed
            # DEMO account is additionally required by the demo-only gate.
            "trading_enabled_setting": self.settings.trading_enabled,
            "trading_mode_setting": self.settings.mode_label(),
            "armed": self._armed,
            "armed_for_account_fingerprint": self._armed_fingerprint or "",
            "identity_verified": self._identity_verified,
            "account_validated": dict(validation),
            "unresolved_orders": self.unresolved_request_ids(),
            "unresolved_protection_modifications": self.unresolved_protection_modification_ids(),
            "unattributed_orders": self.unattributed_blocking_orders(),
            "resolved_symbols": sorted(
                symbol for symbol, _ in self._symbol_cache.values()
            ),
            "account_changes": [dict(item) for item in self._account_changes],
        }

    @property
    def account_changes(self) -> tuple[dict[str, Any], ...]:
        return self._account_changes

    @_account_serialized
    def status(self) -> dict[str, Any]:
        selection_problem = (
            self._selection_problem(self._terminal)
            if self._terminal is not None
            else None
        )
        return {
            "broker_id": BROKER_ID,
            "provider": "official_metatrader5_python",
            "connected": self.connected,
            "terminal": self._status.audit_view() if self._status else None,
            "account": self._terms.audit_view() if self._terms else None,
            "settings": self.settings.audit_view(),
            "armed": self._armed,
            "execution_active": self.execution_active,
            "armed_account_fingerprint": self._armed_fingerprint or "",
            "armed_account_matches_current": self.armed_account_matches_current,
            "account_mode": self.account_mode,
            "account_mode_confirmed": self.account_mode_confirmed,
            "account_is_demo": self.account_is_demo,
            "account_fingerprint": self.account_fingerprint()
            if self._status is not None
            else "",
            "redacted_account": self.redacted_account(),
            "account_state": self.account_state(),
            "trading_enabled_setting": self.settings.trading_enabled,
            "execution_authorised": (
                self.settings.trading_enabled
                and self.armed_account_matches_current
            ),
            "identity_verified": self._identity_verified,
            "unresolved_orders": self.unresolved_request_ids(),
            "unresolved_protection_modifications": self.unresolved_protection_modification_ids(),
            "unattributed_orders": self.unattributed_blocking_orders(),
            "market_access_token_required": False,
            "last_recovery": [item.audit_view() for item in self._last_recovery],
            "token_required_by_broker": False,
            "capabilities": self.capabilities.audit_view(),
            "conformance": conformance_requirements(),
            "no_order_on_connect": True,
            #: Which running terminal this adapter's orders would go through.
            "terminal_selection": self._selection_audit_view(self._selection_binding),
            #: Fresh binding evidence for the status/UI surface.  It is separate
            #: from the immutable connection-time binding above so an operator
            #: can see why authority is false instead of inferring it from a
            #: stale success record.
            "terminal_selection_problem": (
                None
                if selection_problem is None
                else {
                    "reason": selection_problem[0],
                    "detail": selection_problem[1],
                }
            ),
        }

    # -- arming ---------------------------------------------------------

    @_account_serialized
    def arm_trading(
        self,
        *,
        confirm: str,
        account_login: int | None = None,
        server: str | None = None,
        account_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        """Explicit local authorisation to submit live orders.

        Authorisation is the operator's ``TRADING_ENABLED`` setting plus this
        call, **bound to one account identity** (login, server, and trade mode).
        AXIOM refreshes the terminal first, then records that identity.  If the
        terminal changed accounts since Connect, AXIOM shows the new redacted
        identity but disarms and requires disconnect/reconnect; it never arms an
        account merely because a stale status view named the old one.

        ``account_login``/``server``/``account_fingerprint`` are optional
        acknowledgements: when given they must name the account the terminal
        currently has selected, which catches the mistake of arming while looking
        at a different account.
        """

        if not self.connected:
            raise MT5SubmitRefused("mt5_not_connected")
        selection_problem = self._selection_problem(self._terminal)
        if selection_problem is not None:
            raise MT5SubmitRefused(*selection_problem)
        # Refresh before interpreting an acknowledgement or confirmation phrase.
        # Otherwise an account changed in MT5 between page render and this POST
        # could be armed based on a stale account number.
        validation = self._ensure_account_current()
        if not self._identity_verified:
            raise MT5SubmitRefused(
                "mt5_identity_changed_reconnect_required",
                "terminal account changed; disconnect and reconnect the selected terminal",
            )
        if not self.settings.trading_enabled:
            raise MT5TradingNotAuthorised(
                "mt5_trading_not_enabled", f"mode={self.settings.mode_label()}"
            )
        assert self._status is not None
        if account_login is not None and int(account_login) != self._status.account_login:
            raise MT5SubmitRefused("mt5_arming_account_mismatch")
        if server is not None and str(server) != self._status.account_server:
            raise MT5SubmitRefused("mt5_arming_server_mismatch")
        current_fingerprint = self.account_fingerprint()
        if account_fingerprint is not None and str(account_fingerprint).strip() != current_fingerprint:
            # The operator confirmed a different account than the one in front of
            # them.  Refuse: confirmation is only meaningful for what it names.
            raise MT5SubmitRefused(
                "mt5_arming_account_confirmation_mismatch", current_fingerprint
            )
        phrase = str(confirm).strip().upper()
        accepted = {"ENABLE LIVE TRADING", f"ENABLE LIVE TRADING {self._status.account_login}"}
        if phrase not in accepted:
            raise MT5SubmitRefused(
                "mt5_arming_confirmation_mismatch", "ENABLE LIVE TRADING"
            )
        if not self._status.trade_allowed:
            raise MT5SubmitRefused("mt5_terminal_trading_not_allowed")
        if not validation["valid"]:
            raise MT5SubmitRefused(
                "mt5_account_profile_invalid", ",".join(validation["problems"])
            )
        unresolved = self.unresolved_request_ids()
        if unresolved:
            raise MT5SubmitRefused("mt5_unresolved_order_present", ",".join(unresolved))
        self.reconcile_protection_modifications()
        unresolved_protection = self.unresolved_protection_modification_ids()
        if unresolved_protection:
            raise MT5SubmitRefused(
                "mt5_unresolved_protection_modification_present",
                ",".join(unresolved_protection),
            )
        # Re-arming is never a substitute for Start. A prior execution gate is
        # closed before the newly reviewed arm is recorded.
        self._execution_active = False
        self._armed = True
        self._armed_fingerprint = self.account_fingerprint()
        self._armed_identity = self._account_identity
        self._audit(
            "MT5_TRADING_ARMED",
            allowed=True,
            account_server=self._status.account_server,
            account_mode=self._status.account_mode,
            live=False,  # arming is not an order
        )
        return self.status()

    @_account_serialized
    def disarm(self, *, reason: str = "operator") -> None:
        was_armed = self._armed
        # Clear execution and authorization before logging: an audit sink
        # failure must never leave a session able to send an order after a
        # safety-triggered disarm request.
        self._execution_active = False
        self._armed = False
        self._armed_fingerprint = None
        self._armed_identity = None
        if was_armed:
            self._audit("MT5_TRADING_DISARMED", allowed=False, reason=reason, live=False)

    # -- instruments and data -------------------------------------------

    def symbol_for(self, spec: CurrencyPairSpec) -> str:
        identity = str(getattr(spec, "instrument_key", "") or spec.pair or "")
        cached = self._symbol_cache.get(identity)
        if cached and cached[1] is spec:
            return cached[0]
        symbol = self.terminal.resolve_symbol(spec)
        self._symbol_cache[identity] = (symbol, spec)
        return symbol

    def symbol_info(self, spec: CurrencyPairSpec):
        symbol = self.symbol_for(spec)
        return symbol, self.terminal.symbol_info(symbol)

    def cross_check(self, spec: CurrencyPairSpec) -> tuple[str, SymbolCrossCheck]:
        symbol, info = self.symbol_info(spec)
        from .symbols import cross_check as run_check

        return symbol, run_check(spec, info)

    def broker_terms(self, spec: CurrencyPairSpec) -> dict[str, Any]:
        _, info = self.symbol_info(spec)
        return broker_terms_candidate(spec, info)

    def quote(self, spec: CurrencyPairSpec):
        symbol = self.symbol_for(spec)
        _, info = self.symbol_info(spec)
        require_data(spec, info)
        return self.terminal.quote(spec, symbol)

    def bars(
        self,
        spec: CurrencyPairSpec,
        timeframe: str,
        *,
        start: datetime,
        end: datetime,
    ):
        from .terminal import aggregate_ticks_to_bars

        symbol = self.symbol_for(spec)
        _, info = self.symbol_info(spec)
        require_data(spec, info)
        ticks = self.terminal.ticks(symbol, start, end)
        return aggregate_ticks_to_bars(
            spec, symbol, timeframe, ticks, start=start, end=end
        )

    def positions(self, *, symbol: str | None = None) -> list[MT5Position]:
        return open_positions(self.terminal, symbol=symbol)

    def stop_requirement(
        self,
        spec: CurrencyPairSpec,
        *,
        text: str | None = None,
        symbol: str | None = None,
        info: Any = None,
    ) -> dict[str, Any]:
        """Everything needed to judge (and show) one symbol's broker-side stop.

        ``valid`` is true only when a distance is declared *with its unit*, it
        converts to a whole number of the broker's points, and it is at least the
        broker's own ``stops_level``.  Nothing is defaulted: a pair with no entry
        in ``protective_stops`` has no usable distance, however small the risk
        looks.
        """

        pair = str(
            getattr(spec, "instrument_key", "")
            or getattr(spec, "canonical_pair", "")
            or getattr(spec, "pair", "")
            or ""
        )
        declared = (
            str(text).strip()
            if text is not None
            else self.settings.stop_text_for(pair)
        )
        legacy = int(getattr(self.settings, "protective_stop_points", 0) or 0)
        result: dict[str, Any] = {
            "pair": pair,
            "broker_symbol": str(symbol or ""),
            "declared": declared,
            "unit": "",
            "distance": "",
            "distance_points": None,
            "distance_price": None,
            "point": None,
            "digits": None,
            "pip_size": None,
            "broker_min_points": None,
            "broker_min_price": None,
            "valid": False,
            "reason": "",
            "detail": "",
            "source": "settings" if text is None else "operator_input",
            "legacy_global_points_ignored": legacy,
            "connected": bool(getattr(self, "connected", False)),
        }
        parsed = parse_stop_distance(declared)
        if parsed is not None:
            result["distance"], result["unit"] = (
                format(Decimal(parsed[0]).normalize(), "f"),
                parsed[1],
            )
        if not declared:
            result["reason"] = "mt5_protective_stop_not_configured_for_symbol"
            result["detail"] = (
                f"no distance is declared for {normalise_pair_key(pair) or pair}"
            )
            return result
        if parsed is None:
            result["reason"] = "mt5_protective_stop_invalid"
            result["detail"] = "a distance needs one number and one unit (points or pips)"
            return result
        if not result["connected"]:
            result["reason"] = "mt5_not_connected"
            result["detail"] = "the broker's point size and minimum are unread"
            return result
        try:
            if symbol is None or info is None:
                resolved_symbol, resolved_info = self.symbol_info(spec)
                symbol = symbol or resolved_symbol
                info = info or resolved_info
        except Exception as exc:
            result["reason"] = str(getattr(exc, "reason", "") or "mt5_symbol_unresolved")
            result["detail"] = type(exc).__name__
            return result
        result["broker_symbol"] = str(symbol)
        point = getattr(info, "point", None)
        digits = int(getattr(info, "digits", 0) or 0)
        pip_size = None
        try:
            pip_size = spec.pip_size_decimal()
        except Exception:
            pip_size = None
        result.update(
            {
                "point": None if point is None else str(point),
                "digits": digits,
                "pip_size": None if pip_size is None else str(pip_size),
            }
        )
        points, problem = stop_distance_points(
            parsed[0], parsed[1], point=point, pip_size=pip_size
        )
        broker_min = int(getattr(info, "stops_level", 0) or 0)
        result["broker_min_points"] = broker_min
        if point is not None:
            result["broker_min_price"] = str(
                (Decimal(point) * Decimal(broker_min)).normalize()
            )
        if points is None:
            result["reason"] = problem
            result["detail"] = (
                f"{result['distance']} {result['unit']} cannot be expressed in the "
                f"broker's points (point={result['point']}, pip={result['pip_size']})"
            )
            return result
        result["distance_points"] = points
        result["distance_price"] = (
            None if point is None else str((Decimal(point) * Decimal(points)).normalize())
        )
        if broker_min and points < broker_min:
            result["reason"] = "mt5_protective_stop_below_broker_minimum"
            result["detail"] = (
                f"{points} point(s) is inside the broker's minimum of {broker_min}"
            )
            return result
        result["valid"] = True
        return result

    def unprotected_positions(self) -> list[dict[str, Any]]:
        """Positions this deployment placed that the broker reports without a stop.

        Raised, not swallowed: an unreadable position list is not evidence that
        every position is protected.
        """

        from .reconcile import unprotected_positions as _unprotected

        return list(_unprotected(self.positions(), magic=int(self.settings.magic)))

    # -- durable protection-mutation journal -----------------------------

    @staticmethod
    def _protection_snapshot_id(request_id: str) -> str:
        return f"mt5-protection:{request_id}"

    def _load_protection_modification_journal(self) -> None:
        """Restore durable SL/TP requests without treating missing evidence as safe."""

        try:
            snapshots = self.repository.list_snapshots(kind=PROTECTION_SNAPSHOT_KIND)
        except Exception:
            self._protection_journal_error = "mt5_protection_journal_unavailable"
            return
        for payload in snapshots:
            try:
                if not isinstance(payload, Mapping):
                    raise ValueError("protection_journal_payload_invalid")
                request_id = payload.get("request_id")
                if not is_safe_request_id(request_id):
                    raise ValueError("protection_journal_request_id_invalid")
                if payload.get("snapshot_id") != self._protection_snapshot_id(request_id):
                    raise ValueError("protection_journal_snapshot_mismatch")
                identity = payload.get("identity")
                result = payload.get("result")
                if not isinstance(identity, Mapping) or not isinstance(result, Mapping):
                    raise ValueError("protection_journal_record_invalid")
                if str(identity.get("request_id") or "") != request_id:
                    raise ValueError("protection_journal_identity_mismatch")
                if request_id in self._protection_modification_results:
                    raise ValueError("protection_journal_duplicate")
                self._protection_modification_results[request_id] = (
                    dict(identity), dict(result)
                )
            except Exception:
                # One corrupt durable record must not make the journal look empty.
                self._protection_modification_results.clear()
                self._protection_journal_error = "mt5_protection_journal_invalid"
                return

    def _store_protection_modification(
        self,
        request_id: str,
        identity: Mapping[str, Any],
        result: Mapping[str, Any],
    ) -> None:
        """Write the durable record and update the in-memory idempotency index."""

        stored_identity = dict(identity)
        stored_result = dict(result)
        self._protection_modification_results[request_id] = (stored_identity, stored_result)
        snapshot_id = self._protection_snapshot_id(request_id)
        try:
            existing = self.repository.get_snapshot(snapshot_id)
            if existing is not None:
                if not isinstance(existing, Mapping):
                    raise ValueError("protection_journal_existing_invalid")
                if (
                    str(existing.get("request_id") or "") != request_id
                    or existing.get("identity") != stored_identity
                ):
                    raise ValueError("protection_journal_request_id_reused")
                existing_result = existing.get("result")
                if not isinstance(existing_result, Mapping):
                    raise ValueError("protection_journal_existing_result_invalid")
                existing_state = str(existing_result.get("state") or "").upper()
                new_state = str(stored_result.get("state") or "").upper()
                # A pending write-ahead record is never a license to send the
                # same request again.  Final evidence is likewise not overwritten
                # by a later ambiguous result from another adapter instance.
                if new_state == "SUBMITTING" or (
                    existing_state in PROTECTION_FINAL_STATES
                    and existing_state != new_state
                ):
                    raise ValueError("protection_journal_state_regression")
            self.repository.save_snapshot(
                snapshot_id,
                PROTECTION_SNAPSHOT_KIND,
                {
                    "request_id": request_id,
                    "identity": stored_identity,
                    "result": stored_result,
                },
            )
        except Exception as exc:
            self._protection_journal_error = "mt5_protection_journal_unavailable"
            try:
                self.disarm(reason="protection_journal_write_failed")
            except Exception:
                pass
            raise MT5SubmitRefused(
                "mt5_protection_journal_unavailable", type(exc).__name__
            ) from exc

    # -- recover --------------------------------------------------------

    def _record_account_fingerprint(self, record: Mapping[str, Any]) -> str:
        """The account an order record belongs to, if it can be attributed."""

        explicit = str(record.get("account_fingerprint") or "")
        if explicit:
            return explicit
        try:
            login = int(record.get("account_login") or 0)
        except (TypeError, ValueError):
            return ""
        return self.account_fingerprint(login) if login > 0 else ""

    def _current_fingerprint(self) -> str:
        """Fingerprint of the selected account (also after a disconnect)."""

        if self._status is not None:
            return self.account_fingerprint()
        return self._fingerprint_cache

    def _mt5_orders(self) -> list[dict[str, Any]]:
        try:
            records = self.repository.list_orders()
        except Exception:
            return []
        return [
            record
            for record in records
            if str(record.get("broker_id", "")).lower() == BROKER_ID
        ]

    def account_orders(self) -> list[dict[str, Any]]:
        """MT5 order records belonging to the account selected right now.

        Another account's records are excluded: its unresolved orders,
        positions, and reservations are not this account's state and must not
        influence its risk decisions.
        """

        current = self._current_fingerprint()
        if not current:
            return []
        return [
            record
            for record in self._mt5_orders()
            if self._record_account_fingerprint(record) == current
        ]

    def unattributed_blocking_orders(self) -> list[str]:
        """Blocking records that cannot be attributed to any account.

        They are reported (so an operator can see them) but do not block this
        account, because attributing them to it would reuse another account's
        uncertainty.
        """

        blocking = []
        for record in self._mt5_orders():
            if str(record.get("state", "")).upper() in MT5_FINAL_STATES:
                continue
            if not self._record_account_fingerprint(record):
                blocking.append(str(record.get("request_id", "")))
        return sorted(item for item in blocking if item)

    def unresolved_request_ids(self) -> list[str]:
        """Blocking order ids for the account selected *right now* only."""

        ids: list[str] = []
        for record in self.account_orders():
            if str(record.get("state", "")).upper() not in MT5_FINAL_STATES:
                ids.append(str(record.get("request_id", "")))
        return sorted(item for item in ids if item)

    def unresolved_protection_modification_ids(self) -> list[str]:
        """Protection changes whose exact SL/TP pair lacks broker read-back."""

        if self._protection_journal_error:
            return [PROTECTION_JOURNAL_BLOCKER]
        current = self._current_fingerprint()
        ids: list[str] = []
        for request_id, (_identity, result) in self._protection_modification_results.items():
            state = str(result.get("state") or "").upper()
            if state in PROTECTION_FINAL_STATES:
                continue
            # A different, positively identified account does not inherit this
            # account's uncertainty.  An unattributed record does block, because
            # silently dropping it would be a fail-open restart path.
            fingerprint = str(result.get("account_fingerprint") or "")
            if current and fingerprint and fingerprint != current:
                continue
            ids.append(request_id)
        return sorted(ids)

    @_account_serialized
    def reconcile_protection_modifications(self) -> dict[str, list[str]]:
        """Resolve ambiguous SL/TP results only when the same position echoes both fields."""

        resolved: list[str] = []
        unresolved = self.unresolved_protection_modification_ids()
        if self._protection_journal_error:
            return {"resolved": resolved, "unresolved": unresolved}
        # No ambiguous mutation exists to reconcile, so do not perform an
        # unrelated account refresh before the caller's own authorization
        # checks.  That preserves the precise account-change refusal reason.
        if not unresolved:
            return {"resolved": resolved, "unresolved": unresolved}
        if not self.connected or self._status is None:
            return {"resolved": resolved, "unresolved": unresolved}
        try:
            self._ensure_account_current()
            current_fingerprint = self.account_fingerprint()
        except Exception:
            return {"resolved": resolved, "unresolved": unresolved}

        for request_id in unresolved:
            if request_id not in self._protection_modification_results:
                continue
            identity, prior = self._protection_modification_results[request_id]
            if (
                not current_fingerprint
                or current_fingerprint != str(prior.get("account_fingerprint") or "")
            ):
                continue
            symbol = str(identity.get("symbol") or "")
            try:
                position_ticket = int(identity.get("ticket") or 0)
                expected_stop = Decimal(str(identity.get("stop_price")))
                raw_target = identity.get("target_price")
                expected_target = None if raw_target is None else Decimal(str(raw_target))
                expected = identity.get("expected_position")
                if not isinstance(expected, Mapping):
                    continue
                expected_volume = Decimal(str(expected.get("lots") or expected.get("volume")))
                expected_entry = Decimal(
                    str(expected.get("entry_price") or expected.get("price_open"))
                )
                expected_side = str(expected.get("side") or "").upper()
                expected_symbol = str(expected.get("symbol") or "")
                expected_magic = int(expected.get("magic", -1))
                positions = self.positions(symbol=symbol)
                matches = [item for item in positions if item.ticket == position_ticket]
                if len(matches) != 1:
                    continue
                position = matches[0]
                symbol_info = self.terminal.symbol_info(symbol)
            except Exception:
                continue
            if (
                position.symbol != expected_symbol
                or position.side != expected_side
                or position.volume != expected_volume
                or abs(position.price_open - expected_entry) > symbol_info.point
                or position.magic != expected_magic
                or expected_magic != int(self.settings.magic)
            ):
                continue
            if not self._protection_matches(
                position,
                stop_price=expected_stop,
                target_price=expected_target,
                point=symbol_info.point,
            ):
                continue
            reconciled = {
                **dict(prior),
                "state": "CONFIRMED",
                "unknown": False,
                "verified": True,
                "reason": "broker_readback_confirmed_during_reconciliation",
                "detail": "the exact position now echoes the requested SL and TP",
                "broker_stop_loss": (
                    None if position.stop_loss is None else str(position.stop_loss)
                ),
                "broker_take_profit": (
                    None
                    if position.take_profit is None or position.take_profit <= 0
                    else str(position.take_profit)
                ),
                "permits_resend": False,
            }
            try:
                self._store_protection_modification(request_id, identity, reconciled)
            except Exception:
                # A confirmed readback is not durably recorded if the journal
                # write failed; keep the pending record blocking.
                self._protection_modification_results[request_id] = (identity, prior)
                continue
            self._audit(
                "MT5_PROTECTION_MODIFICATION_RECONCILED",
                allowed=True,
                request_id=request_id,
                position_ticket=position_ticket,
                symbol=symbol,
                verified=True,
                live=True,
            )
            resolved.append(request_id)
        remaining = self.unresolved_protection_modification_ids()
        return {"resolved": sorted(resolved), "unresolved": remaining}

    @_account_serialized
    def recover(self) -> tuple[RecoveryResult, ...]:
        """Resolve what happened to every MT5 order left in doubt."""

        results: list[RecoveryResult] = []
        records = self.account_orders()
        unknown_state = any(
            str(record.get("state", "")).upper() not in MT5_FINAL_STATES
            and str(record.get("state", "")).upper() not in MT5_BLOCKING_STATES
            for record in records
        )
        for record in records:
            state = str(record.get("state", "")).upper()
            if state not in MT5_BLOCKING_STATES:
                # Unknown states remain blocking through unresolved_request_ids;
                # they are never guessed to be final or to mean "not placed".
                continue
            try:
                result = reconcile_record(self.terminal, record, now=self.clock())
            except Exception as exc:
                try:
                    order_ticket = int(record.get("order_ticket") or 0)
                except (TypeError, ValueError, OverflowError):
                    order_ticket = 0
                result = RecoveryResult(
                    request_id=str(record.get("request_id", "")),
                    previous_state=state,
                    state="UNRESOLVED",
                    evidence="recovery_failed",
                    order_ticket=order_ticket,
                    deal_tickets=(),
                    volume_matched=Decimal(0),
                    resolved=False,
                    resend_allowed=False,
                    detail=str(getattr(exc, "reason", "") or type(exc).__name__),
                )
            self._persist_recovery(record, result)
            results.append(result)
        self._last_recovery = tuple(results)
        if unknown_state or any(item.state in {"UNRESOLVED", "ACCEPTED", "PARTIAL"} for item in results):
            # An order in doubt is a trading gate, not an account artifact: no
            # new order goes out until it is explained.  (A partial fill is
            # likewise already blocking through ``unresolved_request_ids``.)
            self.disarm(reason="unresolved_order_after_recovery")
        return tuple(results)

    def _persist_recovery(self, record: Mapping[str, Any], result: RecoveryResult) -> None:
        merged = dict(record)
        merged.update(
            {
                "state": result.state,
                "recovered_at": self.clock(),
                "recovery": result.audit_view(),
                "resend_allowed": False,
                "updated_at": self.clock(),
            }
        )
        try:
            self.repository.save_orders([merged])
        except Exception:
            pass
        self._audit(
            "MT5_ORDER_RECOVERED",
            allowed=result.resolved,
            request_id=result.request_id,
            state=result.state,
            evidence=result.evidence,
            live=True,
        )

    @_account_serialized
    def reconcile(
        self, ledger_positions: Sequence[Mapping[str, Any]] = ()
    ) -> PositionReconciliation:
        """Compare this account's broker positions with this account's ledger.

        Ledger rows carrying a different ``account_id`` are excluded: the
        broker knows nothing about them, and treating them as missing positions
        would let one account's book masquerade as another's.
        """

        broker = self.positions()
        mapping = {
            symbol: str(getattr(spec, "instrument_key", "") or spec.pair)
            for symbol, spec in self._symbol_cache.values()
        }
        current = self._current_fingerprint()
        scoped = [
            row
            for row in ledger_positions
            if not row.get("account_id") or str(row.get("account_id")) == current
        ]
        return reconcile_positions(
            broker,
            scoped,
            pair_for_symbol=mapping,
            magic=int(self.settings.magic),
        )

    def history(
        self, *, start: datetime, end: datetime
    ) -> dict[str, Any]:
        from .reconcile import history_deals, history_orders

        return {
            "deals": [item.audit_view() for item in history_deals(self.terminal, start=start, end=end)],
            "orders": [item.audit_view() for item in history_orders(self.terminal, start=start, end=end)],
        }

    # -- broker-side protection management -----------------------------

    @staticmethod
    def _protection_value(value: Any, *, name: str, optional: bool = False) -> Decimal | None:
        if value is None or (optional and str(value).strip() == ""):
            return None
        try:
            parsed = Decimal(str(value))
        except Exception as exc:
            raise MT5SubmitRefused(f"mt5_{name}_invalid") from exc
        if not parsed.is_finite():
            raise MT5SubmitRefused(f"mt5_{name}_invalid")
        if optional and parsed == 0:
            return None
        if parsed <= 0:
            raise MT5SubmitRefused(f"mt5_{name}_invalid")
        return parsed

    @staticmethod
    def _protection_matches(
        position: MT5Position,
        *,
        stop_price: Decimal,
        target_price: Decimal | None,
        point: Decimal,
    ) -> bool:
        observed_stop = position.stop_loss
        if (
            observed_stop is None
            or not observed_stop.is_finite()
            or observed_stop <= 0
            or abs(observed_stop - stop_price) > point
        ):
            return False
        if position.side == "BUY" and observed_stop < stop_price:
            return False
        if position.side == "SELL" and observed_stop > stop_price:
            return False
        observed_target = position.take_profit
        if observed_target is not None and observed_target <= 0:
            observed_target = None
        if target_price is None:
            return observed_target is None
        return (
            observed_target is not None
            and observed_target.is_finite()
            and abs(observed_target - target_price) <= point
        )

    @_account_serialized
    def modify_position_protection(
        self,
        *,
        request_id: str,
        route: object | None = None,
        ticket: int,
        symbol: str,
        spec: CurrencyPairSpec,
        strategy_id: str,
        stop_price: Decimal,
        target_price: Decimal | None,
        expected_position: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Modify one owned position's SL/TP under the existing live adapter.

        This action intentionally does not use ``send_order``: an SLTP request
        has no fill volume.  It still uses the same terminal, account refresh,
        trading-enabled setting, account-bound arming, strategy lifecycle,
        symbol checks, and single ``order_send`` boundary as market orders.
        Success is not reported until the exact position echoes both requested
        protection fields back from ``positions_get``.
        """

        # A protection amendment is still an MT5 ``order_send`` mutation. It
        # shares the same explicit Start gate as a new entry or close.
        if not self.execution_active:
            return self._protection_refusal(
                request_id=str(request_id or "").strip(),
                ticket=0,
                symbol=str(symbol or ""),
                reason="mt5_execution_not_started",
            )
        if route is not self._execution_router:
            return self._protection_refusal(
                request_id=str(request_id or "").strip(),
                ticket=0,
                symbol=str(symbol or ""),
                reason="mt5_execution_route_required",
            )
        if not self.account_is_demo or not self.account_mode_confirmed:
            return self._protection_refusal(
                request_id=str(request_id or "").strip(),
                ticket=0,
                symbol=str(symbol or ""),
                reason="mt5_demo_account_required",
            )
        request_id = request_id if isinstance(request_id, str) else ""
        try:
            position_ticket = int(ticket)
        except (TypeError, ValueError, OverflowError):
            position_ticket = 0
        requested_stop = None
        requested_target = None
        try:
            requested_stop = self._protection_value(
                stop_price, name="protection_stop"
            )
            if requested_stop is None:
                raise MT5SubmitRefused("mt5_protection_stop_required")
            requested_target = self._protection_value(
                target_price, name="protection_target", optional=True
            )
        except MT5SubmitRefused as exc:
            reason = exc.reason
            detail = exc.detail
            return self._protection_refusal(
                request_id=request_id,
                ticket=position_ticket,
                symbol=str(symbol or ""),
                reason=reason,
                detail=detail,
            )

        if not is_safe_request_id(request_id) or position_ticket <= 0:
            return self._protection_refusal(
                request_id=request_id,
                ticket=position_ticket,
                symbol=str(symbol or ""),
                reason="mt5_protection_identity_invalid",
            )
        symbol = str(symbol or "").strip()
        strategy_id = str(strategy_id or "").strip()
        expected = expected_position if isinstance(expected_position, Mapping) else {}
        request_identity = {
            "request_id": request_id,
            "ticket": position_ticket,
            "symbol": symbol,
            "strategy_id": strategy_id,
            "stop_price": str(requested_stop),
            "target_price": None if requested_target is None else str(requested_target),
            "expected_position": {
                key: (
                    int(expected.get(key, -1))
                    if key == "magic" and str(expected.get(key, "")).strip().lstrip("-").isdigit()
                    else str(expected.get(key, ""))
                )
                for key in (
                    "ticket", "symbol", "side", "lots", "volume", "entry_price",
                    "price_open", "stop_price", "stop_loss", "target_price",
                    "take_profit", "magic",
                )
            },
        }
        self.reconcile_protection_modifications()
        if self._protection_journal_error:
            return self._protection_refusal(
                request_id=request_id,
                ticket=position_ticket,
                symbol=symbol,
                reason="mt5_protection_journal_unavailable",
            )
        previous = self._protection_modification_results.get(request_id)
        if previous is not None:
            previous_identity, previous_result = previous
            if previous_identity != request_identity:
                return self._protection_refusal(
                    request_id=request_id,
                    ticket=position_ticket,
                    symbol=symbol,
                    reason="mt5_protection_request_id_reused",
                )
            return {**dict(previous_result), "duplicate": True, "sent": False}
        unresolved_protection = self.unresolved_protection_modification_ids()
        if unresolved_protection:
            return self._protection_refusal(
                request_id=request_id,
                ticket=position_ticket,
                symbol=symbol,
                reason="mt5_unresolved_protection_modification_present",
                detail=",".join(unresolved_protection),
            )

        fingerprint = ""
        order_send_attempted = False
        try:
            validation = self.settings.validate()
            if not validation.valid:
                raise MT5SubmitRefused("mt5_settings_invalid", validation.reason)
            self.settings.assert_trading_allowed()
            policy = self._exit_policy(strategy_id)
            if policy == "MANUAL_CLOSE" and requested_target is not None:
                raise MT5SubmitRefused("mt5_exit_policy_conflict")
            if policy == "TAKE_PROFIT" and requested_target is None:
                raise MT5SubmitRefused("mt5_exit_policy_target_required")
            if not self.connected or self._status is None:
                raise MT5SubmitRefused("mt5_not_connected")
            # The order route is the shared session, and that session must still
            # be the selected terminal.  Checked on every submission, so no
            # component can trade through a process another one did not read.
            selection_problem = self._selection_problem(self._terminal)
            if selection_problem is not None:
                raise MT5SubmitRefused(*selection_problem)
            if not self._armed:
                raise MT5SubmitRefused("mt5_trading_not_armed")

            account_validation = self._ensure_account_current()
            fingerprint = self.account_fingerprint()
            if (
                not self._identity_verified
                or not self._armed
                or self._armed_identity != self._account_identity
                or (
                    self._armed_fingerprint
                    and fingerprint != self._armed_fingerprint
                )
            ):
                raise MT5SubmitRefused(
                    "mt5_account_changed_since_confirmation", fingerprint or "unknown"
                )
            if not account_validation.get("valid"):
                raise MT5SubmitRefused(
                    "mt5_account_profile_invalid",
                    ",".join(account_validation.get("problems", ())),
                )
            if self._terms is None:
                raise MT5SubmitRefused("mt5_account_terms_refused")
            if not self._status.trade_allowed:
                raise MT5SubmitRefused("mt5_terminal_trading_not_allowed")
            unresolved = self.unresolved_request_ids()
            if unresolved:
                self.disarm(reason="unresolved_order_present")
                raise MT5SubmitRefused(
                    "mt5_unresolved_order_present", ",".join(unresolved)
                )
            if not strategy_id:
                raise MT5SubmitRefused("mt5_strategy_identity_missing")
            if self.lifecycle_lookup is None:
                raise MT5SubmitRefused("mt5_strategy_lifecycle_not_supplied")
            lifecycle = self.lifecycle_lookup(strategy_id)
            approve = getattr(lifecycle, "approve_active", None)
            if lifecycle is None or not callable(approve) or not approve():
                raise MT5SubmitRefused("mt5_strategy_not_approved_active", strategy_id)
            if str(getattr(spec, "spec_version", "")) == "":
                raise MT5SubmitRefused("mt5_spec_version_missing")

            provider_symbol, info = self.symbol_info(spec)
            if provider_symbol != symbol:
                raise MT5SubmitRefused("mt5_protection_symbol_mismatch")
            _, symbol_check = self.cross_check(spec)
            if not symbol_check.ok:
                raise MT5SubmitRefused(
                    "mt5_symbol_terms_mismatch", ",".join(symbol_check.errors)
                )
            try:
                require_trading(spec, info)
            except MT5DataRefused as exc:
                raise MT5SubmitRefused(exc.reason, exc.detail) from exc

            if not isinstance(expected_position, Mapping):
                raise MT5SubmitRefused("mt5_protection_position_identity_missing")
            positions = self.positions(symbol=symbol)
            candidates = [item for item in positions if item.ticket == position_ticket]
            if len(candidates) != 1:
                raise MT5SubmitRefused("mt5_protection_position_not_unique")
            position = candidates[0]
            expected_ticket = str(expected.get("ticket") or expected.get("position_id") or "")
            expected_symbol = str(expected.get("symbol") or "")
            expected_side = str(expected.get("side") or "").upper()
            expected_volume = self._protection_value(
                expected.get("lots", expected.get("volume")),
                name="protection_position_volume",
            )
            expected_entry = self._protection_value(
                expected.get("entry_price", expected.get("price_open")),
                name="protection_position_entry",
            )
            expected_stop = self._protection_value(
                expected.get("stop_price", expected.get("stop_loss")),
                name="protection_position_stop",
                optional=True,
            )
            expected_target = self._protection_value(
                expected.get("target_price", expected.get("take_profit")),
                name="protection_position_target",
                optional=True,
            )
            if (
                expected_ticket != str(position_ticket)
                or expected_symbol != symbol
                or expected_side != position.side
                or expected_volume != position.volume
                or expected_entry is None
                or abs(expected_entry - position.price_open) > info.point
                or int(expected.get("magic", -1)) != int(self.settings.magic)
                or int(position.magic) != int(self.settings.magic)
            ):
                raise MT5SubmitRefused("mt5_protection_position_identity_changed")
            current_stop = position.stop_loss
            if current_stop is not None and current_stop <= 0:
                current_stop = None
            current_target = position.take_profit
            if current_target is not None and current_target <= 0:
                current_target = None
            if current_stop != expected_stop or current_target != expected_target:
                raise MT5SubmitRefused("mt5_protection_position_changed")
            if current_stop is not None and (
                (position.side == "BUY" and requested_stop < current_stop)
                or (position.side == "SELL" and requested_stop > current_stop)
            ):
                raise MT5SubmitRefused("mt5_protection_stop_widening_refused")
            if requested_target is not None and (
                (position.side == "BUY" and requested_target <= position.price_open)
                or (position.side == "SELL" and requested_target >= position.price_open)
            ):
                raise MT5SubmitRefused("mt5_protection_target_side_invalid")

            # Only the exact target may currently be unprotected; this route is
            # for repairing or tightening that position, never for bypassing a
            # different open exposure's protection blocker.
            other_unprotected = [
                item for item in self.unprotected_positions()
                if int(item.get("ticket", 0) or 0) != position_ticket
            ]
            if other_unprotected:
                raise MT5SubmitRefused(
                    "mt5_other_unprotected_position_present",
                    ",".join(str(item.get("ticket", 0)) for item in other_unprotected),
                )

            if self._protection_matches(
                position,
                stop_price=requested_stop,
                target_price=requested_target,
                point=info.point,
            ):
                already = {
                    "request_id": request_id,
                    "ticket": str(position_ticket),
                    "symbol": symbol,
                    "state": "CONFIRMED",
                    "sent": False,
                    "unknown": False,
                    "verified": True,
                    "retcode": 10025,
                    "retcode_name": "NO_CHANGES",
                    "classification": "NO_CHANGES",
                    "reason": "broker_readback_already_matches",
                    "detail": "",
                    "requested_stop_loss": str(requested_stop),
                    "requested_take_profit": (
                        None if requested_target is None else str(requested_target)
                    ),
                    "broker_stop_loss": str(position.stop_loss),
                    "broker_take_profit": (
                        None if current_target is None else str(current_target)
                    ),
                    "account_fingerprint": fingerprint,
                }
                self._audit(
                    "MT5_PROTECTION_MODIFICATION_CONFIRMED",
                    allowed=True,
                    request_id=request_id,
                    position_ticket=position_ticket,
                    symbol=symbol,
                    protective_stop=str(requested_stop),
                    target_price=requested_target,
                    broker_stop_loss=position.stop_loss,
                    broker_take_profit=current_target,
                    verified=True,
                    classification="NO_CHANGES",
                    live=True,
                )
                self._store_protection_modification(request_id, request_identity, already)
                return already

            if requested_stop.as_tuple().exponent < -int(info.digits):
                raise MT5SubmitRefused("mt5_protection_stop_precision_invalid")
            if requested_target is not None and requested_target.as_tuple().exponent < -int(info.digits):
                raise MT5SubmitRefused("mt5_protection_target_precision_invalid")
            tick = self.terminal.tick(symbol)
            self._require_fresh_quote(tick, None)
            minimum_points = max(int(info.stops_level or 0), int(info.freeze_level or 0))
            minimum_distance = info.point * minimum_points
            if position.side == "BUY":
                valid_stop = requested_stop < tick.bid and tick.bid - requested_stop >= minimum_distance
                valid_target = requested_target is None or (
                    requested_target > tick.bid
                    and requested_target - tick.bid >= minimum_distance
                )
            else:
                valid_stop = requested_stop > tick.ask and requested_stop - tick.ask >= minimum_distance
                valid_target = requested_target is None or (
                    requested_target < tick.ask
                    and tick.ask - requested_target >= minimum_distance
                )
            if not valid_stop or not valid_target:
                raise MT5SubmitRefused(
                    "mt5_protection_price_outside_broker_distance",
                    f"stops={info.stops_level};freeze={info.freeze_level}",
                )

            request = {
                "action": TRADE_ACTION_SLTP,
                "position": position_ticket,
                "symbol": symbol,
                "sl": float(requested_stop),
                "tp": 0.0 if requested_target is None else float(requested_target),
            }
            check: MT5OrderCheck = check_order(self.terminal, request)
            if not check.allowed:
                refused = {
                    "request_id": request_id,
                    "ticket": str(position_ticket),
                    "symbol": symbol,
                    "state": "REFUSED",
                    "sent": False,
                    "unknown": False,
                    "verified": False,
                    "retcode": check.retcode,
                    "retcode_name": check.retcode_name,
                    "classification": "REJECTED",
                    "reason": "mt5_protection_order_check_refused",
                    "detail": check.comment,
                    "requested_stop_loss": str(requested_stop),
                    "requested_take_profit": (
                        None if requested_target is None else str(requested_target)
                    ),
                    "broker_stop_loss": None if current_stop is None else str(current_stop),
                    "broker_take_profit": None if current_target is None else str(current_target),
                    "account_fingerprint": fingerprint,
                }
                self._audit(
                    "MT5_PROTECTION_MODIFICATION_REFUSED",
                    allowed=False,
                    request_id=request_id,
                    position_ticket=position_ticket,
                    symbol=symbol,
                    reason=refused["reason"],
                    retcode=check.retcode,
                    retcode_name=check.retcode_name,
                    verified=False,
                    live=True,
                )
                self._store_protection_modification(request_id, request_identity, refused)
                return refused

            pending = {
                "request_id": request_id,
                "ticket": str(position_ticket),
                "symbol": symbol,
                "state": "SUBMITTING",
                "sent": False,
                "unknown": True,
                "verified": False,
                "reason": "mt5_protection_write_ahead",
                "detail": "durable record written before order_send",
                "requested_stop_loss": str(requested_stop),
                "requested_take_profit": (
                    None if requested_target is None else str(requested_target)
                ),
                "account_fingerprint": fingerprint,
                "permits_resend": False,
            }
            # This write-ahead record is mandatory.  If it cannot be persisted,
            # the outer refusal path returns before order_send is entered.
            self._store_protection_modification(request_id, request_identity, pending)
            self._audit(
                "MT5_PROTECTION_MODIFICATION_SUBMITTING",
                allowed=True,
                request_id=request_id,
                position_ticket=position_ticket,
                symbol=symbol,
                protective_stop=str(requested_stop),
                target_price=requested_target,
                action="TRADE_ACTION_SLTP",
                live=True,
            )
            if not self.terminal.connected:
                raise MT5SubmitRefused("mt5_not_connected")
            order_send_attempted = True
            transport: MT5ProtectionOutcome = send_protection_modification(
                self.terminal,
                request,
                request_id=request_id,
                ticket=position_ticket,
            )
            readback_detail = ""
            observed: MT5Position | None = None
            try:
                after = self.positions(symbol=symbol)
                matches = [item for item in after if item.ticket == position_ticket]
                observed = matches[0] if len(matches) == 1 else None
                if observed is None:
                    readback_detail = "position_not_found_or_duplicated_after_modification"
            except Exception as exc:
                readback_detail = f"positions_unavailable:{type(exc).__name__}"
            verified = bool(
                observed is not None
                and self._protection_matches(
                    observed,
                    stop_price=requested_stop,
                    target_price=requested_target,
                    point=info.point,
                )
            )
            if verified:
                state = "CONFIRMED"
                reason = "broker_readback_confirmed"
                unknown = False
            elif transport.unknown or transport.accepted:
                state = "UNRESOLVED"
                reason = "mt5_protection_outcome_unconfirmed"
                unknown = True
                self.disarm(reason="protection_modification_unconfirmed")
            else:
                state = "REJECTED"
                reason = transport.retcode_name.lower() or "mt5_protection_rejected"
                unknown = False
            result = {
                "request_id": request_id,
                "ticket": str(position_ticket),
                "symbol": symbol,
                "state": state,
                "sent": True,
                "unknown": unknown,
                "verified": verified,
                "retcode": transport.retcode,
                "retcode_name": transport.retcode_name,
                "classification": transport.classification,
                "reason": reason,
                "detail": readback_detail or transport.comment,
                "requested_stop_loss": str(requested_stop),
                "requested_take_profit": (
                    None if requested_target is None else str(requested_target)
                ),
                "broker_stop_loss": (
                    None if observed is None or observed.stop_loss is None
                    else str(observed.stop_loss)
                ),
                "broker_take_profit": (
                    None if observed is None or observed.take_profit is None
                    or observed.take_profit <= 0
                    else str(observed.take_profit)
                ),
                "account_fingerprint": fingerprint,
                "permits_resend": False,
            }
            self._audit(
                "MT5_PROTECTION_MODIFICATION_RESULT",
                allowed=verified,
                request_id=request_id,
                state=state,
                position_ticket=position_ticket,
                symbol=symbol,
                retcode=transport.retcode,
                retcode_name=transport.retcode_name,
                classification=transport.classification,
                unknown=unknown,
                permits_resend=False,
                protective_stop=str(requested_stop),
                target_price=requested_target,
                broker_stop_loss=result["broker_stop_loss"],
                broker_take_profit=result["broker_take_profit"],
                verified=verified,
                reason=reason,
                live=True,
            )
            self._store_protection_modification(request_id, request_identity, result)
            return result
        except Exception as exc:
            reason = str(getattr(exc, "reason", "") or "mt5_protection_modification_refused")
            detail = str(getattr(exc, "detail", "") or type(exc).__name__)
            if order_send_attempted:
                # Once order_send has been entered, later logging/parsing errors
                # cannot turn the action into a clean refusal. Preserve the
                # pending request in the PositionBook and require read-back.
                self.disarm(reason="protection_modification_result_unreadable")
                unresolved = {
                    "request_id": request_id,
                    "ticket": str(position_ticket),
                    "symbol": symbol,
                    "state": "UNRESOLVED",
                    "sent": True,
                    "unknown": True,
                    "verified": False,
                    "reason": "mt5_protection_result_unreadable",
                    "detail": detail,
                    "permits_resend": False,
                    "requested_stop_loss": str(requested_stop),
                    "requested_take_profit": (
                        None if requested_target is None else str(requested_target)
                    ),
                    "account_fingerprint": fingerprint,
                }
                try:
                    self._store_protection_modification(
                        request_id, request_identity, unresolved
                    )
                except Exception:
                    # The in-memory unresolved entry remains a local blocker;
                    # the journal error also prevents a clean restart bypass.
                    pass
                try:
                    self._audit(
                        "MT5_PROTECTION_MODIFICATION_RESULT",
                        allowed=False,
                        request_id=request_id,
                        state="UNRESOLVED",
                        position_ticket=position_ticket,
                        symbol=symbol,
                        reason=unresolved["reason"],
                        unknown=True,
                        permits_resend=False,
                        verified=False,
                        live=True,
                    )
                except Exception:
                    pass
                return unresolved
            return self._protection_refusal(
                request_id=request_id,
                ticket=position_ticket,
                symbol=symbol,
                reason=reason,
                detail=detail,
            )

    def _protection_refusal(
        self,
        *,
        request_id: str,
        ticket: int,
        symbol: str,
        reason: str,
        detail: str = "",
    ) -> dict[str, Any]:
        result = {
            "request_id": request_id,
            "ticket": str(ticket) if ticket > 0 else "",
            "symbol": symbol,
            "state": "REFUSED",
            "sent": False,
            "unknown": False,
            "verified": False,
            "reason": str(reason),
            "detail": str(detail),
            "permits_resend": False,
        }
        self._audit(
            "MT5_PROTECTION_MODIFICATION_REFUSED",
            allowed=False,
            request_id=request_id,
            state="REFUSED",
            position_ticket=ticket if ticket > 0 else 0,
            symbol=symbol,
            reason=reason,
            verified=False,
            live=False,
        )
        return result

    # -- submission -----------------------------------------------------

    @_account_serialized
    def submit(
        self,
        decision: LiveApprovalDecision,
        intent: LiveOrderIntent,
        *,
        spec: CurrencyPairSpec,
        route: object | None = None,
        max_quote_age_seconds: Decimal | None = None,
    ) -> MT5OrderReceipt:
        """Submit exactly one live order for a gate-approved intent.

        The execution-session gate is checked before the decision is inspected,
        before an MT5 data read, and before any broker request can be built.
        """

        if not self.execution_active:
            raise MT5SubmitRefused("mt5_execution_not_started")
        if route is not self._execution_router:
            raise MT5SubmitRefused("mt5_execution_route_required")
        try:
            request_comment = broker_comment(intent.request_id)
        except (TypeError, ValueError) as exc:
            raise MT5SubmitRefused("mt5_request_id_invalid") from exc
        preflight = self._preflight(decision, intent, spec, max_quote_age_seconds)
        exit_policy = self._exit_policy(intent)
        symbol, info = self.symbol_info(spec)
        lots, volume_result = to_broker_volume(spec, Decimal(str(intent.quantity)), info)
        if lots is None:
            raise MT5SubmitRefused("mt5_volume_invalid", volume_result.reason)
        filling, filling_name = filling_for(info)

        close_ticket = None
        if intent.close_position_id:
            close_ticket = int(preflight["close_position_ticket"])

        side = intent.side.value if hasattr(intent.side, "value") else str(intent.side).upper()
        tick = self.terminal.tick(symbol)
        self._require_fresh_quote(tick, max_quote_age_seconds)
        price = tick.ask if side == "BUY" else tick.bid
        # The second market-data read is also a mutation boundary: re-check
        # price drift instead of letting preflight approve one price and send
        # another without comparison.
        send_drift = abs(price - Decimal(str(intent.executable_price)))
        send_point = spec.price_tick_size_decimal()
        send_drift_points = send_drift / send_point if send_point > 0 else Decimal("Infinity")
        if send_drift_points > Decimal(self.settings.max_price_drift_points):
            raise MT5SubmitRefused("mt5_price_drift_exceeded", f"drift_points={send_drift_points.normalize()}")
        # A close never carries a new stop: it removes the exposure the stop was
        # protecting.  An entry must carry one, sized from the declared settings.
        entry = intent.close_position_id is None
        stop_price: Decimal | None = None
        stop_points = 0
        stop_declared = ""
        take_profit: Decimal | None = None
        take_profit_points = 0
        if entry:
            requirement = self.stop_requirement(spec, symbol=symbol, info=info)
            stop_declared = str(requirement.get("declared", ""))
            if not requirement.get("valid"):
                stop_problem = requirement.get("reason") or "mt5_protective_stop_unavailable"
                self._audit(
                    "MT5_ORDER_STOP_REFUSED",
                    allowed=False,
                    request_id=intent.request_id,
                    reason=stop_problem,
                    protective_stop=stop_declared,
                    live=False,
                )
                raise MT5SubmitRefused(stop_problem, requirement.get("detail", ""))
            stop_points = int(requirement["distance_points"])
            stop_price, stop_problem = protective_stop_price(
                side=side,
                reference=price,
                point=info.point,
                digits=info.digits,
                points=stop_points,
                stops_level=int(info.stops_level or 0),
            )
            if stop_price is None:
                self._audit(
                    "MT5_ORDER_STOP_REFUSED",
                    allowed=False,
                    request_id=intent.request_id,
                    reason=stop_problem,
                    protective_stop=stop_declared,
                    protective_stop_points=stop_points,
                    live=False,
                )
                raise MT5SubmitRefused(stop_problem or "mt5_protective_stop_unavailable")
            exit_policy, take_profit, take_profit_points = self._entry_exit(
                intent, side=side, reference=price, info=info
            )
        request = build_market_request(
            symbol=symbol,
            side=side,
            volume=lots,
            price=price,
            deviation=self.settings.deviation_points,
            magic=self.settings.magic,
            comment=request_comment,
            filling=filling,
            position_ticket=close_ticket,
            stop_loss=stop_price,
            take_profit=take_profit,
        )
        check: MT5OrderCheck = check_order(self.terminal, request)
        if not check.allowed:
            self._audit(
                "MT5_ORDER_CHECK_REFUSED",
                allowed=False,
                request_id=intent.request_id,
                retcode=check.retcode,
                retcode_name=check.retcode_name,
                live=True,
            )
            raise MT5SubmitRefused("mt5_order_check_refused", check.retcode_name)

        # Write-ahead: the record exists before the order can exist.  If this
        # write fails, nothing is sent.
        record = {
            "broker_id": BROKER_ID,
            "request_id": intent.request_id,
            "state": "SUBMITTING",
            "side": side,
            "pair": str(getattr(intent, "instrument_key", "") or intent.pair),
            "provider_symbol": symbol,
            "quantity": str(intent.quantity),
            "volume": str(lots),
            "price_gated": str(intent.executable_price),
            "price_sent": str(price),
            "magic": self.settings.magic,
            "comment": request_comment,
            "broker_comment": request_comment,
            "account_fingerprint": self.account_fingerprint()
            if self._status is not None
            else "",
            "account_mode": self.account_mode,
            "close_position_id": intent.close_position_id,
            "spec_version": intent.spec_version,
            "sent_at": self.clock(),
            "updated_at": self.clock(),
            "live": True,
            "mode": "LIVE",
            "filling": filling_name,
            "order_ticket": 0,
            "decision_id": str(preflight.get("decision_id", "")),
            "exit_policy": exit_policy,
            "take_profit": "" if take_profit is None else str(take_profit),
            "take_profit_points": take_profit_points,
            "protective_stop": {
                "declared": stop_declared,
                "requested": "" if stop_price is None else str(stop_price),
                "points": stop_points if entry else 0,
                "verified": None,
                "broker_stop_loss": "",
                "detail": "" if entry else "not_an_entry",
                "ticket": 0,
                "exit_policy": exit_policy,
                "take_profit_requested": "" if take_profit is None else str(take_profit),
                "take_profit_points": take_profit_points,
                "take_profit_verified": None if entry else False,
            },
        }
        try:
            self.repository.save_orders([record])
        except Exception as exc:
            raise MT5SubmitRefused("mt5_write_ahead_failed", type(exc).__name__) from exc

        self._audit(
            "MT5_ORDER_SUBMITTING",
            allowed=True,
            request_id=intent.request_id,
            symbol=symbol,
            side=side,
            volume=lots,
            price=price,
            live=True,
        )
        outcome = send_order(
            self.terminal, request, request_id=intent.request_id, sent_at=record["sent_at"]
        )

        state = outcome.state
        record.update(
            {
                "state": state,
                "order_ticket": outcome.order_ticket,
                "deal_ticket": outcome.deal_ticket,
                "retcode": outcome.retcode,
                "retcode_name": outcome.retcode_name,
                "classification": outcome.classification,
                "volume_filled": str(outcome.volume_filled),
                "unknown": outcome.unknown,
                "permits_resend": outcome.permits_resend,
                "comment": request_comment,
                "broker_comment": request_comment,
                "broker_response_comment": outcome.comment,
                "updated_at": self.clock(),
                "outcome": outcome.audit_view(),
            }
        )
        try:
            self.repository.save_orders([record])
        except Exception:
            # The write-ahead record is still SUBMITTING, which blocks further
            # orders; recovery will re-read broker history against it.
            pass
        self._audit(
            "MT5_ORDER_RESULT",
            allowed=outcome.accepted,
            request_id=intent.request_id,
            state=state,
            retcode=outcome.retcode,
            retcode_name=outcome.retcode_name,
            classification=outcome.classification,
            unknown=outcome.unknown,
            permits_resend=outcome.permits_resend,
            volume_filled=outcome.volume_filled,
            live=True,
        )
        if entry:
            record["protective_stop"] = self._verify_stop(
                symbol=symbol,
                side=side,
                expected=stop_price,
                points=stop_points,
                declared=stop_declared,
                point=info.point,
                expected_target=take_profit,
                exit_policy=exit_policy,
                request_comment=request_comment,
                outcome=outcome,
            )
            try:
                self.repository.save_orders([record])
            except Exception:
                # The unverified record is already visible through the audit
                # event below; the SUBMITTING/FILLED row still holds the stop
                # request, so recovery can compare it with the broker.
                pass
            if outcome.accepted:
                if record["protective_stop"].get("verified") is not True:
                    self._audit(
                        "MT5_ORDER_STOP_UNCONFIRMED",
                        allowed=False,
                        request_id=intent.request_id,
                        state=state,
                        reason=record["protective_stop"].get("detail", ""),
                        protective_stop_points=stop_points,
                        protective_stop=str(record["protective_stop"].get("requested", "")),
                        live=True,
                    )
                    # A position this build cannot prove is protected must not
                    # be joined by another: disarm and reconcile first.
                    self.disarm(reason="protective_stop_unconfirmed")
                else:
                    self._audit(
                        "MT5_ORDER_STOP_VERIFIED",
                        allowed=True,
                        request_id=intent.request_id,
                        state=state,
                        protective_stop_points=stop_points,
                        protective_stop=str(record["protective_stop"].get("requested", "")),
                        live=True,
                    )
        if outcome.unknown or state in {"UNRESOLVED"}:
            # Fail closed: no further live order until reconciled.
            self.disarm(reason="unknown_order_outcome")
        receipt = MT5OrderReceipt(
            submission_id=intent.request_id,
            request_id=intent.request_id,
            state=state,
            live=True,
            mode="LIVE",
            account_fingerprint=self.account_fingerprint() if self._status is not None else "",
            account_server=self._status.account_server if self._status else "",
            created_at=self.clock(),
            decision_id=str(preflight.get("decision_id", "")),
            outcome=outcome,
            capabilities=self.capabilities,
            preflight=preflight,
        )
        return receipt

    # -- preflight ------------------------------------------------------

    def _starter_risk_fields_present(self) -> bool:
        return any(
            str(getattr(self.settings, name, "") or "").strip()
            for name in (
                "order_volume", "max_loss_per_trade", "max_daily_loss",
                "max_symbol_volume", "max_open_positions",
            )
        )

    def _exit_policy(self, intent: LiveOrderIntent | str) -> str:
        """Return and validate the required starter policy.

        A string strategy id is accepted for protection-mutation routes, which
        do not carry a complete order intent.  Generic profiles with no starter
        risk fields remain unaffected by exit-policy settings.
        """

        strategy_id = (
            intent
            if isinstance(intent, str)
            else str(getattr(intent, "strategy_id", "") or "")
        )
        starter = strategy_id == "axiom_m1_trend_starter_v1" or self._starter_risk_fields_present()
        if not starter:
            return ""
        policy = str(getattr(self.settings, "exit_policy", "") or "").strip().upper()
        if policy not in {"TAKE_PROFIT", "MANUAL_CLOSE"}:
            raise MT5SubmitRefused("mt5_exit_policy_required")
        if getattr(self.settings, "exit_policy_reviewed", False) is not True:
            raise MT5SubmitRefused("mt5_exit_policy_review_required")
        raw_target = str(getattr(self.settings, "take_profit_points", "") or "").strip()
        if policy == "MANUAL_CLOSE":
            if raw_target:
                raise MT5SubmitRefused("mt5_exit_policy_conflict")
            return policy
        try:
            target_points = Decimal(raw_target)
        except Exception as exc:
            raise MT5SubmitRefused("mt5_take_profit_invalid") from exc
        if (
            not target_points.is_finite()
            or target_points <= 0
            or target_points != target_points.to_integral_value()
        ):
            raise MT5SubmitRefused("mt5_take_profit_invalid")
        return policy

    def _take_profit_points(self, info: Any) -> int:
        raw = str(getattr(self.settings, "take_profit_points", "") or "").strip()
        try:
            value = Decimal(raw)
        except Exception as exc:
            raise MT5SubmitRefused("mt5_take_profit_invalid") from exc
        if not value.is_finite() or value <= 0 or value != value.to_integral_value():
            raise MT5SubmitRefused("mt5_take_profit_invalid")
        points = int(value)
        if int(getattr(info, "stops_level", 0) or 0) and points < int(info.stops_level):
            raise MT5SubmitRefused("mt5_take_profit_too_close")
        return points

    def _entry_exit(
        self, intent: LiveOrderIntent, *, side: str, reference: Decimal, info: Any
    ) -> tuple[str, Decimal | None, int]:
        policy = self._exit_policy(intent)
        if policy != "TAKE_PROFIT":
            return policy, None, 0
        points = self._take_profit_points(info)
        target, problem = take_profit_price(
            side=side,
            reference=reference,
            point=getattr(info, "point", None),
            digits=int(getattr(info, "digits", 0) or 0),
            points=points,
            stops_level=int(getattr(info, "stops_level", 0) or 0),
        )
        if target is None:
            raise MT5SubmitRefused(problem or "mt5_take_profit_unavailable")
        return policy, target, points

    def _quote_age_limit(self, supplied: Decimal | None) -> Decimal | None:
        if supplied is not None:
            try:
                value = Decimal(str(supplied))
            except Exception as exc:
                raise MT5SubmitRefused("mt5_quote_age_invalid") from exc
            if not value.is_finite() or value < 0:
                raise MT5SubmitRefused("mt5_quote_age_invalid")
            return value
        raw = str(getattr(self.settings, "max_quote_age_seconds", "") or "").strip()
        if not raw:
            raise MT5SubmitRefused("mt5_quote_age_required")
        try:
            value = Decimal(raw)
        except Exception as exc:
            raise MT5SubmitRefused("mt5_quote_age_invalid") from exc
        if not value.is_finite() or value < 0:
            raise MT5SubmitRefused("mt5_quote_age_invalid")
        return value

    def _require_fresh_quote(self, tick: Any, supplied: Decimal | None) -> None:
        # A numeric epoch is not enough evidence: symbol_info_tick does not
        # carry the copy_ticks_range UTC guarantee.  Refuse before calculating
        # age or considering a future/stale classification.
        if getattr(tick, "time_basis", TIME_BASIS_UNCONFIRMED) != TIME_BASIS_UTC:
            raise MT5SubmitRefused("mt5_quote_time_basis_unconfirmed")
        maximum = self._quote_age_limit(supplied)
        if maximum is None:
            raise MT5SubmitRefused("mt5_quote_age_required")
        try:
            age = quote_age_seconds(self.clock(), tick.time)
        except (TypeError, ValueError) as exc:
            raise MT5SubmitRefused("mt5_quote_time_invalid") from exc
        # No broker offset is inferred.  A future tick is not accepted as a
        # fresh quote merely because it is close to the local clock.
        if age < 0 or Decimal(str(age)) > maximum:
            raise MT5SubmitRefused("mt5_quote_stale", f"age={age:.3f}s")

    def _preflight(
        self,
        decision: LiveApprovalDecision,
        intent: LiveOrderIntent,
        spec: CurrencyPairSpec,
        max_quote_age_seconds: Decimal | None,
    ) -> dict[str, Any]:
        if not isinstance(decision, LiveApprovalDecision) or not decision.allowed:
            raise MT5SubmitRefused("mt5_gate_decision_not_allowed")
        approved = decision.order_intent
        if approved is None:
            raise MT5SubmitRefused("mt5_gate_decision_missing_intent")
        if approved.request_id != intent.request_id:
            raise MT5SubmitRefused("mt5_intent_request_mismatch")
        if approved.audit_view() != intent.audit_view():
            # A caller must not be able to substitute a different order after
            # the gate approved one.
            raise MT5SubmitRefused("mt5_intent_differs_from_approved_intent")
        if not str(decision.authority_fingerprint or "").strip():
            raise MT5SubmitRefused("mt5_live_approval_authority_missing")
        # Validate the starter policy for closes as well as entries.  A close
        # must not become a way around an incomplete starter configuration.
        exit_policy = self._exit_policy(intent)

        validation = self.settings.validate()
        if not validation.valid:
            raise MT5SubmitRefused("mt5_settings_invalid", validation.reason)
        self.settings.assert_trading_allowed()
        if not self.connected or self._status is None:
            raise MT5SubmitRefused("mt5_not_connected")
        # This is deliberately before arming, account, strategy and market-data
        # checks.  Once an operator made a process-bound choice, no order path
        # may even continue its validation against a differently bound session.
        selection_problem = self._selection_problem(self._terminal)
        if selection_problem is not None:
            raise MT5SubmitRefused(*selection_problem)
        if not self._armed:
            raise MT5SubmitRefused("mt5_trading_not_armed")

        # Re-read the selected terminal's account immediately before execution.
        # A changed identity is reported, disarmed, and refused; validation is
        # diagnostic only and never adopts the new account for this order.
        account_validation = self._ensure_account_current()
        fingerprint = self.account_fingerprint()
        if (
            not self._identity_verified
            or not self._armed
            or self._armed_identity != self._account_identity
            or (self._armed_fingerprint and fingerprint != self._armed_fingerprint)
        ):
            raise MT5SubmitRefused(
                "mt5_account_changed_since_confirmation",
                fingerprint or "unknown",
            )
        if not account_validation["valid"]:
            raise MT5SubmitRefused(
                "mt5_account_profile_invalid",
                ",".join(account_validation["problems"]),
            )
        if str(decision.authority_fingerprint) != fingerprint:
            raise MT5SubmitRefused("mt5_live_approval_account_mismatch")
        if self._terms is None:
            raise MT5SubmitRefused("mt5_account_terms_refused")
        if not self._status.trade_allowed:
            raise MT5SubmitRefused("mt5_terminal_trading_not_allowed")

        if str(intent.account_currency).strip().upper() != self._terms.currency:
            raise MT5SubmitRefused(
                "mt5_account_currency_mismatch",
                f"intent={intent.account_currency} broker={self._terms.currency}",
            )

        unresolved = self.unresolved_request_ids()
        if unresolved:
            self.disarm(reason="unresolved_order_present")
            raise MT5SubmitRefused("mt5_unresolved_order_present", ",".join(unresolved))
        unresolved_protection = self.unresolved_protection_modification_ids()
        if unresolved_protection:
            self.disarm(reason="unresolved_protection_modification_present")
            raise MT5SubmitRefused(
                "mt5_unresolved_protection_modification_present",
                ",".join(unresolved_protection),
            )

        if self.lifecycle_lookup is None:
            raise MT5SubmitRefused("mt5_strategy_lifecycle_not_supplied")
        lifecycle = self.lifecycle_lookup(intent.strategy_id)
        if lifecycle is None:
            raise MT5SubmitRefused("mt5_strategy_unknown", intent.strategy_id)
        approve = getattr(lifecycle, "approve_active", None)
        if not callable(approve) or not approve():
            raise MT5SubmitRefused("mt5_strategy_not_approved_active", intent.strategy_id)

        if str(intent.spec_version) != str(spec.spec_version):
            raise MT5SubmitRefused(
                "mt5_spec_version_mismatch",
                f"intent={intent.spec_version} catalog={spec.spec_version}",
            )
        intent_identity = str(
            getattr(intent, "instrument_key", "") or intent.pair or ""
        )
        spec_identity = str(
            getattr(spec, "instrument_key", "") or spec.pair or ""
        )
        intent_type = str(getattr(intent, "instrument_type", "FX") or "FX").upper()
        spec_type = str(getattr(spec, "instrument_type", "FX") or "FX").upper()
        if intent_type == "CFD" or spec_type == "CFD":
            # CFD identity is the exact broker symbol, including case.  Do not
            # let a case-insensitive comparison turn a different symbol into
            # the reviewed one.
            identities_match = intent_identity == spec_identity
        else:
            identities_match = intent_identity.upper() == spec_identity.upper()
        if (
            not intent_identity
            or not spec_identity
            or not identities_match
            or intent_type != spec_type
        ):
            raise MT5SubmitRefused("mt5_intent_pair_mismatch")

        symbol, info = self.symbol_info(spec)
        try:
            require_trading(spec, info)
        except MT5DataRefused as exc:
            raise MT5SubmitRefused(exc.reason, exc.detail) from exc
        positions = self.positions(symbol=symbol)
        conflict = netting_conflict(
            positions,
            symbol=symbol,
            side=intent.side.value if hasattr(intent.side, "value") else str(intent.side),
            accounting=self._terms.position_accounting,
            approved_close=bool(intent.close_position_id),
        )
        if conflict:
            raise MT5SubmitRefused(conflict)

        close_ticket = 0
        if intent.close_position_id:
            match = [
                position
                for position in positions
                if str(intent.close_position_id) in {
                    str(position.ticket),
                    str(position.identifier),
                }
            ]
            if not match:
                raise MT5SubmitRefused("mt5_close_position_not_found", intent.close_position_id)
            position = match[0]
            requested = Decimal(str(intent.quantity))
            problem = close_volume_check(position, requested)
            if problem:
                raise MT5SubmitRefused("mt5_close_volume_invalid", problem)
            close_ticket = position.ticket

        tick = self.terminal.tick(symbol)
        side = intent.side.value if hasattr(intent.side, "value") else str(intent.side).upper()
        market_price = tick.ask if side == "BUY" else tick.bid
        drift = abs(market_price - Decimal(str(intent.executable_price)))
        point = spec.price_tick_size_decimal()
        drift_points = drift / point if point > 0 else Decimal("Infinity")
        self._require_fresh_quote(tick, max_quote_age_seconds)
        if drift_points > Decimal(self.settings.max_price_drift_points):
            raise MT5SubmitRefused(
                "mt5_price_drift_exceeded",
                f"drift_points={drift_points.normalize()}",
            )

        lots, volume_result = to_broker_volume(spec, Decimal(str(intent.quantity)), info)
        if lots is None:
            raise MT5SubmitRefused("mt5_volume_invalid", volume_result.reason)
        margin = margin_for_order(
            self.terminal, side=side, symbol=symbol, volume=lots, price=market_price
        )
        if self._terms.margin_free is not None and margin > self._terms.margin_free:
            raise MT5SubmitRefused(
                "mt5_insufficient_free_margin",
                f"required={margin} free={self._terms.margin_free}",
            )

        # Protection is a property of the account, not only of the new order: a
        # position this deployment placed without a stop blocks the next entry
        # until it is dealt with.  Refusing here means the write-ahead row and
        # the order itself are never created.
        stop = {
            "declared": "",
            "distance_points": None,
            "valid": True,
            "reason": "",
        }
        take_profit: Decimal | None = None
        take_profit_points = 0
        if intent.close_position_id is None:
            stop = self.stop_requirement(spec, symbol=symbol, info=info)
            if not stop.get("valid"):
                raise MT5SubmitRefused(
                    stop.get("reason") or "mt5_protective_stop_unavailable",
                    stop.get("detail", ""),
                )
            exit_policy, take_profit, take_profit_points = self._entry_exit(
                intent, side=side, reference=market_price, info=info
            )
            try:
                unprotected = self.unprotected_positions()
            except Exception as exc:
                raise MT5SubmitRefused(
                    "mt5_positions_unavailable", type(exc).__name__
                ) from exc
            if unprotected:
                raise MT5SubmitRefused(
                    "mt5_unprotected_position_present",
                    ",".join(str(row.get("ticket", 0)) for row in unprotected),
                )

        return {
            "decision_id": str(getattr(decision, "audit_event", {}).get("event_id", "")),
            "request_id": intent.request_id,
            "strategy_id": intent.strategy_id,
            "strategy_stage": str(getattr(lifecycle, "stage", "")),
            "account_currency": self._terms.currency,
            "account_fingerprint": self.account_fingerprint(),
            "account_mode": self.account_mode,
            "position_accounting": self._terms.position_accounting,
            "symbol": symbol,
            "price_reference": market_price,
            "price_drift_points": drift_points,
            "volume_lots": lots,
            "margin_required": margin,
            "margin_free": self._terms.margin_free,
            "close_position_ticket": close_ticket,
            "protective_stop": dict(stop),
            "protective_stop_points": stop.get("distance_points") or 0,
            "exit_policy": exit_policy,
            "take_profit": "" if take_profit is None else str(take_profit),
            "take_profit_points": take_profit_points,
            "checks": [
                "settings_valid",
                "trading_enabled",
                "connected",
                "armed",
                "account_revalidated",
                "trade_allowed",
                "account_currency_matches",
                "no_unresolved_order",
                "strategy_approved_active",
                "spec_version_matches",
                "symbol_terms_match",
                "no_netting_conflict",
                "quote_fresh",
                "price_drift_within_limit",
                "volume_valid",
                "margin_covered",
                "protective_stop_configured",
                "protective_stop_above_broker_minimum",
                "no_unprotected_position",
            ],
        }

    def _verify_stop(
        self,
        *,
        symbol: str,
        side: str,
        expected: Decimal | None,
        points: int,
        declared: str,
        point: Decimal | None,
        outcome: MT5OrderOutcome,
        expected_target: Decimal | None = None,
        exit_policy: str = "",
        request_comment: str = "",
    ) -> dict[str, Any]:
        """Ask the broker what stop the position actually carries.

        The answer is never inferred from the request: a stop that was sent but
        is not visible on the broker's position record is ``verified: False``.
        """

        record: dict[str, Any] = {
            "declared": declared,
            "requested": "" if expected is None else str(expected),
            "points": int(points),
            "verified": False,
            "broker_stop_loss": "",
            "broker_take_profit": "",
            "exit_policy": exit_policy,
            "take_profit_requested": "" if expected_target is None else str(expected_target),
            "take_profit_verified": expected_target is None and exit_policy != "MANUAL_CLOSE",
            "detail": "",
            "ticket": 0,
        }
        if not outcome.accepted:
            record["detail"] = "order_not_accepted"
            return record
        try:
            positions = self.positions(symbol=symbol)
        except Exception as exc:
            record["detail"] = f"positions_unavailable:{type(exc).__name__}"
            return record
        candidates = [
            position
            for position in positions
            if position.symbol.upper() == str(symbol).upper()
            and position.side == str(side).upper()
            and int(position.magic) == int(self.settings.magic)
            and (not request_comment or position.comment == request_comment)
        ]
        if len(candidates) > 1:
            record["detail"] = "ambiguous_positions_after_send"
            return record
        position = candidates[0] if candidates else None
        tolerance = Decimal(point) if point is not None else Decimal(0)
        confirmed, detail = stop_loss_confirmed(position, expected, tolerance=tolerance)
        target_confirmed = bool(
            position is not None and expected_target is None and exit_policy != "MANUAL_CLOSE"
        )
        if position is not None:
            record["ticket"] = int(position.ticket)
            record["broker_stop_loss"] = (
                "" if position.stop_loss is None else str(position.stop_loss)
            )
            record["broker_take_profit"] = (
                "" if position.take_profit is None else str(position.take_profit)
            )
            observed_target = position.take_profit
            if expected_target is not None:
                target_confirmed = bool(
                    observed_target is not None
                    and observed_target > 0
                    and abs(Decimal(observed_target) - Decimal(expected_target)) <= tolerance
                )
                if not target_confirmed:
                    detail = "take_profit_not_confirmed"
            elif exit_policy == "MANUAL_CLOSE":
                target_confirmed = observed_target is None or observed_target <= 0
                if not target_confirmed:
                    detail = "unexpected_take_profit_present"
        record["take_profit_verified"] = bool(target_confirmed)
        record["verified"] = bool(confirmed and target_confirmed)
        record["detail"] = detail
        return record

    # -- auditing -------------------------------------------------------

    def _audit(self, event_type: str, **fields: Any) -> None:
        if self.audit_log is None:
            return
        payload: dict[str, Any] = {
            "event_type": event_type,
            "broker_id": BROKER_ID,
            "provider": "official_metatrader5_python",
            "execution_mode": self.capabilities.execution_mode,
        }
        for key in (
            "allowed",
            "reason",
            "request_id",
            "state",
            "symbol",
            "side",
            "volume",
            "price",
            "retcode",
            "retcode_name",
            "classification",
            "unknown",
            "permits_resend",
            "volume_filled",
            "account_login",
            "account_server",
            "account_currency",
            "trade_mode",
            "margin_mode",
            "trade_allowed",
            "mode",
            "evidence",
            "protective_stop",
            "protective_stop_points",
            "position_ticket",
            "target_price",
            "broker_stop_loss",
            "broker_take_profit",
            "verified",
            "action",
            "live",
        ):
            if key in fields:
                payload[key] = (
                    mask_account_login(fields[key])
                    if key == "account_login"
                    else fields[key]
                )
        self.audit_log.record(payload)


def make_mt5_adapter(
    *,
    settings: MT5Settings,
    repository: Any,
    audit_log: Any,
    lifecycle_lookup: Callable[[str], Any] | None = None,
    clock: Callable[[], datetime] | None = None,
    terminal_factory: Callable[[], Any] | None = None,
    terminal_selection_factory: Callable[[], dict[str, Any] | None] | None = None,
) -> MT5TradingAdapter:
    """Construct the guarded adapter for workstation wiring or tests. Sends nothing."""

    if not isinstance(settings, MT5Settings):
        raise MT5SettingsError("invalid_mt5_settings")
    return MT5TradingAdapter(
        settings=settings,
        repository=repository,
        audit_log=audit_log,
        lifecycle_lookup=lifecycle_lookup,
        clock=clock,
        terminal_factory=terminal_factory,
        terminal_selection_factory=terminal_selection_factory,
    )


__all__ = [
    "MT5BrokerCapabilities",
    "MT5OrderReceipt",
    "MT5SubmitRefused",
    "MT5TradingAdapter",
    "make_mt5_adapter",
    "MT5_FINAL_STATES",
    "MT5ExecutionMode",
]
