"""Attach-only observation session for an already-running MetaTrader 5 terminal.

This module exposes terminal facts needed by Setup and the LIVE adapter. It has
no credential input, account-switch operation, local fill source or local fill
engine, or order-submission surface. A terminal connection occurs only after an
explicit operator action and always binds to the selected running process.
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
from ..config.mt5 import MT5Settings, mask_account_login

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


@dataclass(frozen=True)
class ExistingSessionIdentity:
    """Identity MT5 reported from one path-bound, attach-only read.

    The raw login exists only long enough for Setup to compare it with a pending
    confirmation or a saved expected profile.  Browser-facing code must use
    :meth:`view`, which carries the stable mask instead of the full identifier.
    """

    server: str
    account_login: int
    terminal_label: str
    selected_key: str

    def view(self) -> dict[str, Any]:
        return {
            "server": str(self.server or "not available"),
            "account": mask_account_login(self.account_login),
            "terminal": str(self.terminal_label or "selected terminal"),
            "selected": True,
        }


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
        """Return only stable operator guidance, never internal detail text."""

        result = {"reason": self.reason, "hint": self.hint}
        if self.diagnostic is not None:
            result["diagnostic"] = self.diagnostic.audit_view()
        return result


#: Reasons a Connect attempt can fail where the fix is in the terminal, not in
#: this app.  Each hint names the exact next step; none of them suggests
#: relaxing a check, and none echoes a value from the settings document.
CONNECT_HINTS: dict[str, str] = {
    "mt5_account_mismatch": (
        "MetaTrader 5 has a different account open than the one saved in the "
        "connection profile. Change to the intended account inside MetaTrader 5, "
        "then attach again. Setup will not accept a different account, overwrite "
        "the expected identity, or switch accounts."
    ),
    "mt5_server_mismatch": (
        "The terminal is connected to a different broker server than the one saved "
        "in the connection profile. Switch to an account on the intended server "
        "inside MetaTrader 5, then press Connect again. AXIOM will not overwrite "
        "the expected identity or switch accounts."
    ),
    "mt5_saved_identity_mismatch": (
        "The selected terminal reports a different server or account from the "
        "saved profile. Change the account inside MetaTrader 5, then attach again. "
        "AXIOM will not overwrite the expected identity or switch accounts."
    ),
    "mt5_attach_identity_changed": (
        "The selected terminal's reported identity changed before confirmation. "
        "AXIOM did not save a profile; attach again and confirm a fresh readback."
    ),
    "mt5_attach_identity_invalid": (
        "The selected terminal did not report a usable server and account identity. "
        "Resolve that inside MetaTrader 5, then attach again."
    ),
    "mt5_initialize_refused": (
        "MetaTrader 5 refused API initialization during the selected-terminal attach. "
        "Setup records only the API code and a sanitized diagnostic. The documented "
        "category is generic, not proof of a terminal title, path, account, or broker "
        "cause; finish the terminal's own startup/update state and make a new request."
    ),
    "mt5_terminal_selection_required": (
        "Choose one unique, already-running MetaTrader 5 terminal in Setup before "
        "connecting. AXIOM will not guess a process or launch a terminal."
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
        "yourself, select the account inside MetaTrader 5 if needed, refresh Setup, "
        "and attach again. AXIOM never starts a terminal for you."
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
        "Open it yourself, select it in Setup, then attach to its existing session; "
        "AXIOM never starts a terminal, signs in, or guesses its process."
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
    kind: str  # "LIVE_TERMINAL" for the attach-only product source
    label: str

    def connect(self) -> None: ...

    def disconnect(self) -> None: ...

    def snapshot(self) -> dict[str, Any]: ...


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
    #: or the operator clears it. ``None`` is deliberately not connectable.
    _selection: TerminalChoice | None = field(default=None, init=False, repr=False)
    _candidates: tuple[Any, ...] = field(default=(), init=False, repr=False)
    #: The last running-terminal read, kept for the page that renders it.
    terminals_payload: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    #: What the connected session reported about the selected terminal;
    #: separate from the process list above because one is a connection and the
    #: other is only local process evidence.
    observed_terminal: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    #: Sanitized identity from the attach-only Setup read. It has no full login,
    #: credential material, or connection capability; a confirmation must still
    #: reattach and revalidate before a profile can be written.
    attach_observation: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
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
                "Open Setup and the Strategy guided form to create a valid non-secret profile, then try again.",
            )
        selection, selection_error = self._selection_for_connect()
        if selection_error is not None:
            reason, detail = selection_error
            raise ConnectionRefused(
                reason, detail, CONNECT_HINTS.get(reason, DEFAULT_CONNECT_HINT)
            )
        if selection is None:
            # Defensive: _selection_for_connect is fail-closed, but preserve the
            # selected-process invariant if a future implementation changes it.
            raise ConnectionRefused(
                "mt5_terminal_selection_required",
                "no selected running terminal",
                CONNECT_HINTS["mt5_terminal_selection_required"],
            )
        settings = selection.settings_for(self.settings)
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
        self._terminal = terminal
        self._selection = selection

    def observe_existing_selected_identity(self) -> ExistingSessionIdentity:
        """Read the selected terminal's current identity without changing it.

        This is the first half of Setup's attach/confirm flow.  It is deliberately
        unavailable to normal Connect: a profile-bound connection still requires
        its exact saved server/account.  Here no profile exists yet, so the method
        performs a path-only attach, checks the selected process before and after
        each status read, returns only a masked browser view, and always releases
        the temporary API session.  It has no credential argument and never calls
        ``MT5.login``.
        """

        selection, selection_error = self._selection_for_connect()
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

        terminal: MT5Terminal | None = None
        try:
            terminal, first = MT5Terminal.attach_existing_session(
                terminal_path=selection.executable_path,
                module=module,
                timeout_ms=int(getattr(self.settings, "timeout_ms", 60_000) or 60_000),
                clock=self.clock,
                process_lister=self.process_lister,
            )
            problem = attach_path_problem(selection, first)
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

            # A second read after a fresh process-table proof catches an account
            # or server change during the attach itself.  The values are compared
            # internally only; no full account identifier reaches a view, log, or
            # error detail.
            final = terminal.status()
            problem = attach_path_problem(selection, final)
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
            if (
                int(getattr(first, "account_login", 0) or 0)
                != int(getattr(final, "account_login", 0) or 0)
                or str(getattr(first, "account_server", "") or "")
                != str(getattr(final, "account_server", "") or "")
            ):
                raise ConnectionRefused(
                    "mt5_attach_identity_changed",
                    "the terminal identity changed while AXIOM was reading it",
                    CONNECT_HINTS["mt5_attach_identity_changed"],
                )
            identity = ExistingSessionIdentity(
                server=str(getattr(final, "account_server", "") or ""),
                account_login=int(getattr(final, "account_login", 0) or 0),
                terminal_label=str(getattr(selection, "label", "") or "selected terminal"),
                selected_key=self.selected_terminal_key(),
            )
            self.attach_observation = identity.view()
            return identity
        except ConnectionRefused:
            raise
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
        except Exception as exc:
            raise ConnectionRefused(
                "mt5_attach_refused",
                "the attach identity read did not complete",
                "Check the selected already-running terminal and attach again.",
            ) from exc
        finally:
            if terminal is not None:
                terminal.disconnect()

    def _selection_binding_problem(self) -> tuple[str, str] | None:
        """Fresh selected-process evidence, never a stale in-memory assertion."""

        binding = self.selection_binding()
        if binding is None:
            return ("mt5_terminal_selection_required", "no selected running terminal")
        reason = str(binding.get("problem") or "")
        if not reason:
            return None
        return reason, str(binding.get("problem_detail") or "")

    def _selection_for_connect(self) -> tuple[TerminalChoice | None, tuple[str, str] | None]:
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
        return None, (
            "mt5_terminal_selection_required",
            "select one currently running terminal before attaching",
        )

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
                "Press Disconnect, then choose one currently running terminal.",
            )
        self._selection = None
        self.observed_terminal = {}
        self.terminals()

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
            "ambiguous_count": len(tuple(report["ambiguous_paths"])),
            "errors": [item.audit_view() for item in report["errors"]],
            "configured_path": bool(str(report["configured_path"] or "")),
            "selection_present": bool(self._selection is not None),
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
            return False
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
            #: Terminal ticks are available for read-only execution readiness.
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
                "path": "<local-terminal-path>" if status.path else "",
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
        """Attach explicitly, including the read-only saved-profile launch refresh.

        This never calls ``MT5.login`` or changes the terminal account.  The
        launch caller is the only implicit attach boundary; it stops before
        authorization, arming, worker start, or order submission.
        """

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

    def replace_source(self, source: ObservationSource) -> None:
        """Install a newly saved profile while no session is open.

        The source object is replaced in place rather than replacing the
        ``ObservationSession`` itself: read-only consumers retain their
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
        specs, and ticks. The object has no order surface at all, so a consumer
        can read the broker's market without gaining any ability
        to trade.  ``None`` means "not connected" or "this source has no
        terminal" -- both are reported as blockers, never worked around.
        """

        if not self.connected:
            return None
        candidate = getattr(self.source, "terminal", None)
        # A property that refuses when disconnected is a refusal, not a crash.
        return candidate if candidate is not None else None

    def market_data_class(self) -> str:
        """Report whether the selected terminal exposes its read-only tick surface."""

        return "TERMINAL_TICKS" if self.connected and self.market_data_source() is not None else "NONE"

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
            #: This object holds a data terminal only; it cannot submit orders.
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
    clock: Callable[[], datetime] | None = None,
    process_lister: Any = None,
    title_lookup: Any = None,
) -> ObservationSession:
    """Build an unconnected attach-only session for one saved local profile."""

    source: ObservationSource = MT5ObservationSource(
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
        "No MetaTrader 5 connection profile has been saved yet."
    )
    resolved_hint = hint or (
        "Open Setup, select a running terminal, and confirm its existing identity; then use the Strategy guided form."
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
    "ExistingSessionIdentity",
    "MAX_SYMBOLS",
    "MAX_SYMBOL_READS",
    "MT5ObservationSource",
    "ObservationSession",
    "ObservationSource",
    "locked_session",
    "session_from_settings",
]
