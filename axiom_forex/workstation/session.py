"""Observation-only terminal session.

The workstation looks at a terminal; it never trades through one. Its Setup
boundary may make one explicit selected-terminal sign-in request, but that
request is not an execution capability and never changes the active mode. The
execution separation is enforced structurally rather than by convention:

* this module builds :class:`~axiom_forex.brokers.mt5.terminal.MT5Terminal`
  directly -- the *data* half of the MT5 integration -- and never imports
  :class:`MT5TradingAdapter`.  There is no arming flag, no ``submit``, no
  ``order_send`` and no ``order_check`` anywhere in the object graph the UI holds;
* connections happen only when :meth:`ObservationSession.connect` is called from
  an explicit operator action; nothing reconnects on its own, and nothing
  disconnects on its own;
* the snapshot is redacted: account login becomes a fingerprint, and balances,
  equity, margin and profit are never copied into it.

``SimulatedObservationSource`` exists so the interface can be explored on a
machine without MT5.  It is always labelled ``SIMULATED`` in every surface, it
never contacts anything, and it is only ever selected by an explicit flag.

The object *here* is still data-only.  Paper trading reads prices from the same
terminal session through :meth:`MT5ObservationSource.market_data`, which wraps
the terminal's quote/ticks surface -- never an order surface -- so paper mode
can be priced from real broker data without any execution capability existing in
this module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

from ..brokers.mt5.identity import account_fingerprint
from ..brokers.mt5.terminal import (
    MT5DataRefused,
    MT5Error,
    MT5FailureDiagnostic,
    MT5ModuleUnavailable,
    MT5Terminal,
    MT5TerminalUnavailable,
)
from ..brokers.mt5.terminals import (
    MT5TerminalChoiceRefused,
    TerminalChoice,
    attach_path_problem,
    discovery_report,
    normalise_terminal_path,
    resolve as resolve_choice,
)
from ..config.mt5 import MT5Settings, MT5SettingsError, mask_account_login

#: States a session can be in.  The UI renders each one differently.
DISCONNECTED = "DISCONNECTED"
CONNECTING = "CONNECTING"
CONNECTED = "CONNECTED"
ERROR = "ERROR"

#: How many symbol *names* the status snapshot carries to the browser.  This is a
#: payload cap for one JSON field only: it never limits what is classified, because
#: the symbol catalogue reads the whole reported list.
MAX_SYMBOLS = 120

#: How many per-symbol specification reads the fallback path may make when a
#: terminal adapter cannot return specifications in bulk.  Generous on purpose --
#: it exists so a pathological symbol list cannot stall the page, and the page says
#: how many names it did not reach rather than pretending the list ended there.
MAX_SYMBOL_READS = 1000


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ConnectionRefused(Exception):
    """Connect was attempted and refused, with an operator-readable reason."""

    def __init__(
        self,
        reason: str,
        detail: str = "",
        hint: str = "",
        *,
        diagnostic: MT5FailureDiagnostic | None = None,
    ):
        self.reason = reason
        self.detail = detail
        self.hint = hint
        #: Only a bounded :class:`MT5FailureDiagnostic` may cross from the
        #: official package into an operator-visible session view.  Raw external
        #: exception text remains outside this object.
        self.diagnostic = diagnostic
        super().__init__(reason if not detail else f"{reason}: {detail}")

    def audit_view(self) -> dict[str, Any]:
        result = {"reason": self.reason, "detail": self.detail, "hint": self.hint}
        if self.diagnostic is not None:
            result["diagnostic"] = self.diagnostic.audit_view()
        return result


#: Reasons a Connect attempt can fail where the fix is in the terminal, not in
#: this app.  Each hint names the exact next step; none of them suggests
#: relaxing a check, and none echoes a value from the settings document.
CONNECT_HINTS: dict[str, str] = {
    "mt5_account_mismatch": (
        "MetaTrader 5 is signed in to a different account than the one "
        "mt5_settings.local.json names. Either sign in to the configured account "
        "inside MetaTrader 5 and press Connect again, or use the separately "
        "confirmed Setup switch for the selected terminal. AXIOM will not accept "
        "a different account without exact selected-terminal readback."
    ),
    "mt5_server_mismatch": (
        "The terminal is connected to a different broker server than the one "
        "mt5_settings.local.json names. Switch to an account on the configured "
        "server inside MetaTrader 5, then press Connect again -- or correct the "
        "settings document if that server is the one you meant."
    ),
    "mt5_account_switch_unverified": (
        "The explicit account switch did not read back the configured identity on "
        "the selected terminal. LIVE remains blocked. Verify the terminal and retry "
        "only after its process is unique and all broker exposure is resolved."
    ),
    "mt5_login_material_missing": (
        "Enter the terminal password in the local Setup form and press Connect. "
        "AXIOM does not retain a blank or missing password."
    ),
    "mt5_login_refused": (
        "MetaTrader 5 did not accept that sign-in attempt. Check the server, account "
        "number, and password in the local Setup form, then try again explicitly."
    ),
    "mt5_login_identity_mismatch": (
        "MetaTrader 5 did not read back the configured server and account after the "
        "login attempt. AXIOM refused the connection; no trading authority changed."
    ),
    "mt5_initialize_refused": (
        "MetaTrader 5 refused API initialization before AXIOM submitted the Setup "
        "password. Setup records only the API code and a sanitized diagnostic. The "
        "documented code category is generic, not proof of a terminal title, path, "
        "account, or broker cause; finish the terminal's own startup/update state and "
        "make a new explicit request."
    ),
    "mt5_terminal_selection_required": (
        "Choose one unique, already-running MetaTrader 5 terminal in Setup before "
        "connecting. AXIOM will not guess a process or launch a terminal."
    ),
    "mt5_account_switch_positions_open": (
        "The selected terminal has open broker positions. AXIOM did not close or "
        "move them; resolve them independently before attempting an account switch."
    ),
    "mt5_account_switch_orders_open": (
        "The selected terminal has open broker orders. AXIOM did not cancel them; "
        "resolve them independently before attempting an account switch."
    ),
    "mt5_account_switch_recovery_unresolved": (
        "An MT5 order outcome is still unresolved in AXIOM's durable record. "
        "Reconcile it before attempting an account switch."
    ),
    "mt5_terminal_not_connected": (
        "The terminal answered but is not connected to a broker. Reconnect inside "
        "MetaTrader 5, then press Connect here again."
    ),
    "mt5_terminal_ambiguous": (
        "More than one running MetaTrader 5 terminal shares the selected "
        "executable path, and the official MetaTrader5 API selects a terminal by "
        "path -- it cannot name which of those processes would receive an order. "
        "AXIOM refuses instead of guessing. Close every copy but the one you "
        "mean, then press Connect again."
    ),
    "mt5_terminal_path_mismatch": (
        "The terminal session attached to a process that is not the one you "
        "selected. Disconnect, close one of the terminals, and press Connect "
        "again. No order may be sent until the session and the selection name "
        "the same running terminal."
    ),
    "mt5_terminal_pid_mismatch": (
        "The terminal session reported a different process than the one you "
        "selected. Disconnect, refresh the list of running terminals, and choose "
        "the intended terminal again. AXIOM will not route an order by guesswork."
    ),
    "mt5_terminal_not_running": (
        "The configured or selected MetaTrader 5 terminal is not running. Open it "
        "yourself, sign in there if needed, refresh Setup, and press Connect again. "
        "AXIOM never starts a terminal for you."
    ),
    "mt5_terminal_path_unavailable": (
        "Windows reported a MetaTrader 5 process but did not allow AXIOM to read "
        "its executable path. Run AXIOM with permission to inspect that process or "
        "use a terminal that can be identified unambiguously."
    ),
    "mt5_terminal_probe_failed": (
        "AXIOM could not read the local list of running MetaTrader 5 processes, "
        "so it cannot prove which terminal would answer. Resolve the Windows "
        "permission issue and press Connect again."
    ),
    "mt5_selected_terminal_not_connected": (
        "The selected terminal is not the open observation session. Connect the "
        "selected terminal from Setup first; AXIOM will not create another terminal "
        "connection for a live order route."
    ),
    "mt5_shared_terminal_not_connected": (
        "The shared observation terminal is not connected. Connect it from Setup "
        "first; AXIOM will not open a second terminal session."
    ),
    "mt5_existing_session_required": (
        "AXIOM requires the selected MetaTrader 5 terminal to already be running. "
        "Open it yourself, select it in Setup, then use Setup's explicit local sign-in request; AXIOM never starts a terminal or guesses its process."
    ),
    "mt5_terminal_selection_lost": (
        "The connected terminal is no longer bound to the choice made before "
        "Connect. Disconnect and select the terminal again; AXIOM will not route "
        "an order while that binding is missing."
    ),
    "mt5_terminal_selection_changed": (
        "The terminal selection changed after Connect. Disconnect and reconnect "
        "before trading so observation and order routing remain on one terminal."
    ),
}

DEFAULT_CONNECT_HINT = (
    "Open MetaTrader 5 and leave it running. In Setup, select the intended "
    "terminal and use the explicit connection flow; AXIOM will not start or "
    "guess a terminal."
)


@runtime_checkable
class ObservationSource(Protocol):
    """The narrow read-only surface the workstation may use."""

    source_id: str
    kind: str  # "LIVE_TERMINAL" | "SIMULATED"
    label: str

    def connect(self) -> None: ...

    def disconnect(self) -> None: ...

    def snapshot(self) -> dict[str, Any]: ...

    def symbol_records(self) -> Sequence[dict[str, Any]]: ...


@dataclass
class MT5ObservationSource:
    """Read-only access to a real terminal through the official package."""

    settings: MT5Settings
    module: Any | None = None
    clock: Callable[[], datetime] | None = None
    source_id: str = "mt5-terminal"
    kind: str = "LIVE_TERMINAL"
    label: str = "MetaTrader 5 terminal"
    _terminal: MT5Terminal | None = field(default=None, init=False, repr=False)
    #: The operator's chosen running terminal, in force until this process ends
    #: or the operator chooses another one.  ``None`` means "the configured path".
    _selection: TerminalChoice | None = field(default=None, init=False, repr=False)
    _candidates: tuple[Any, ...] = field(default=(), init=False, repr=False)
    #: The last running-terminal read, kept for the page that renders it.
    terminals_payload: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    #: What the connected session reported about itself; separate from the
    #: process list above, because one is a connection and the other is not.
    observed_terminal: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    observed_terminals: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    #: Sanitized identity from the most recent Setup sign-in attempt.  It is
    #: intentionally separate from a normal session snapshot: a failed readback
    #: must be explainable without publishing an unverified account as connected.
    login_observation: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    #: Injected process probe (tests only).  ``None`` uses the Windows one.
    process_lister: Any = field(default=None, repr=False)
    title_lookup: Any = field(default=None, repr=False)

    def _module(self) -> Any:
        if self.module is None:
            from ..brokers.mt5.terminal import import_mt5

            self.module = import_mt5()
        return self.module

    @property
    def connected(self) -> bool:
        return self._terminal is not None and self._terminal.connected

    def connect(self) -> None:
        validation = self.settings.validate()
        if not validation.valid:
            raise ConnectionRefused(
                "mt5_settings_invalid",
                validation.reason,
                "Fix the local settings document, then try again.",
            )
        selection, selection_error = self._selection_for_connect()
        if selection_error is not None:
            reason, detail = selection_error
            raise ConnectionRefused(
                reason, detail, CONNECT_HINTS.get(reason, DEFAULT_CONNECT_HINT)
            )
        settings = selection.settings_for(self.settings) if selection is not None else self.settings
        try:
            module = self._module()
        except MT5ModuleUnavailable as exc:
            raise ConnectionRefused(
                "metatrader5_package_missing",
                exc.detail,
                "Install the official package: py -m pip install MetaTrader5",
            ) from exc
        terminal = MT5Terminal(
            settings,
            module=module,
            clock=self.clock,
            process_lister=self.process_lister,
        )
        try:
            status = terminal.connect()
        except MT5TerminalUnavailable as exc:
            raise ConnectionRefused(
                exc.reason,
                exc.detail,
                CONNECT_HINTS.get(exc.reason, DEFAULT_CONNECT_HINT),
                diagnostic=exc.diagnostic,
            ) from exc
        except MT5Error as exc:
            raise ConnectionRefused(
                exc.reason,
                exc.detail,
                CONNECT_HINTS.get(exc.reason, DEFAULT_CONNECT_HINT),
                diagnostic=exc.diagnostic,
            ) from exc
        if selection is not None:
            # The terminal names the folder it runs from.  When that is not the
            # selected terminal, this session is talking to another process, and
            # an order routed through it could land somewhere nobody chose.
            problem = attach_path_problem(selection, status)
            if problem is not None:
                terminal.disconnect()
                raise ConnectionRefused(
                    problem.reason,
                    problem.detail,
                    CONNECT_HINTS.get(problem.reason, DEFAULT_CONNECT_HINT),
                )
            self.observed_terminal = dict(selection.audit_view())
        else:
            self.observed_terminals = self.terminals()
        self._terminal = terminal
        self._selection = selection

    def _record_login_observation(
        self, status: Any, selection: TerminalChoice | None
    ) -> None:
        """Keep only explainable, non-secret identity facts from Setup login.

        This is deliberately useful after a refusal: an operator can see which
        server and masked login the selected terminal reported, while the source
        remains disconnected and no unverified account becomes a session.
        """

        try:
            observed_login = mask_account_login(getattr(status, "account_login", ""))
            observed_server = str(getattr(status, "account_server", "") or "")
        except Exception:
            observed_login, observed_server = "not available", "not available"
        self.login_observation = {
            "account": observed_login,
            "server": observed_server or "not available",
            "terminal": str(getattr(selection, "label", "") or "selected terminal"),
            "selected": bool(selection),
        }

    def _selection_binding_problem(self) -> tuple[str, str] | None:
        """Fresh selected-process evidence, never a stale in-memory assertion."""

        binding = self.selection_binding()
        if binding is None:
            return ("mt5_terminal_selection_required", "no selected running terminal")
        reason = str(binding.get("problem") or "")
        if not reason:
            return None
        return reason, str(binding.get("problem_detail") or "")

    def connect_with_transient_credentials(self, credential_material: Any) -> None:
        """Connect and sign in through the explicit local Setup flow.

        The browser-supplied material is used for this one request only.  The
        selected running process is re-proven before attach and after login, and
        the configured server/login are read back from the terminal before this
        source publishes a connected session.  No execution mode, adapter arm,
        approval, runner, or order capability is changed here.
        """

        validation = self.settings.validate()
        if not validation.valid:
            raise ConnectionRefused(
                "mt5_settings_invalid",
                validation.reason,
                "Correct the non-secret connection profile in Setup and try again.",
            )
        selection, selection_error = self._selection_for_connect(require_explicit=True)
        if selection_error is not None:
            reason, detail = selection_error
            raise ConnectionRefused(
                reason, detail, CONNECT_HINTS.get(reason, DEFAULT_CONNECT_HINT)
            )
        if selection is None:
            raise ConnectionRefused(
                "mt5_terminal_selection_required",
                "no selected running terminal",
                CONNECT_HINTS["mt5_terminal_selection_required"],
            )
        try:
            module = self._module()
        except MT5ModuleUnavailable as exc:
            raise ConnectionRefused(
                "metatrader5_package_missing",
                exc.detail,
                "Install the official package: py -m pip install MetaTrader5",
            ) from exc
        terminal = MT5Terminal(
            selection.settings_for(self.settings),
            module=module,
            clock=self.clock,
            process_lister=self.process_lister,
        )
        try:
            before = terminal.connect_for_explicit_account_switch()
            self._record_login_observation(before, selection)
            problem = attach_path_problem(selection, before)
            if problem is not None:
                raise ConnectionRefused(
                    problem.reason,
                    problem.detail,
                    CONNECT_HINTS.get(problem.reason, DEFAULT_CONNECT_HINT),
                )
            binding_problem = self._selection_binding_problem()
            if binding_problem is not None:
                reason, detail = binding_problem
                raise ConnectionRefused(
                    reason, detail, CONNECT_HINTS.get(reason, DEFAULT_CONNECT_HINT)
                )
            after = terminal.login_to_configured_identity(credential_material)
            self._record_login_observation(after, selection)
            problem = attach_path_problem(selection, after)
            if problem is not None:
                raise ConnectionRefused(
                    problem.reason,
                    problem.detail,
                    CONNECT_HINTS.get(problem.reason, DEFAULT_CONNECT_HINT),
                )
            binding_problem = self._selection_binding_problem()
            if binding_problem is not None:
                reason, detail = binding_problem
                raise ConnectionRefused(
                    reason, detail, CONNECT_HINTS.get(reason, DEFAULT_CONNECT_HINT)
                )
        except ConnectionRefused:
            terminal.disconnect()
            raise
        except MT5TerminalUnavailable as exc:
            terminal.disconnect()
            raise ConnectionRefused(
                exc.reason,
                exc.detail,
                CONNECT_HINTS.get(exc.reason, DEFAULT_CONNECT_HINT),
                diagnostic=exc.diagnostic,
            ) from exc
        except MT5Error as exc:
            terminal.disconnect()
            raise ConnectionRefused(
                exc.reason,
                exc.detail,
                CONNECT_HINTS.get(exc.reason, DEFAULT_CONNECT_HINT),
                diagnostic=exc.diagnostic,
            ) from exc
        except Exception as exc:
            terminal.disconnect()
            raise ConnectionRefused("mt5_login_refused", type(exc).__name__, CONNECT_HINTS["mt5_login_refused"]) from exc
        self._terminal = terminal
        self._selection = selection
        self.observed_terminal = dict(selection.audit_view())

    def begin_explicit_account_switch(self) -> MT5Terminal:
        """Attach to the selected running terminal for one guarded switch attempt.

        Standard :meth:`connect` never accepts a configured-account mismatch. An
        explicit switch needs a read of that same selected terminal *before* it
        can decide whether a login request is safe, so this narrowly scoped
        method opens the already-running session without adopting its account.
        It does not read a credential, call ``login``, or make the terminal
        executable for AXIOM. The account-switch controller must complete an
        exact target readback or abort this session.
        """

        validation = self.settings.validate()
        if not validation.valid:
            raise ConnectionRefused(
                "mt5_settings_invalid",
                validation.reason,
                "Fix the local settings document, then try again.",
            )
        if self.kind != "LIVE_TERMINAL":
            raise ConnectionRefused(
                "mt5_account_switch_unavailable",
                "the offline simulator has no MetaTrader 5 terminal",
                "Choose a real already-running MetaTrader 5 terminal first.",
            )
        if self._terminal is not None and self._terminal.connected:
            binding = self.selection_binding()
            problem = str((binding or {}).get("problem") or "")
            if problem:
                raise ConnectionRefused(
                    problem,
                    str((binding or {}).get("problem_detail") or ""),
                    CONNECT_HINTS.get(problem, DEFAULT_CONNECT_HINT),
                )
            return self._terminal

        selection, selection_error = self._selection_for_connect()
        if selection_error is not None:
            reason, detail = selection_error
            raise ConnectionRefused(
                reason, detail, CONNECT_HINTS.get(reason, DEFAULT_CONNECT_HINT)
            )
        if selection is None:
            raise ConnectionRefused(
                "mt5_terminal_selection_required",
                "the target terminal could not be bound to one running process",
                "Choose one unique running terminal in Setup before switching accounts.",
            )
        try:
            module = self._module()
        except MT5ModuleUnavailable as exc:
            raise ConnectionRefused(
                "metatrader5_package_missing",
                exc.detail,
                "Install the official package: py -m pip install MetaTrader5",
            ) from exc
        terminal = MT5Terminal(
            selection.settings_for(self.settings),
            module=module,
            clock=self.clock,
            process_lister=self.process_lister,
        )
        try:
            status = terminal.connect_for_explicit_account_switch()
            problem = attach_path_problem(selection, status)
            if problem is not None:
                raise ConnectionRefused(
                    problem.reason,
                    problem.detail,
                    CONNECT_HINTS.get(problem.reason, DEFAULT_CONNECT_HINT),
                )
        except ConnectionRefused:
            terminal.disconnect()
            raise
        except MT5TerminalUnavailable as exc:
            terminal.disconnect()
            raise ConnectionRefused(
                exc.reason,
                exc.detail,
                CONNECT_HINTS.get(exc.reason, DEFAULT_CONNECT_HINT),
                diagnostic=exc.diagnostic,
            ) from exc
        except MT5Error as exc:
            terminal.disconnect()
            raise ConnectionRefused(
                exc.reason,
                exc.detail,
                CONNECT_HINTS.get(exc.reason, DEFAULT_CONNECT_HINT),
                diagnostic=exc.diagnostic,
            ) from exc
        # The source is connected only as a read-only, unverified bootstrap.
        # It is never surfaced as a normal ObservationSession connection until
        # ``complete_explicit_account_switch`` proves the configured target.
        self._terminal = terminal
        self._selection = selection
        self.observed_terminal = dict(selection.audit_view())
        return terminal

    def complete_explicit_account_switch(self, terminal: MT5Terminal) -> Any:
        """Accept the switch only after selected-process and target readback agree."""

        if terminal is not self._terminal or not terminal.connected:
            raise ConnectionRefused(
                "mt5_account_switch_session_lost",
                "the selected terminal session is no longer available",
                "Verify the terminal and begin the explicit switch again.",
            )
        selection = self._selection
        binding = self.selection_binding()
        if selection is None or binding is None:
            raise ConnectionRefused(
                "mt5_terminal_selection_lost",
                "the selected-terminal binding is unavailable",
                "Disconnect, choose the terminal again, and retry only after it is unique.",
            )
        problem_reason = str(binding.get("problem") or "")
        if problem_reason:
            raise ConnectionRefused(
                problem_reason,
                str(binding.get("problem_detail") or ""),
                CONNECT_HINTS.get(problem_reason, DEFAULT_CONNECT_HINT),
            )
        try:
            status = terminal.status()
        except MT5Error as exc:
            raise ConnectionRefused(
                exc.reason,
                exc.detail,
                CONNECT_HINTS.get(exc.reason, DEFAULT_CONNECT_HINT),
                diagnostic=exc.diagnostic,
            ) from exc
        problem = attach_path_problem(selection, status)
        if problem is not None:
            raise ConnectionRefused(
                problem.reason,
                problem.detail,
                CONNECT_HINTS.get(problem.reason, DEFAULT_CONNECT_HINT),
            )
        if (
            not status.terminal_connected
            or status.account_login != int(self.settings.account_login)
            or status.account_server != self.settings.server
        ):
            raise ConnectionRefused(
                "mt5_account_switch_unverified",
                "the selected terminal did not read back the configured account identity",
                "Verify the terminal account and server, then begin a new explicit switch attempt.",
            )
        self.observed_terminal = dict(selection.audit_view())
        return status

    def abort_explicit_account_switch(self, terminal: MT5Terminal | None = None) -> None:
        """Release AXIOM's API session after any failed or ambiguous switch attempt."""

        candidate = terminal or self._terminal
        if candidate is not None:
            try:
                candidate.disconnect()
            except Exception:
                pass
        if candidate is self._terminal:
            self._terminal = None
        self.observed_terminal = {}

    def _selection_for_connect(
        self, *, require_explicit: bool = False
    ) -> tuple[TerminalChoice | None, tuple[str, str] | None]:
        """The running terminal to open, or why no safe connection exists.

        This is the guard before the official API's ``initialize(path)`` call.
        That API may start a terminal when the path is absent, which is not an
        operation AXIOM is allowed to perform.  A process-table read therefore
        has to prove that the requested executable is already running before we
        call it.  The selected process is also rechecked after connect.
        """

        self.terminals()  # refresh the running list; a read, never a connection
        errors = tuple(self.terminals_payload.get("errors") or ())
        if errors:
            first = errors[0]
            reason = str(first.get("reason") or "mt5_terminal_probe_failed")
            detail = str(first.get("detail") or "")
            return None, (reason, detail)

        selection = self._selection
        if selection is not None:
            if not self.selected_terminal_running():
                return None, (
                    "mt5_terminal_not_running",
                    "the selected terminal is no longer running or is ambiguous",
                )
            return selection, None
        if require_explicit:
            return None, (
                "mt5_terminal_selection_required",
                "the Setup sign-in flow requires one selected running terminal",
            )

        # No click is required when the configured executable has exactly one
        # running process, but that process becomes a process-bound choice for
        # this connection.  This preserves the established configured-path flow
        # without ever asking initialize() to find or launch a terminal.
        configured_key = normalise_terminal_path(self.settings.terminal_path)
        configured = next(
            (item for item in self._candidates if item.path_key == configured_key), None
        )
        if configured is None or not configured.processes:
            return None, (
                "mt5_terminal_not_running",
                "the terminal path in the settings document has no running process",
            )
        if configured.ambiguous:
            return None, (
                "mt5_terminal_ambiguous",
                "several running terminals share the configured path",
            )
        if not configured.selectable:
            return None, (
                "mt5_terminal_not_running",
                "the configured terminal process cannot be identified safely",
            )
        try:
            return TerminalChoice.from_candidate(configured, configured=True), None
        except MT5TerminalChoiceRefused as exc:
            return None, (exc.reason, exc.detail)

    def configured_path_ambiguous(self) -> bool:
        wanted = normalise_terminal_path(self.settings.terminal_path)
        for candidate in self._candidates:
            if candidate.path_key == wanted:
                return bool(candidate.ambiguous)
        return False

    def select_terminal(self, key: str) -> dict[str, Any]:
        """Choose one running terminal, in place.  Connects nothing.

        Refused while a session is open: the observation source, the live
        adapter and every order route share the one session this object owns, so
        the terminal is chosen before Connect and never swapped underneath them.
        An ambiguous path is refused -- never resolved into a guess.
        """

        if self.connected:
            raise ConnectionRefused(
                "mt5_terminal_already_connected",
                "disconnect before choosing a different terminal",
                "Press Disconnect, choose the terminal, then press Connect.",
            )
        if self.kind != "LIVE_TERMINAL":
            raise ConnectionRefused(
                "mt5_terminal_choice_unavailable",
                "this source has no terminal to choose",
                "Terminal selection applies to a real MetaTrader 5 session only.",
            )
        self.terminals()
        try:
            choice = resolve_choice(self._candidates, key)
        except MT5TerminalChoiceRefused as exc:
            raise ConnectionRefused(
                exc.reason, exc.detail, CONNECT_HINTS.get(exc.reason, DEFAULT_CONNECT_HINT)
            ) from exc
        if choice is None:
            raise ConnectionRefused(
                "mt5_terminal_not_listed",
                "no running terminal matches that selection",
                "Reload the Setup page and choose from the terminals listed there.",
            )
        self._selection = choice
        return choice.audit_view()

    def clear_terminal_choice(self) -> None:
        """Forget the selection while disconnected.  Connects nothing.

        A connected session cannot be unbound underneath the shared live adapter:
        changing or clearing the choice is deliberately a disconnect-first action.
        """

        if self.connected:
            raise ConnectionRefused(
                "mt5_terminal_already_connected",
                "disconnect before clearing the terminal choice",
                "Press Disconnect, then choose a different terminal or use the configured path.",
            )
        self._selection = None
        self.observed_terminal = {}
        self.observed_terminals = self.terminals()

    def terminals(self) -> dict[str, Any]:
        """Every running terminal, read-only, for the chooser.

        The same list is handed to the live adapter as its adoption filter, so
        the observation session, the adapter and any order route can only ever
        attach to the terminal that appears here and was selected.
        """

        report = discovery_report(
            configured_path=str(self.settings.terminal_path),
            process_lister=self.process_lister,
            title_lookup=self.title_lookup,
        )
        self.terminals_payload = {
            "candidates": [item.audit_view() for item in report["candidates"]],
            "ambiguous_paths": list(report["ambiguous_paths"]),
            "errors": [item.audit_view() for item in report["errors"]],
            "configured_path": report["configured_path"],
            "selected_key": self.selected_terminal_key(),
        }
        self._candidates = tuple(report["candidates"])
        return self.terminals_payload

    def selected_terminal_key(self) -> str:
        selection = self._selection
        if selection is None:
            return ""
        return f"{selection.path_key}#{int(selection.pid or 0)}"

    @property
    def selected_terminal(self) -> dict[str, Any]:
        selection = self._selection
        return dict(selection.audit_view()) if selection is not None else {}

    def selected_terminal_running(self) -> bool:
        selection = self._selection
        if selection is None:
            return True
        for candidate in self._candidates:
            if normalise_terminal_path(candidate.executable_path) != selection.path_key:
                continue
            if candidate.ambiguous or not candidate.selectable:
                return False
            return any(int(item.pid) == int(selection.pid) for item in candidate.processes)
        return False

    def selection_binding(self) -> dict[str, Any] | None:
        """The selected-process binding and its current safety state.

        The live adapter calls this at connect and before every order route.  It
        refreshes the process table so a second process that appears at the same
        executable path after Connect turns into an explicit fail-closed binding
        problem, rather than a stale PID/path assertion.
        """

        selection = self._selection
        if selection is None:
            return None
        binding: dict[str, Any] = {
            "executable_path": selection.executable_path,
            "pid": int(selection.pid or 0),
            "label": selection.label,
        }
        # Keep this read local rather than calling ``terminals()``: execution
        # runs on its own worker thread, while a browser page can refresh the
        # chooser at the same time.  The binding check needs fresh evidence, not
        # a mutation of the UI's last-rendered payload.
        report = discovery_report(
            configured_path=str(self.settings.terminal_path),
            process_lister=self.process_lister,
            title_lookup=self.title_lookup,
        )
        errors = tuple(report.get("errors") or ())
        if errors:
            first = errors[0]
            binding["problem"] = str(getattr(first, "reason", "") or "mt5_terminal_probe_failed")
            binding["problem_detail"] = str(getattr(first, "detail", "") or "")
            return binding
        candidate = next(
            (
                item
                for item in tuple(report.get("candidates") or ())
                if normalise_terminal_path(item.executable_path) == selection.path_key
            ),
            None,
        )
        if candidate is None or not candidate.processes:
            binding["problem"] = "mt5_terminal_not_running"
            binding["problem_detail"] = "the selected terminal is no longer running"
        elif candidate.ambiguous:
            binding["problem"] = "mt5_terminal_ambiguous"
            binding["problem_detail"] = "multiple running terminals share the selected executable path"
        elif not candidate.selectable:
            binding["problem"] = "mt5_terminal_path_unavailable"
            binding["problem_detail"] = "the selected process no longer has a usable executable path"
        elif not any(int(item.pid) == int(selection.pid) for item in candidate.processes):
            binding["problem"] = "mt5_terminal_not_running"
            binding["problem_detail"] = "the selected terminal process is no longer running"
        return binding

    @property
    def terminal(self) -> MT5Terminal | None:
        """The connected terminal, for data-only reads (catalogue, ticks).

        The object returned has no order surface: ``quote``, ``tick``,
        ``symbol_names``, and ``symbol_info``.  Nothing here can send an order.
        """

        if self._terminal is None or not self._terminal.connected:
            return None
        return self._terminal

    def symbol_read(self) -> Any:
        """The terminal's whole symbol list with its specifications, read-only.

        Returns the :class:`~.symbols.SymbolRead`, which carries the records *and*
        how much of the reported list they cover.  Read-only, and never filled in: a
        symbol the terminal returns without a specification comes back with just its
        name, so the page can say it could not be verified instead of guessing what
        it is.  Broker names are kept byte for byte, suffixes included, and no call
        here selects anything in Market Watch or changes the account.
        """

        if self._terminal is None or not self._terminal.connected:
            from .symbols import SymbolRead

            return SymbolRead()
        from .symbols import records_from_terminal

        return records_from_terminal(self._terminal, MAX_SYMBOL_READS)

    def symbol_records(self) -> Sequence[dict[str, Any]]:
        """The same read as :meth:`symbol_read`, without its coverage counts."""

        return self.symbol_read().records

    def market_data(self, freshness: Any) -> Any:
        """The terminal's quote surface, wrapped for paper execution.

        This is the *data* half of the terminal: ``quote``, ``ticks``, and
        ``resolve_symbol``.  There is no order surface in the object returned, so
        a paper decision can be priced from real broker ticks without gaining any
        ability to send anything.
        """

        if self._terminal is None or not self._terminal.connected:
            raise ConnectionRefused(
                "not_connected",
                "no terminal session is open",
                "Press Connect first. Paper trading reads prices from the terminal "
                "you connected; without it there is no price to use.",
            )
        from ..execution.live_data_paper import TerminalMarketData

        return TerminalMarketData(
            terminal=self._terminal, freshness=freshness, clock=self.clock
        )

    def disconnect(self) -> None:
        if self._terminal is not None:
            self._terminal.disconnect()
        self._terminal = None

    def snapshot(self) -> dict[str, Any]:
        if self._terminal is None or not self._terminal.connected:
            return {"connected": False}
        try:
            status = self._terminal.status()
        except MT5Error as exc:
            return {"connected": False, "error": exc.reason}
        symbols: list[dict[str, Any]] = []
        symbol_error = ""
        #: How many symbols the terminal reported.  ``MAX_SYMBOLS`` caps only the names
        #: carried in this JSON payload, so the count has to come from the list itself:
        #: presenting the capped length as the total told an operator with a few
        #: thousand instruments that they had 120.
        symbols_reported = 0
        try:
            names = [str(name).strip() for name in self._terminal.symbol_names()]
            names = [name for name in names if name]
            symbols_reported = len(names)
            for name in names[:MAX_SYMBOLS]:
                symbols.append({"name": name, "tradable": None, "digits": None})
        except MT5DataRefused as exc:
            symbol_error = exc.reason
        return {
            "connected": True,
            "source_kind": self.kind,
            #: Where a paper fill would be priced from.  Real ticks, or none.
            "market_data": "TERMINAL_TICKS",
            "terminal": {
                "name": status.terminal_name,
                "build": status.build,
                "company": status.company,
                "connected": status.terminal_connected,
                "trade_allowed": status.trade_allowed,
                "tradeapi_disabled": status.tradeapi_disabled,
                #: Which running terminal this session is attached to: the
                #: operator's choice, and the process id the terminal reports.
                #: No account value is added here; the account stays below.
                "selected": dict(self.observed_terminal),
                "pid": status.terminal_pid,
                "path": status.path,
            },
            "account": {
                "login": "<redacted>",
                "fingerprint": account_fingerprint(status.account_login),
                "server": status.account_server,
                "company": status.company,
                "currency": status.account_currency,
                "currency_digits": status.currency_digits,
                "leverage": status.leverage,
                "mode": status.account_mode,
                "mode_confirmed": status.account_mode_confirmed,
                "trade_mode": status.trade_mode,
                "margin_mode": status.margin_mode_name,
                "fifo_close": status.fifo_close,
                "trade_allowed": status.trade_allowed,
                "balance_reporting": "withheld",
            },
            "symbols": symbols,
            #: What the terminal reported, next to what this payload carried.
            "symbols_reported": symbols_reported,
            "symbols_carried": len(symbols),
            "symbol_error": symbol_error,
            "observed_at": status.time if hasattr(status, "time") else None,
        }


#: The simulator's account is deliberately unlike a real one: an obviously fake
#: server name, a demo mode, and round numbers.  It is never presented as real.
SIMULATED_ACCOUNT = {
    "login": "<redacted>",
    "fingerprint": account_fingerprint(90000001),
    "server": "SIMULATOR-DEMO",
    "company": "AXIOM offline simulator",
    "currency": "USD",
    "currency_digits": 2,
    "leverage": 100,
    "mode": "DEMO",
    "mode_confirmed": True,
    "trade_mode": 0,
    "margin_mode": "RETAIL_HEDGING",
    "fifo_close": False,
    "trade_allowed": False,
    "balance_reporting": "withheld",
    #: Marks every value above as an illustration. Nothing here was read from a
    #: broker, and the interface must say so wherever it shows them.
    "sample": True,
}

SIMULATED_SYMBOLS: tuple[dict[str, Any], ...] = (
    {"name": "SAMPLE_EURUSD", "description": "Sample major pair", "digits": 5, "tradable": True},
    {"name": "SAMPLE_GBPUSD", "description": "Sample major pair", "digits": 5, "tradable": True},
    {"name": "SAMPLE_USDJPY", "description": "Sample major pair", "digits": 3, "tradable": True},
    {"name": "SAMPLE_XAUUSD", "description": "Sample metal", "digits": 2, "tradable": False},
)


@dataclass
class SimulatedObservationSource:
    """A labelled stand-in so the interface can be explored without MT5."""

    clock: Callable[[], datetime] | None = None
    source_id: str = "offline-simulator"
    kind: str = "SIMULATED"
    label: str = "Offline simulator (no terminal attached)"
    _connected: bool = field(default=False, init=False)

    @property
    def connected(self) -> bool:
        return self._connected

    def connect(self) -> None:
        self._connected = True

    def disconnect(self) -> None:
        self._connected = False

    def snapshot(self) -> dict[str, Any]:
        clock = self.clock or _utc_now
        if not self._connected:
            return {"connected": False, "source_kind": self.kind}
        return {
            "connected": True,
            "source_kind": self.kind,
            "market_data": "SAMPLE",
            "simulated": True,
            "terminal": {
                "name": "AXIOM offline simulator",
                "build": 0,
                "company": "AXIOM offline simulator",
                "connected": True,
                "trade_allowed": False,
                "tradeapi_disabled": True,
            },
            "account": dict(SIMULATED_ACCOUNT),
            "sample": True,
            "symbols": [dict(item) for item in SIMULATED_SYMBOLS],
            "symbols_reported": len(SIMULATED_SYMBOLS),
            "symbols_carried": len(SIMULATED_SYMBOLS),
            "symbol_error": "",
            "observed_at": clock(),
        }

    def symbol_records(self) -> Sequence[dict[str, Any]]:
        """Sample symbols only.  They carry no specification, so none of them can
        be verified as a currency pair -- and none of them pretends to be one."""

        if not self._connected:
            return ()
        return tuple(dict(item) for item in SIMULATED_SYMBOLS)


@dataclass
class ObservationSession:
    """Owns the connection lifecycle; the UI only calls these four methods."""

    source: ObservationSource
    clock: Callable[[], datetime] | None = None
    state: str = DISCONNECTED
    last_error: ConnectionRefused | None = None
    connected_at: datetime | None = None
    disconnected_at: datetime | None = None
    connect_count: int = 0
    snapshot_data: dict[str, Any] = field(default_factory=dict)

    # -- the only mutating operations, both explicit --------------------

    def connect(self) -> dict[str, Any]:
        """Connect because the operator asked.  Never called implicitly."""

        if self.state == CONNECTED:
            # Idempotent: pressing Connect twice must not re-open a session or
            # switch anything behind the operator's back.
            return self.view()
        self.state = CONNECTING
        try:
            self.source.connect()
        except ConnectionRefused as exc:
            self.state = ERROR
            self.last_error = exc
            self.snapshot_data = {}
            return self.view()
        except Exception as exc:  # defensive: no traceback reaches the page
            self.state = ERROR
            self.last_error = ConnectionRefused(
                "connection_failed", type(exc).__name__
            )
            self.snapshot_data = {}
            return self.view()
        self.state = CONNECTED
        self.last_error = None
        self.connected_at = (self.clock or _utc_now)()
        self.connect_count += 1
        self.snapshot_data = self.source.snapshot()
        return self.view()

    def connect_with_transient_credentials(self, credential_material: Any) -> dict[str, Any]:
        """Run the explicit local Setup sign-in flow exactly once.

        Standard :meth:`connect` remains the existing-session attach path.  This
        separate method is called only by the Setup Connect control after it has
        validated an explicit selected running terminal and a non-secret profile.
        It does not preserve credential material in the session object, snapshot,
        error, or return value.
        """

        if self.state == CONNECTED:
            self.last_error = ConnectionRefused(
                "mt5_terminal_already_connected",
                "disconnect before requesting another explicit sign-in",
                "Disconnect first; AXIOM will not change a connected terminal account implicitly.",
            )
            return self.view()
        connector = getattr(self.source, "connect_with_transient_credentials", None)
        if not callable(connector):
            self.state = ERROR
            self.last_error = ConnectionRefused(
                "mt5_setup_sign_in_unavailable",
                "this session has no local MetaTrader 5 sign-in source",
                "Save a valid connection profile and choose a running terminal in Setup.",
            )
            self.snapshot_data = {}
            return self.view()
        self.state = CONNECTING
        try:
            connector(credential_material)
            snapshot = self.source.snapshot()
        except ConnectionRefused as exc:
            self.state = ERROR
            self.last_error = exc
            self.snapshot_data = {}
            return self.view()
        except Exception as exc:
            self.state = ERROR
            self.last_error = ConnectionRefused("mt5_login_refused", type(exc).__name__)
            self.snapshot_data = {}
            return self.view()
        finally:
            # The only reference this wrapper owns is released before the page is
            # rendered or an error is recorded.  The source uses it synchronously
            # for one local MT5 API call and retains none either.
            credential_material = None
        if not snapshot.get("connected", False):
            self.state = ERROR
            self.last_error = ConnectionRefused("mt5_login_identity_mismatch")
            self.snapshot_data = {}
            return self.view()
        self.state = CONNECTED
        self.last_error = None
        self.connected_at = (self.clock or _utc_now)()
        self.connect_count += 1
        self.snapshot_data = snapshot
        return self.view()

    def replace_source(self, source: ObservationSource) -> None:
        """Install a newly saved profile while no session is open.

        The source object is replaced in place rather than replacing the
        ``ObservationSession`` itself: runner/read-only providers retain their
        one session reference and cannot keep a stale terminal behind a new
        profile.  A connected source is never swapped underneath them.
        """

        if self.connected or self.state == CONNECTING:
            raise ConnectionRefused(
                "mt5_terminal_already_connected",
                "disconnect before changing the connection profile",
                "Disconnect first. A terminal selection is process-bound for this workstation lifetime.",
            )
        try:
            self.source.disconnect()
        except Exception:
            pass
        self.source = source
        self.state = DISCONNECTED
        self.last_error = None
        self.snapshot_data = {}

    def disconnect(self) -> dict[str, Any]:
        """Disconnect because the operator asked.  Never called implicitly."""

        try:
            self.source.disconnect()
        except Exception:
            pass
        self.state = DISCONNECTED
        self.snapshot_data = {}
        self.disconnected_at = (self.clock or _utc_now)()
        return self.view()

    def accept_explicit_account_switch(self) -> dict[str, Any]:
        """Publish a switch session only after its controller verified identity.

        ``MT5ObservationSource.begin_explicit_account_switch`` deliberately
        keeps its temporary terminal out of this read model.  The account-switch
        controller calls this method only after post-login selected-process and
        configured-account readback both passed, so paper/live consumers never
        see an unverified target account as a normal session.
        """

        try:
            snapshot = self.source.snapshot()
        except Exception as exc:
            self.state = ERROR
            self.last_error = ConnectionRefused(
                "mt5_account_switch_unverified", type(exc).__name__
            )
            self.snapshot_data = {}
            return self.view()
        if not snapshot.get("connected", False):
            self.state = ERROR
            self.last_error = ConnectionRefused("mt5_account_switch_unverified")
            self.snapshot_data = {}
            return self.view()
        self.state = CONNECTED
        self.last_error = None
        self.connected_at = (self.clock or _utc_now)()
        self.connect_count += 1
        self.snapshot_data = snapshot
        return self.view()

    def fail_explicit_account_switch(self, reason: str) -> dict[str, Any]:
        """Keep an attempted-but-unverified switch out of every execution view."""

        self.state = ERROR
        self.last_error = ConnectionRefused(
            str(reason or "mt5_account_switch_unverified"),
            "the selected terminal account was not verified",
            "Verify the terminal, then explicitly reconnect or retry the guarded switch.",
        )
        self.snapshot_data = {}
        return self.view()

    def refresh(self) -> dict[str, Any]:
        """Re-read the current session.  Never connects."""

        if self.state == CONNECTED:
            try:
                fresh = self.source.snapshot()
            except Exception as exc:
                self.state = ERROR
                self.last_error = ConnectionRefused(
                    "snapshot_failed", type(exc).__name__
                )
                return self.view()
            if not fresh.get("connected", False):
                # The terminal closed the session; report it and stop.  Do not
                # reconnect -- that needs a fresh operator click.
                self.state = ERROR
                self.last_error = ConnectionRefused(
                    "terminal_disconnected",
                    str(fresh.get("error", "")),
                    "The terminal is no longer connected. Reopen MetaTrader 5 and "
                    "press Connect when you are ready.",
                )
                self.snapshot_data = {}
                return self.view()
            self.snapshot_data = fresh
        return self.view()

    # -- read model -----------------------------------------------------

    def should_poll(self) -> bool:
        return False

    def market_data_source(self) -> Any | None:
        """The connected source's read-only terminal surface, or ``None``.

        This is the *data* half of whatever is connected: symbol names, symbol
        specs, and ticks.  The object has no order surface at all, so a runner
        priced from it can read the broker's market without gaining any ability
        to trade.  ``None`` means "not connected" or "this source has no
        terminal" -- both are reported as blockers, never worked around.
        """

        if not self.connected:
            return None
        candidate = getattr(self.source, "terminal", None)
        # A property that refuses when disconnected is a refusal, not a crash.
        return candidate if candidate is not None else None

    def market_data(self, freshness: Any = None) -> Any:
        """The connected source's read-only quote surface.

        Raises :class:`ConnectionRefused` with an operator-facing reason instead
        of failing deep inside the runner, so the page can say what to do.
        """

        if not self.connected:
            raise ConnectionRefused(
                "terminal_not_connected",
                "no terminal session is open",
                "Press Connect on the Setup page, then start the runner again.",
            )
        provider = getattr(self.source, "market_data", None)
        if provider is None:
            raise ConnectionRefused(
                "market_data_unavailable",
                "this session exposes no live market data",
                "A simulator preview has no terminal to price from. Start the "
                "workstation against your terminal to run the live-tick lane.",
            )
        return provider(freshness)

    def market_data_class(self) -> str:
        """Where prices would come from right now: terminal ticks, or nothing."""

        if not self.connected:
            return "NONE"
        kind = getattr(self.source, "kind", "")
        if kind == "SIMULATED":
            return "SAMPLE"
        if kind == "LIVE_TERMINAL":
            return "TERMINAL_TICKS"
        return "NONE"

    @property
    def connected(self) -> bool:
        return self.state == CONNECTED

    def account(self) -> Mapping[str, Any]:
        return self.snapshot_data.get("account", {}) if self.connected else {}

    def symbols(self) -> Sequence[Mapping[str, Any]]:
        return self.snapshot_data.get("symbols", ()) if self.connected else ()

    def symbols_reported(self) -> int:
        """How many symbols the source reported, which may exceed ``symbols()``.

        The snapshot carries a capped number of names to keep the payload small; this
        is the count the source actually reported.  It never exceeds what was read, so
        a capped payload cannot pass itself off as the whole list.
        """

        if not self.connected:
            return 0
        reported = self.snapshot_data.get("symbols_reported")
        if isinstance(reported, int) and not isinstance(reported, bool):
            return max(0, reported)
        return len(self.symbols())

    def symbol_read(self) -> Any:
        """What the source read, with how much of its list that covers.

        Delegates to a source that can report its own coverage (the MT5 adapter
        does), so the page can say how many reported names were examined.  A
        source that only offers records is wrapped, and then nothing is claimed
        about names it may hold beyond them.
        """

        from .symbols import SymbolRead

        if not self.connected:
            return SymbolRead()
        reader = getattr(self.source, "symbol_read", None)
        if callable(reader):
            try:
                read = reader()
            except Exception:
                read = None
            if isinstance(read, SymbolRead):
                return read
        records = self.symbol_records()
        return SymbolRead(records=tuple(records), reported=len(records), examined=len(records))

    def symbol_records(self) -> Sequence[Mapping[str, Any]]:
        """What the connected source reports for each symbol, for verification.

        Falls back to the snapshot's names when a source cannot describe its
        symbols; a name on its own is not enough to verify anything, so those
        records stay unverified rather than being assumed to be a pair.
        """

        if not self.connected:
            return ()
        reader = getattr(self.source, "symbol_records", None)
        if reader is not None:
            try:
                return tuple(reader())
            except Exception:
                return ()
        return tuple(dict(item) for item in self.symbols())

    def view(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "connected": self.connected,
            "source_kind": getattr(self.source, "kind", "UNKNOWN"),
            "source_id": getattr(self.source, "source_id", ""),
            "source_label": getattr(self.source, "label", ""),
            "connected_at": self.connected_at,
            "disconnected_at": self.disconnected_at,
            "connect_count": self.connect_count,
            "error": self.last_error.audit_view() if self.last_error else None,
            "snapshot": dict(self.snapshot_data),
            "auto_reconnect": False,
            "auto_disconnect": False,
            "polling": False,
            "market_data": self.market_data_class(),
            #: This object holds a data terminal only; execution mode decides
            #: whether a strategy's order is simulated or routed elsewhere.
            "trading_capability": "none",
            "market_data_available": self.market_data_source() is not None,
        }

    def terminal_view(self) -> dict[str, Any]:
        """The terminal chooser and its state, read on demand.

        Kept off :meth:`view` because it reads the process table, and a page that
        renders on every request should be able to say so at the one place that
        shows the choice.  Nothing here connects.
        """

        # A read of the process table, never a connection.  It runs on every call
        # so a terminal the operator opens (or closes) after the page was loaded
        # is reflected without a restart -- and so the list this session and the
        # live adapter act on is the list as it is now.
        payload: dict[str, Any] = {}
        reader = getattr(self.source, "terminals", None)
        if callable(reader) and getattr(self.source, "kind", "") == "LIVE_TERMINAL":
            try:
                payload = dict(reader() or {})
            except Exception:
                payload = {}
        selected = dict(getattr(self.source, "selected_terminal", {}) or {})
        return {
            "terminals": payload,
            "selected": selected,
            # The chooser read above is the visible state.  Do not invoke the
            # execution binding here: that performs its own fresh process-table
            # read for the adapter worker and must not be duplicated by a page
            # render.
            "choice_bound": bool(selected),
        }


def session_from_settings(
    settings: MT5Settings,
    *,
    module: Any | None = None,
    simulate: bool = False,
    clock: Callable[[], datetime] | None = None,
    process_lister: Any = None,
    title_lookup: Any = None,
) -> ObservationSession:
    """Build the session the workstation uses.

    ``simulate=True`` is only passed by the launcher's explicit offline flag.
    """

    if simulate:
        source: ObservationSource = SimulatedObservationSource(clock=clock)
    else:
        source = MT5ObservationSource(
            settings=settings,
            module=module,
            clock=clock,
            process_lister=process_lister,
            title_lookup=title_lookup,
        )
    return ObservationSession(source=source, clock=clock)


def locked_session(
    reason: str = "no_settings_document",
    clock=None,
    *,
    detail: str = "",
    hint: str = "",
    label: str = "No usable local MT5 settings",
) -> ObservationSession:
    """A session that cannot connect because configuration is missing.

    Keeping this as a normal session -- rather than a special case in the view --
    means the Connect button is disabled for an explainable reason everywhere.
    ``detail`` and ``hint`` say why this particular document was refused; both
    are operator text and never contain a value from the document.
    """

    resolved_detail = detail or (
        "No MetaTrader 5 connection profile has been saved yet (mt5_settings.local.json)."
    )
    resolved_hint = hint or (
        "Open Setup, select a running terminal, and save the non-secret connection profile."
    )

    class _Unavailable:
        source_id = "unconfigured"
        kind = "UNCONFIGURED"

        @property
        def label(self) -> str:
            return label

        def connect(self) -> None:
            raise ConnectionRefused(reason, resolved_detail, resolved_hint)

        def disconnect(self) -> None:
            return None

        def snapshot(self) -> dict[str, Any]:
            return {"connected": False}

    return ObservationSession(source=_Unavailable(), clock=clock)


__all__ = [
    "CONNECTED",
    "CONNECTING",
    "ConnectionRefused",
    "DISCONNECTED",
    "ERROR",
    "MAX_SYMBOLS",
    "MAX_SYMBOL_READS",
    "MT5ObservationSource",
    "ObservationSession",
    "ObservationSource",
    "SIMULATED_ACCOUNT",
    "SIMULATED_SYMBOLS",
    "SimulatedObservationSource",
    "locked_session",
    "session_from_settings",
]
