"""The workstation web app: stdlib ``http.server``, loopback only.

The surface is deliberately tiny:

``GET``
    Sixteen routes. Rendering never changes state and never runs a preflight that
    could change anything.  The current route map below is authoritative; the
    longer action lists in this docstring describe the original core surface,
    not a complete inventory of the panels added later.
``POST /actions/{...}``
    Every state-changing action is named in ``POST_ACTIONS`` and dispatched
    once, under the per-process nonce embedded in the page that offered the
    button.  An action's own sentence is shown once on the page it redirects
    to; a refusal is shown on the error page, with a link back to its form.
``POST /actions/{imports-refresh,ticks-convert,dataset-evaluate}``
    The data workflow: re-scan the import folder, convert one broker tick export
    into the canonical CSV, or evaluate the candidate grid on one canonical file.
    They read and write *local files and the research database only*: they never
    connect anywhere, never place an order, and never change the execution mode.
``POST /actions/{provider-setup-save}``
    Write ``provider_setup.local.json`` from values the operator typed plus the
    account facts the connected terminal reports. Validated by the same loader
    the runner uses, so a saved file is one the runner accepts. It never reads or
    writes ``mt5_settings.local.json`` and refuses any credential field.
``POST /actions/{mode-paper,mode-live}``
    The execution-mode switch, and the whole of it. Both modes are always on
    offer. ``mode-paper`` is immediate and unconditional. ``mode-live`` requires
    the typed confirmation phrase and the signature of the account connected
    right now -- and it sends no order, connects nothing, and arms nothing.
    Changing modes is not a trade, and nothing a preflight reports can take the
    switch away; those checks refuse orders, with their reasons, further down.

Anything else is a 405/404. There is no JSON API, no generic order endpoint,
and no background timer. The one `switch-configured-account` form lives beside
the selected-terminal control in Setup: it takes only a fixed confirmation
phrase, never account fields or a password, and can use only the account already
declared in local settings. It refuses active workers, broker exposure, recovery
uncertainty, and selected-process ambiguity; its outcome is accepted only after
selected-terminal account readback. The LIVE arming actions exist only on the
/live route and are guarded by the live workflow and the exact typed-intent
bridge; they are not reachable from any paper page. A request renders the
current state and then the process waits. Nothing polls or reconnects.

Credentials never enter this process: the server has no field for a password,
refuses form posts that carry one, and the dedicated guarded switch reads a
configured target credential only from the operating-system vault after its
no-order checks pass. It never returns, logs, or displays that value.
"""

from __future__ import annotations

import secrets
import sys
import threading
from dataclasses import dataclass, field
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, urlparse

from app.audit.log import sanitize_audit_value

from .context import PaperSnapshot, PageContext, build_context, read_paper_snapshot
from .mode import (
    REASON_SESSION_ENDED,
    ExecutionModeController,
    build_controller,
    default_mode_view,
)
from axiom_forex.paper_runner.accounting import write_capital
from axiom_forex.paper_runner.live_workflow import ACCOUNT_SWITCH_CONFIRMATION_PHRASE

from .paper_account import paper_root, read_paper_account
from .preflight import LivePreflight, StrategyBinding, facts_from
from .setup import SetupWizard
from .symbols import build_catalogue
from .ui import render_message, render_page

#: Paths that render a page. Everything else is refused.
GET_ROUTES: dict[str, tuple[str, str]] = {
    # The guided start page is the home page: five steps from a cold start to a
    # PAPER session.  The classic overview stays reachable at /overview.
    "/": ("start", "Start paper trading"),
    "/overview": ("overview", "Overview"),
    "/setup": ("setup", "Setup"),
    "/account": ("account", "Account & symbols"),
    "/positions": ("positions", "Paper positions"),
    # The paper performance page: the configured local simulated capital, the
    # ledger's own P&L, an equity curve and the complete trade history.  Paper
    # figures only -- the broker account's balance is never read into it.
    "/performance": ("performance", "Paper performance"),
    "/data": ("data", "Data & evaluation"),
    "/quick-setup": ("quick-setup", "Quick setup"),
    "/provider-setup": ("provider-setup", "Broker terms (advanced)"),
    "/live": ("live", "Live execution"),
    "/kronos": ("kronos", "Kronos forecast"),
    # The PAPER command center: evaluate, select, follow and monitor locally
    # simulated fills.  Its LIVE handoff section is visually and structurally
    # separate and only starts/stops the session /live already wired; every
    # review, approval and arming decision stays on /live.
    "/autopilot": ("autopilot", "Autopilot"),
    "/strategies": ("strategies", "Strategy library"),
    "/activity": ("activity", "Activity"),
    "/health": ("health", "System health"),
    "/mode": ("mode", "Trading mode"),
}

#: The complete set of state-changing actions, and the whole of it.
#:
#: Grouped by what they touch:
#:   * ``connect`` / ``disconnect`` -- the session, on an explicit click only;
#:   * ``acknowledge-sign-in``     -- a local note that the operator signed in
#:     inside MetaTrader 5; it contacts nothing;
#:   * ``confirm`` / ``unconfirm`` -- the local record that a real account and
#:     symbol set were reviewed;
#:   * ``symbols``                -- which symbols to observe;
#:   * ``mode-paper`` / ``mode-live`` -- the execution mode: simulate fills
#:     locally, or route an approved order to the live execution path;
#:   * ``runner-start`` / ``runner-stop`` -- the paper strategy runner's own
#:     loop.  They start and stop *simulated* cycles; they cannot place an
#:     order, cannot arm anything, and refuse to run outside paper mode.
#:   * ``imports-refresh`` / ``ticks-convert`` / ``dataset-evaluate`` -- the
#:     data workflow.  They touch local files and the research database, and
#:     nothing else: no connection, no order, no arming, no mode change.
#:   * ``live-stop-settings`` -- write one per-symbol broker-side stop distance
#:     into the local MT5 settings document, judged against the connected
#:     terminal's own symbol record first.  It writes no plan and sends nothing.
#:   * ``live-arm`` / ``live-disarm`` / ``live-start`` / ``live-stop`` -- the
#:     live execution workflow.  Arming writes the operator's plan and arms the
#:     broker adapter (it sends nothing); starting begins the strategy loop;
#:     stopping ends it and disarms.  None of them connects, signs in, changes
#:     the mode, or picks a strategy, symbol, size, or limit.
#:
#: A generic account-switch surface remains absent by construction. The one
#: exception is ``switch-configured-account`` below: it has no account or
#: credential fields, targets only the configured account through the selected
#: terminal, and is pinned by dedicated fake-MT5 safety coverage. Note what the
#: mode actions do *not* do: they never connect, never arm, never submit, and
#: never touch the account. Switching modes cannot place an order.
POST_ACTIONS: frozenset[str] = frozenset(
    {
        "connect",
        "disconnect",
        # Choosing which already-running MT5 terminal to attach to. It records the
        # choice and connects nothing; Connect is still the only thing that opens
        # a session, and the choice is refused while one is open.
        "select-terminal",
        "clear-terminal",
        # The only explicit account-switch route. It accepts no account fields
        # or credentials; its target is the configured account and it is bound
        # to the selected existing terminal.
        "switch-configured-account",
        "acknowledge-sign-in",
        "confirm",
        "unconfirm",
        "symbols",
        "mode-paper",
        "mode-live",
        "runner-start",
        "runner-stop",
        "imports-refresh",
        "ticks-convert",
        "dataset-evaluate",
        # The guided provider setup. It writes one local, Git-ignored document
        # (provider_setup.local.json) and never reads or touches the MT5 settings.
        "provider-setup-save",
        # The short setup and the one-year research path. These read the terminal
        # (read-only), write one local settings file and one local history folder,
        # and run a sweep on a worker thread. None of them connects, changes a
        # mode, arms, sizes, or sends anything.
        "quick-setup-save",
        "research-fetch",
        "research-run",
        "research-cancel",
        # Kronos, the optional forecasting component. These actions change what a
        # forecast looks like, and nothing else: no order, no risk limit, no mode.
        "kronos-save",
        "kronos-load",
        "kronos-stop",
        "kronos-forecast",
        "kronos-schedule-start",
        "kronos-schedule-stop",
        "kronos-preset-save",
        "kronos-preset-load",
        "kronos-reconcile",
        "kronos-benchmark",
        "kronos-inspect-weights",
        # The explicit install: a check of the official sources (metadata only), the
        # download the operator asked for, its cancellation, and its cleanup. None
        # of these connects to a broker, changes a mode, arms, or sends anything.
        "kronos-install-check",
        "kronos-install",
        "kronos-install-cancel",
        "kronos-install-cleanup",
        # The strategy library. Screening records attempts (including failures);
        # selecting records the operator's own choice. Neither sizes, arms, or
        # trades, and selecting cannot override a rejection.
        "strategy-screen",
        "strategy-evaluate",
        "strategy-select",
        "strategy-deselect",
        "strategy-monitor",
        # The catalog: one evaluation on the terminal's own bars, then the
        # live-market paper test. Paper fills only; no order surface is reachable
        # from any of these four actions.
        "catalog-evaluate",
        "catalog-paper-start",
        "catalog-paper-stop",
        "catalog-paper-flat",
        # The recovery close, added after a stored book could not be resumed.  It
        # writes simulated paper fills only: it cannot arm, cannot send, cannot
        # close a broker position, and cannot change the execution mode.
        "catalog-paper-close-all",
        # The autopilot: one start and one stop for the whole paper workflow, plus
        # an explicit flatten of the simulated book and the optional forecast
        # switch.  Starting evaluates and selects on the terminal's own history and
        # then follows the selection as a *paper* test; it cannot arm, cannot send,
        # and cannot change the execution mode.  Flatten closes simulated positions
        # only, and only when the operator asks: stopping never closes anything.
        "autopilot-start",
        "autopilot-stop",
        "autopilot-flat",
        "autopilot-kronos",
        "scalper-paper-start",
        "scalper-paper-observe",
        "scalper-paper-stop",
        "scalper-paper-select-symbol",
        "scalper-paper-acknowledge-recovery",
        # The bridge from the selection to the live workflow: a start and a stop for
        # the session /live already wired.  Starting it runs the same path /live
        # starts -- same arming, same gate, same risk limits, same account check,
        # same unresolved-order lockout -- and refuses, naming the reason, when any
        # prerequisite is missing.  It cannot arm, cannot widen a limit, and cannot
        # send an order itself.
        "autopilot-live-start",
        "autopilot-live-stop",
        # The live workflow: plan, review, arm, start, stop.
        "live-arm",
        "live-disarm",
        "live-start",
        "live-stop",
        "live-stop-settings",
        # The guarded AX-SCALPER typed-intent bridge on /live. Registration and
        # each later decision are separate, exact-plan actions. Submission calls
        # the same live leg once and never retries an ambiguous request.
        "scalper-live-register",
        "scalper-live-review",
        "scalper-live-approve",
        "scalper-live-arm",
        "scalper-live-submit",
        "scalper-live-reconcile",
        # Continuous AX-SCALPER REAL-account lifecycle. Each command is explicit,
        # account-bound, and dispatches only to the existing guarded LiveLeg.
        "ax-scalper-live-arm",
        "ax-scalper-live-start",
        "ax-scalper-live-stop",
        "ax-scalper-live-reconcile",
        "ax-scalper-live-reconcile-close",
        # The one-shot DEMO execution test: one real order to an account MT5
        # itself reports as DEMO, built from the broker's current terms, through
        # the same guarded live leg every strategy order uses.  It is not a
        # strategy and cannot close anything; it disarms after the outcome and
        # never re-sends a request it cannot explain.
        "demo-test-submit",
        "demo-test-reconcile",
        "catalog-audit",
        # The paper starting capital: one local, Git-ignored document holding the
        # amount and currency the operator typed.  It is the basis of the paper
        # P&L percentages and of nothing else: it is not a broker balance, it is
        # never read from an account, and it cannot size, arm or send anything.
        "paper-capital",
    }
)

#: A redirected action still carries its own success or refusal sentence.  These
#: are the exact operator-facing refusal markers the dispatcher emits; a plain
#: "Done." is never invented and an unknown tone is never guessed from a colour.
_FEEDBACK_REFUSAL_MARKERS = (
    "could not",
    "did not",
    "was not",
    "was refused",
    "refused",
    "not saved",
    "not confirmed",
    "nothing was",
    "no terminal",
    "no live",
    "no paper",
    "no guarded",
    "cannot",
    "unavailable",
    "stale",
    "invalid",
)
_FEEDBACK_TITLES = {
    "ok": "Action complete",
    "warn": "Action refused",
    "error": "Action failed",
}


def _feedback_tone(status: int, message: str) -> str:
    """Classify one action's own sentence, never the state of another panel."""

    if int(status) >= 400:
        return "error"
    lowered = str(message).lower()
    return "warn" if any(marker in lowered for marker in _FEEDBACK_REFUSAL_MARKERS) else "ok"


#: Field names that would mean a credential is being handed to us. Their mere
#: presence rejects the request; nothing is read, echoed, or logged.
CREDENTIAL_FIELDS: frozenset[str] = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "pass",
        "login",
        "account_login",
        "investor_password",
        "token",
        "access_token",
        "market_access_token",
        "api_key",
        "secret",
    }
)

MAX_BODY_BYTES = 64 * 1024

#: Operator-readable reasons a confirmation can be refused.
CONFIRM_REFUSALS = {
    "confirm_requires_live_terminal": (
        "Not confirmed: only a real terminal account can be confirmed. "
        "A simulator preview never can."
    ),
    "confirm_requires_observed_account": "Not confirmed: no account has been observed yet.",
    "confirm_requires_selected_symbols": "Not confirmed: choose at least one symbol first.",
}

CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src 'none'; "
    "script-src 'none'; connect-src 'none'; form-action 'self'; "
    "base-uri 'none'; frame-ancestors 'self'"
)


def csp_header(allow_framing: bool = False) -> str:
    """The policy for a response.

    ``allow_framing`` exists only for a simulated session shown inside a preview
    pane; a session attached to a real terminal is never framable.
    """

    if not allow_framing:
        return CSP
    return CSP.replace("frame-ancestors 'self'", "frame-ancestors *")


def _name_list(names: "tuple[str, ...]") -> str:
    """Name a few rejected symbols back to the operator, without a wall of text."""

    shown = ", ".join(names[:10])
    if len(names) <= 10:
        return shown
    return f"{shown} and {len(names) - 10} more"


@dataclass
class WorkstationApp:
    """Wires a wizard and a paper platform to the pages and actions."""

    wizard: SetupWizard
    platform: Any = None
    version: str = "0.1.0"
    nonce: str = field(default_factory=lambda: secrets.token_urlsafe(18))
    on_event: Callable[[str], None] | None = None
    #: One request at a time: the session object is not thread-safe, and a
    #: serialized UI also means two tabs cannot race on a connect.
    lock: threading.Lock = field(default_factory=threading.Lock)
    #: Only a simulated session may be embedded in a preview pane.
    allow_framing: bool = False
    #: Paper snapshot read once on this thread.  The paper platform's SQLite
    #: handles are thread-affine, and this interface never writes to it, so one
    #: read at construction is both correct and enough.
    paper: PaperSnapshot | None = None
    #: The execution mode.  Created with no local documents when the caller did
    #: not supply one, so a bare app still shows an honest PAPER state.
    mode: ExecutionModeController | None = None
    #: The live preflight.  Recomputed on every page load from facts that are
    #: already on this thread; it contacts nothing.
    preflight: LivePreflight | None = None
    #: The settings document's own facts (terminal path, server, mode).  When the
    #: caller passes none, the session's source is asked -- the same object the
    #: Connect button would use.
    settings: Any = None
    settings_reason: str = ""
    #: Where execution_mode.local.json lives.  ``None`` keeps the choice in
    #: memory only; the launcher always passes its settings directory.
    mode_path: Any = None
    #: A strategy this deployment attaches to the live path, if any.  AXIOM never
    #: invents one, so the default is ``None``.
    strategy: StrategyBinding | None = None
    #: An audit sink for mode changes (a durable log, when one is available).
    audit_sink: Any = None
    #: The last live-arm result, for the page's notice block.
    live_result: dict[str, Any] = field(default_factory=dict)

    #: The live execution workflow (plan, review, arming, session), if this
    #: deployment was started with the trading adapter.  ``None`` means this
    #: workstation can never send a real order.
    live: Any = None

    #: The paper strategy runner's host, if this deployment has one.  It owns its
    #: own thread and its own paper stack; the UI only sends it start/stop and
    #: reads its state.  ``None`` means no runner is configured -- which is the
    #: default, and leaves every other page exactly as it was.
    runner: Any = None
    #: The curated strategy library. ``None`` means this deployment has no
    #: library page data, which is a state the page states plainly. It holds no
    #: live or risk surface.
    strategies: Any = None
    #: The last library action's result, shown once on the next render.
    strategies_result: dict[str, Any] = field(default_factory=dict)

    #: The short setup, the stored history and the one-year sweep. ``None`` means
    #: this process has no research panel, and the page says so plainly. It holds
    #: no live, risk, or order surface.
    research: Any = None
    #: The last research action's result, shown once on the next render.
    research_result: dict[str, Any] = field(default_factory=dict)

    #: The large strategy catalog, its evaluation, and the live-market paper test.
    #: ``None`` means this process has no catalog panel and the page says so. It is
    #: handed a read-only terminal and a bar provider; it cannot connect, arm, size
    #: or send anything.
    catalog: Any = None
    #: The last catalog action's result, shown once on the next render.
    catalog_result: dict[str, Any] = field(default_factory=dict)
    #: The last full-catalog audit this process produced, if any.  It is a report
    #: of the stored evaluation: reading it evaluates nothing and promotes nothing.
    catalog_audit: dict[str, Any] = field(default_factory=dict)

    #: The autopilot: evaluate, select, then follow the selection as a paper test.
    #: ``None`` means this process has no autopilot and the page says so. It holds
    #: the catalog panel and no adapter: it cannot arm, size, or send anything, and
    #: its only execution object is the paper test's local ledger.
    autopilot: Any = None
    #: Separate AX-SCALPER PAPER controller. It receives only the workstation's
    #: observation session and owns no LIVE execution object.
    scalper_paper: Any = None
    #: Last AX-SCALPER action result for the Autopilot notice.
    scalper_paper_result: dict[str, Any] = field(default_factory=dict)
    #: Last guarded AX-SCALPER LIVE bridge result, shown once on /live.
    scalper_live_result: dict[str, Any] = field(default_factory=dict)
    #: The last autopilot action's result, shown once on the next render.
    autopilot_result: dict[str, Any] = field(default_factory=dict)

    #: The bridge from the selection to the live workflow.  It owns no adapter, no
    #: router and no plan: it calls the live workflow built for /live, whose own
    #: refusals decide whether a session may start.  ``None`` means this process
    #: cannot start a live session from here, and the card says so.
    autopilot_live: Any = None
    #: The last live-bridge action's result, shown once on the next render.
    autopilot_live_result: dict[str, Any] = field(default_factory=dict)
    #: The last demo-execution-test answer, consumed by the next /live render.
    demo_test_result: dict[str, Any] = field(default_factory=dict)
    #: One-shot, path-scoped outcome of the last POST.  It is consumed by the
    #: GET that the POST redirected to, and by no other render.  Keeping this in
    #: the app (rather than in a cookie, query string or client storage) keeps
    #: the strict no-script, no-storage design intact.
    action_feedback: dict[str, Any] = field(default_factory=dict)

    #: The optional Kronos forecasting panel. ``None`` means this deployment has
    #: no forecasting component, which is the default and leaves every other page
    #: exactly as it was. It can never reach the live or risk objects.
    kronos: Any = None
    #: The last Kronos action's result, shown once on the next render.
    kronos_result: dict[str, Any] = field(default_factory=dict)

    #: Where the operator drops broker exports and canonical CSVs.  The data page
    #: lists *names* in this folder and never accepts a path from a form.
    import_dir: Any = None
    #: The research database the runner reads its evidence from.  ``None`` means
    #: this process has no durable research store, so evaluation is unavailable
    #: rather than silently writing somewhere else.
    research_db_path: str = ""
    #: Builds a fresh evaluation platform (same terms as the paper lane) on
    #: demand.  ``None`` means this process cannot evaluate -- the page says so.
    evaluation_platform_builder: Any = None
    #: The last data action's own result, shown on the next render.  Kept in
    #: memory only; a restart forgets it, and the files are the record.
    data_result: dict[str, Any] = field(default_factory=dict)
    #: The provider setup document the runner was pointed at, if any.  Empty
    #: means "not configured", which is a blocker the page states plainly.
    provider_setup_path: str = ""
    #: Where the runner's prices come from: "terminal" or "replay".  A replay
    #: build is a labelled offline walk, not a live lane, and says so.
    runner_source: str = ""
    #: The project root: where ``provider_setup.local.json`` is written.  It is
    #: deliberately the same folder the launcher and the updater use.
    project_root: str = ""
    #: The clock the paper account is read against.  ``None`` means "the real one",
    #: which is what a running workstation uses; a test pins it so that quote ages
    #: are judged against a fixed instant instead of the day the test runs.
    clock: Any = None

    def __post_init__(self) -> None:
        if self.paper is None and self.platform is not None:
            self.paper = read_paper_snapshot(self.platform)
        if self.settings is None:
            self.settings = getattr(getattr(self.wizard.session, "source", None), "settings", None)
        if self.mode is None:
            self.mode = build_controller(settings_path=self.mode_path, sink=self.audit_sink)
        if self.preflight is None:
            self.preflight = LivePreflight(provider=self.preflight_facts)

    # -- rendering ---------------------------------------------------------
    def page(self, path: str, query: Mapping[str, Any] | None = None) -> tuple[int, str]:
        route = GET_ROUTES.get(path)
        if route is None:
            ctx = self._context("overview", "Not found")
            return HTTPStatus.NOT_FOUND, render_page(ctx)
        page, title = route
        with self.lock:
            # One click, one outcome: the notice is consumed only by the route
            # the action redirected to, then forgotten.  A later refresh cannot
            # repeat a stale success or refusal.
            feedback: dict[str, Any] = {}
            if self.action_feedback and self.action_feedback.get("path") == path:
                feedback = dict(self.action_feedback)
                self.action_feedback = {}
            # The route, not the page key: the Refresh control has to return to
            # the page the operator is on, and "/" + "start" is not a page.
            ctx = self._context(
                page, title, query=query, path=path, feedback=feedback
            )
            html = render_page(ctx)
        return HTTPStatus.OK, html

    def preflight_facts(self):
        """The facts the live preflight is allowed to see, gathered read-only."""

        return facts_from(
            settings=self.settings,
            settings_reason=self.settings_reason,
            environment=getattr(self.wizard, "environment", None),
            session=self.wizard.session.view(),
            confirmed=bool(self.wizard.choices.confirmed),
            selected_symbols=self.wizard.choices.selected_symbols,
            strategy=self.strategy,
        )

    def preflight_view(self) -> dict[str, Any]:
        if self.preflight is None:
            return {"ready": False, "blockers": [], "order_requirements": []}
        return self.preflight.view()

    def mode_view(self, blockers: Any = None) -> dict[str, Any]:
        if self.mode is None:
            return default_mode_view()
        if blockers is None:
            blockers = self.preflight_view().get("blockers", ())
        return self.mode.view(blockers=blockers)

    def runner_view(self, data: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Read the runner's state.  Never raises, never touches its objects."""

        if self.runner is None:
            return {}
        try:
            view = self.runner.view()
        except Exception as exc:
            return {"available": False, "error": type(exc).__name__}
        if not isinstance(view, dict):
            return {"available": False, "error": "runner_view_not_a_mapping"}
        view.setdefault("available", True)
        # What the runner still needs before it can start, in the operator's
        # words.  Merged here so every page that shows the runner card shows the
        # same list, and so a blocked build never degrades into an exception.
        try:
            view["setup_blockers"] = self.runner_setup_blockers(view, data)
        except Exception as exc:  # a read model never raises
            view["setup_blockers"] = [
                {
                    "reason": "runner_status_unreadable",
                    "message": "The runner's setup state could not be read "
                    f"({type(exc).__name__}).",
                    "hint": "Reload the page. Nothing was started or changed.",
                }
            ]
        return sanitize_audit_value(view)

    def runner_setup_blockers(
        self,
        view: Mapping[str, Any],
        data: Mapping[str, Any] | None = None,
    ) -> list[dict[str, str]]:
        """Everything standing between this runner and its first simulated fill.

        Ordered by what the operator must do first.  Each entry is a stable code
        plus human wording; none of them is exception text, and none of them
        changes any state.
        """

        blockers: list[dict[str, str]] = []
        session = getattr(self.wizard, "session", None)
        connected = bool(getattr(session, "connected", False))
        if not connected:
            blockers.append(
                {
                    "reason": "terminal_not_connected",
                    "message": (
                        "No terminal session is open, so there are no symbols, no "
                        "specs, and no ticks to run the strategy on."
                    ),
                    "hint": "Press Connect on the Setup page, then start the runner.",
                }
            )
        if self.runner_source == "terminal":
            if not self.provider_setup_path:
                blockers.append(
                    {
                        "reason": "provider_setup_missing",
                        "message": (
                            "The runner was started without a provider setup document, so "
                            "it has no broker symbol, costs, swap, or risk limits to use."
                        ),
                        "hint": (
                            "Open Provider setup to create provider_setup.local.json, then "
                            "start with --paper-runner --paper-runner-provider-setup <file>."
                        ),
                    }
                )
            else:
                from pathlib import Path as _Path

                configured = _Path(self.provider_setup_path)
                if not configured.is_absolute():
                    configured = self.project_root_path() / configured
                if not configured.exists():
                    blockers.append(
                        {
                            "reason": "provider_setup_file_missing",
                            "message": (
                                "The runner is pointed at "
                                f"{_Path(self.provider_setup_path).name}, and that file "
                                "does not exist yet."
                            ),
                            "hint": (
                                "Open Provider setup in this browser: it writes the file "
                                "from your broker terms plus the account facts your "
                                "terminal reports."
                            ),
                        }
                    )
        if data is None:
            try:
                data = self.data_view()
            except Exception:
                data = {}
        dataset_files = list(data.get("dataset_files") or ())
        if not dataset_files:
            blockers.append(
                {
                    "reason": "no_imported_history",
                    "message": (
                        "No evaluable dataset is in the import folder, so no candidate "
                        "could have been evaluated on your own broker history."
                    ),
                    "hint": (
                        "Export ticks from MetaTrader 5, then use Data & evaluation to "
                        "convert and evaluate them."
                    ),
                }
            )
        evidence = dict(data.get("evidence") or {})
        rows = list(evidence.get("rows") or ())
        selected = [row for row in rows if row.get("selected")]
        if rows and not selected:
            blockers.append(
                {
                    "reason": "strategy_not_evaluated",
                    "message": (
                        "No candidate has passed the predeclared criteria on your own "
                        "data, so there is no approved strategy to run."
                    ),
                    "hint": (
                        "Read the blocking criterion on Data & evaluation. The runner "
                        "will not be retuned onto a candidate that failed."
                    ),
                }
            )
        elif not rows:
            blockers.append(
                {
                    "reason": "strategy_not_evaluated",
                    "message": (
                        "No evaluation evidence is recorded yet, so no candidate has "
                        "been approved for paper trading."
                    ),
                    "hint": "Evaluate a candidate on Data & evaluation first.",
                }
            )
        # Whatever the host itself refused, first: it is the most specific.
        for item in view.get("blockers") or ():
            if isinstance(item, Mapping):
                blockers.insert(
                    0,
                    {
                        "reason": str(item.get("reason", "")),
                        "message": str(item.get("message", "")),
                        "hint": str(item.get("hint", "")),
                    },
                )
        return blockers

    def live_view(self) -> dict[str, Any]:
        """The live page's whole model.  Reads only, never sends."""

        autonomous = self.scalper_autonomous_view()

        # The last arm result used to be written but never read.  It is consumed
        # here so /live has exactly one source for "what did arming decide".
        last_arm = dict(self.live_result)
        self.live_result = {}
        if self.live is None:
            result = dict(self.scalper_live_result)
            self.scalper_live_result = {}
            return {
                "continuous": self.autopilot_live_view(),
                "last_arm": last_arm,
                "configured": False,
                "armed": False,
                "next_signal_sends_real_order": False,
                "blockers": [],
                "candidates": [],
                "symbols": [],
                "plan": {"present": False},
                "account": {},
                "positions": [],
                "confirmation_phrase": "",
                "review": {},
                "scalper_live": {"available": False, "submission_available": False,
                                 "one_shot_submission_available": False, "result": result},
                "scalper_autonomous": autonomous,
            }
        try:
            view = dict(self.live.view())
            view["last_arm"] = last_arm
            scalper_live = dict(view.get("scalper_live") or {})
            if self.scalper_live_result:
                scalper_live["result"] = dict(self.scalper_live_result)
                self.scalper_live_result = {}
            view["scalper_live"] = scalper_live
            view["scalper_autonomous"] = autonomous
            # The continuous guarded session is the live workflow's own bridge:
            # its status is read here, on the page an operator looks for it, and
            # it is the same object /autopilot used to host.  Reading it starts
            # nothing.
            view["continuous"] = self.autopilot_live_view()
            return view
        except Exception as exc:
            return {
                "continuous": self.autopilot_live_view(),
                "configured": True,
                "armed": False,
                "last_arm": last_arm,
                "next_signal_sends_real_order": False,
                "blockers": [
                    {
                        "reason": "live_view_unreadable",
                        "message": f"The live view could not be read ({type(exc).__name__}).",
                        "hint": "Nothing is armed if this panel cannot be read.",
                    }
                ],
                "candidates": [],
                "symbols": [],
                "plan": {"present": False},
                "account": {},
                "positions": [],
                "scalper_live": {"available": False, "submission_available": False,
                                 "one_shot_submission_available": False},
                "scalper_autonomous": autonomous,
            }

    def scalper_autonomous_view(self) -> dict[str, Any]:
        controller = getattr(self.live, "scalper_autonomous", None) if self.live is not None else None
        if controller is None:
            return {"available": False, "state": "UNAVAILABLE",
                    "reason": "real_only_scalper_runner_unavailable",
                    "blockers": [{"reason": "real_only_scalper_runner_unavailable",
                                  "message": "No REAL-only AX-SCALPER runner is wired here.",
                                  "hint": "Launch the workstation with the explicit MT5/provider setup."}]}
        try:
            return dict(controller.view() or {})
        except Exception as exc:
            return {"available": True, "state": "UNAVAILABLE",
                    "reason": "live_scalper_view_unreadable",
                    "blockers": [{"reason": "live_scalper_view_unreadable",
                                  "message": f"The autonomous LIVE status could not be read ({type(exc).__name__}).",
                                  "hint": "Do not arm or start while this status is unavailable."}]}

    def connected_account_fingerprint(self) -> str:
        """The account signature of the account in front of the operator right now.

        The live adapter is the authority when it is wired in, because it is the
        object that would trade; otherwise the redacted observation snapshot
        answers.  Both are fingerprints, never logins, and neither is a secret.
        """

        live = self.live
        getter = getattr(live, "confirmed_account_fingerprint", None)
        if callable(getter):
            try:
                fingerprint = str(getter() or "")
            except Exception:
                fingerprint = ""
            if fingerprint:
                return fingerprint
        try:
            snapshot = dict(self.wizard.session.view().get("snapshot") or {})
        except Exception:
            return ""
        return str((snapshot.get("account") or {}).get("fingerprint") or "")

    def live_summary(self) -> dict[str, Any]:
        """The one fact every page may show: would the next signal send an order?"""

        if self.live is None:
            return {
                "present": False,
                "armed": False,
                "next_signal_sends_real_order": False,
                "sentence": (
                    "No live trading adapter is wired into this workstation, so no "
                    "signal can send an order."
                ),
            }
        try:
            summary = dict(self.live.summary())
        except Exception:
            return {
                "present": True,
                "armed": False,
                "next_signal_sends_real_order": False,
                "sentence": "The live state could not be read; nothing is assumed armed.",
            }
        return summary

    def paper_account(self) -> dict[str, Any]:
        """The one paper-account view, built from the durable ledger.

        Every page that shows an order count, an open position or a P&L figure
        renders this dictionary.  Building it once per render is what makes the
        dashboard, the positions page and the performance page agree.
        """

        now = self.clock() if callable(self.clock) else None
        return read_paper_account(self, now=now)

    def terminal_choice_view(self) -> dict[str, Any]:
        """Every running MT5 terminal, for the chooser. A read; connects nothing.

        An empty panel means this session cannot offer a choice (the simulator,
        or a locked session with no settings): the page then simply omits the
        control instead of describing a choice nobody can make.
        """

        session = self.wizard.session
        reader = getattr(session, "terminal_view", None)
        kind = str(getattr(getattr(session, "source", None), "kind", "") or "")
        if not callable(reader) or kind != "LIVE_TERMINAL":
            return {}
        try:
            view = dict(reader() or {})
        except Exception as exc:
            return {"errors": [{"reason": "terminal_probe_failed", "detail": type(exc).__name__}]}
        terminals = dict(view.get("terminals") or {})
        candidates = tuple(terminals.get("candidates") or ())
        if not candidates and not terminals.get("errors"):
            return {}
        view["candidates"] = candidates
        view["selected_key"] = str(terminals.get("selected_key") or "")
        view["errors"] = tuple(terminals.get("errors") or ())
        # This is a fixed confirmation phrase, not an account identifier or a
        # credential. The switch endpoint has no target-account form fields.
        view["switch_confirmation_phrase"] = ACCOUNT_SWITCH_CONFIRMATION_PHRASE
        return view

    def _context(
        self,
        page: str,
        title: str,
        notice: str = "",
        query: Mapping[str, Any] | None = None,
        path: str = "",
        feedback: Mapping[str, Any] | None = None,
    ) -> PageContext:
        # One preflight per page render: it is read-only, and running it twice
        # would let two panels disagree about the same facts.
        preflight = self.preflight_view()
        # One read of the import folder per render: the runner card and the data
        # page must never disagree about which files exist.
        data = self.data_view()
        # One read of the paper ledger per render, for the same reason: two cards
        # may not count the same fills differently.
        account = self.paper_account()
        return build_context(
            platform=self.platform,
            paper=self.paper,
            wizard=self.wizard,
            page=page,
            title=title,
            action_nonce=self.nonce,
            notice=notice,
            execution_mode=self.mode_view(blockers=preflight.get("blockers", ())),
            preflight=preflight,
            runner=self.runner_view(data=data),
            path=path,
            feedback=feedback,
            extra={
                # The paper account, on every page: orders, fills, open positions,
                # P&L, freshness and integrity all come from this one reading.
                "account": account,
                # The page's own query string, so a long list can be paged with a
                # plain link.  It is read, never written, and every value used
                # from it is clamped by the view that reads it.
                "query": {
                    str(key): [str(item) for item in values]
                    for key, values in (query or {}).items()
                },
                "data": data,
                "provider_setup": (
                    self.provider_setup_view() if page == "provider-setup" else {}
                ),
                # The running-terminal chooser, read (never connected) only by the
                # page that offers it.
                "terminal_choice": (
                    self.terminal_choice_view() if page == "setup" else {}
                ),
                # The mode page shows the broker positions that stay open when LIVE
                # is switched off, so it reads the same read-only view.
                "live": self.live_view() if page in {"live", "mode"} else {},
                # The one-shot DEMO execution test, on the LIVE page only: it is
                # an execution smoke test with no paper counterpart.
                "demo_test": self.demo_test_view() if page == "live" else {},
                "kronos": self.kronos_view() if page == "kronos" else {},
                "strategies": (
                    self.strategies_view(query=query) if page == "strategies" else {}
                ),
                # Whether this process owns a strategy library at all, on every
                # page.  Quick setup points the operator at /strategies when the
                # runner has no selection, and that advice is only good if the
                # library page can answer; one boolean is enough to know.
                "strategies_available": self.strategies is not None,
                "research": self.research_view() if page == "quick-setup" else {},
                "catalog": (
                    self.catalog_view() if page in {"quick-setup", "start"} else {}
                ),
                # The autopilot page: one start/stop for the paper workflow, the
                # reason for every candidate, and the LIVE handoff with its
                # blockers.  Reading it starts nothing.
                "autopilot": self.autopilot_view() if page == "autopilot" else {},
                # Just the state, on every page: the topbar shows whether the
                # paper loop is following a selection, from memory, without
                # reading the book again and without starting anything.
                "autopilot_state": self.autopilot_summary(),
                # The guided page's step 3: the terminal's own bars, read once and
                # cached by the panel.  Nothing is written and nothing is stored.
                "data_check": self.data_check_view() if page == "start" else {},
                "live_summary": self.live_summary(),
            },
        )

    def kronos_view(self) -> dict[str, Any]:
        """The forecasting panel's own view, or an honest "not wired" state."""

        if self.kronos is None:
            return {"available": False}
        try:
            symbols = list(getattr(self.wizard.choices, "selected_symbols", ()) or ())
            view = dict(self.kronos.view(symbols=symbols))
        except Exception as exc:
            self._log(f"kronos view failed: {type(exc).__name__}")
            return {"available": True, "error": type(exc).__name__}
        if self.kronos_result:
            view["result"] = dict(self.kronos_result)
            # Shown once. A success line that outlives its action reads as if the
            # action just happened again.
            self.kronos_result = {}
        return view

    def strategies_view(self, *, query: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """The library page's model, or an honest "not wired" state."""

        if self.strategies is None:
            return {"available": False}
        try:
            symbols = list(getattr(self.wizard.choices, "selected_symbols", ()) or ())
            view = dict(self.strategies.view(query=query, symbols=symbols))
        except Exception as exc:
            self._log(f"strategy library view failed: {type(exc).__name__}")
            return {"available": True, "error": type(exc).__name__}
        if self.strategies_result:
            view["result"] = dict(self.strategies_result)
            self.strategies_result = {}
        # The declared catalog over a thousand candidates lives in its own panel
        # (the Monday paper test's record), and the library page only knows about
        # its documented templates.  Both are shown here so "the library", "what
        # was evaluated" and "what passed" can never be read as the same number.
        view["funnel"] = self.strategy_funnel(query=query)
        return view

    def strategy_funnel(self, *, query: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """The catalog funnel for the strategy page; never raises into the page."""

        if self.catalog is None:
            return {"available": False, "reason": "no_catalog_panel"}
        params = query or {}
        verdict = str((params.get("verdict") or [""])[0] or "").strip().upper()
        try:
            offset = max(0, int(str((params.get("from") or ["0"])[0] or "0")))
        except (TypeError, ValueError):
            offset = 0
        try:
            selected = [
                str(item.get("variant_id") or "")
                for item in (self.strategies.view(query={}).get("selections") or ())
            ] if self.strategies is not None else []
        except Exception:
            selected = []
        try:
            return dict(
                self.catalog.funnel(verdict=verdict, selected=selected, offset=offset)
            )
        except Exception as exc:  # a read model never raises into the page
            self._log(f"strategy funnel failed: {type(exc).__name__}")
            return {"available": False, "reason": "funnel_unavailable"}

    def _catalog_audit(self) -> tuple[int, str, str]:
        """Account for every declared candidate, from the record already on disk.

        This reads the stored evaluation and writes a report.  It evaluates
        nothing, re-ranks nothing, and cannot promote anything; a run that never
        reached a candidate is reported as skipped with the reason it gives.
        """

        from pathlib import Path as _Path

        from axiom_forex.strategies.catalog import audit as catalog_audit

        if self.catalog is None:
            return (
                HTTPStatus.BAD_REQUEST,
                "/quick-setup",
                "This workstation has no catalog panel, so there is no evaluation to "
                "audit.",
            )
        payload = None
        try:
            record = self.catalog._record()
            payload = dict(getattr(record, "payload", None) or {}) or None
        except Exception as exc:  # a read model never raises into the page
            self._log(f"catalog audit could not read the record: {type(exc).__name__}")
        try:
            document = catalog_audit.build_audit(payload)
            path = catalog_audit.write_audit(
                document,
                _Path(self.catalog.store.path).parent / catalog_audit.AUDIT_RECORD,
            )
        except Exception as exc:
            self._log(f"catalog audit failed: {type(exc).__name__}")
            return (
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "/quick-setup",
                "The audit could not be written. Nothing was evaluated and nothing "
                "was changed.",
            )
        self.catalog_audit = document
        summary = dict(document.get("summary") or {})
        self.catalog_result = {
            "ok": True,
            "action": "audit",
            "message": (
                f"Audited {summary.get('declared', 0)} declared candidate(s): "
                f"{summary.get('tested', 0)} tested, {summary.get('skipped', 0)} skipped, "
                f"{summary.get('failed', 0)} failed, "
                f"{summary.get('not_considered', 0)} not considered. Written to {path.name}. "
                "A historical evaluation, not a forecast."
            ),
        }
        self._log(
            f"catalog audit written: {summary.get('tested', 0)} tested / "
            f"{summary.get('skipped', 0)} skipped / {summary.get('failed', 0)} failed"
        )
        return (
            HTTPStatus.SEE_OTHER,
            "/quick-setup",
            str(self.catalog_result["message"]),
        )

    def catalog_view(self) -> dict[str, Any]:
        """The catalog panel's own view, or an honest "not wired" state."""

        if self.catalog is None:
            return {"available": False}
        try:
            view = dict(self.catalog.view())
        except Exception as exc:  # a read model never raises into the page
            self._log(f"catalog view failed: {type(exc).__name__}")
            return {
                "available": False,
                "error": type(exc).__name__,
                "message": "The catalog panel could not be read. Nothing was run.",
            }
        view.setdefault("available", True)
        audit = getattr(self, "catalog_audit", None)
        if audit:
            from axiom_forex.strategies.catalog import audit as catalog_audit

            view["audit"] = {
                **catalog_audit.summarise(audit),
                "candidates": [
                    dict(item) for item in (audit.get("candidates") or ())[:60]
                ],
                "candidates_total": len(audit.get("candidates") or ()),
            }
        if self.catalog_result:
            view["result"] = dict(self.catalog_result)
            self.catalog_result = {}
        return view

    def data_check_view(self) -> dict[str, Any]:
        """Whether the terminal can supply bars for the selected symbols.

        Read-only, bounded, and cached by the panel: it asks the same bar reader
        the evaluation uses, so step 3 and step 4 cannot disagree about history.
        A failure is reported as a state with a reason, never as a traceback.
        """

        if self.catalog is None:
            return {"available": False, "reason": "no_catalog_panel"}
        symbols = list(getattr(self.wizard.choices, "selected_symbols", ()) or ())
        try:
            return dict(self.catalog.data_check(symbols=symbols))
        except Exception as exc:  # a read model never raises into the page
            self._log(f"history check failed: {type(exc).__name__}")
            return {
                "available": False,
                "reason": "history_check_failed",
                "message": "The history check could not run. Nothing was changed.",
            }

    def research_view(self) -> dict[str, Any]:
        """The short-setup panel's own view, or an honest "not wired" state."""

        if self.research is None:
            return {"available": False}
        try:
            view = dict(self.research.view())
        except Exception as exc:  # a read model never raises into the page
            self._log(f"research view failed: {type(exc).__name__}")
            return {
                "available": False,
                "error": type(exc).__name__,
                "message": "The research panel could not be read. Nothing was run.",
            }
        view.setdefault("available", True)
        if self.research_result:
            view["result"] = dict(self.research_result)
            self.research_result = {}
        return sanitize_audit_value(view)

    def _research_action(self, action: str, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        if self.research is None:
            return (
                HTTPStatus.CONFLICT,
                "/quick-setup",
                "This workstation has no research panel, so there is nothing to record.",
            )
        # Repeated names (symbols, timeframes) stay lists; single answers stay strings.
        payload: dict[str, Any] = {}
        for name, values in form.items():
            if name == "nonce":
                continue
            payload[name] = values if len(values) > 1 else (values[0] if values else "")
        try:
            outcome = dict(self.research.act(action, payload))
        except Exception as exc:  # the panel promises not to raise; this is the wall
            self._log(f"research action {action} raised: {type(exc).__name__}")
            outcome = {
                "ok": False,
                "reason": type(exc).__name__,
                "message": (
                    "That step could not be completed. Nothing was traded, no mode "
                    "changed, and no history was replaced."
                ),
                "path": "/quick-setup",
            }
        self.research_result = dict(outcome)
        self._log(
            f"research action {action}: "
            + ("ok" if outcome.get("ok") else str(outcome.get("reason") or "refused"))
        )
        if outcome.get("ok"):
            return HTTPStatus.SEE_OTHER, str(outcome.get("path") or "/quick-setup"), ""
        return HTTPStatus.CONFLICT, "/quick-setup", str(outcome.get("message") or "")

    # -- the autopilot ----------------------------------------------------

    def autopilot_view(self) -> dict[str, Any]:
        """The autopilot's own state, its reasons, and the LIVE handoff blockers.

        Read-only: it asks the object for its status and starts nothing.  Every
        field is a measured value, a stored decision, or a refusal with a reason.
        """

        if self.autopilot is None:
            return {
                "available": False,
                "scalper_paper": dict(self.scalper_paper.status()) if self.scalper_paper is not None else {"available": False},
            }
        try:
            view = dict(self.autopilot.status())
            view["decisions"] = self.autopilot.decisions(limit=60)
            view["handoff"] = self.autopilot.handoff()
            view["latency"] = self.autopilot.latency()
            view["choices"] = self.autopilot.choices()
        except Exception as exc:  # a read model never raises into the page
            self._log(f"autopilot view failed: {type(exc).__name__}")
            return {
                "available": False,
                "error": type(exc).__name__,
                "message": "The autopilot's state could not be read. Nothing was started.",
            }
        view.setdefault("available", True)
        view["live"] = self.autopilot_live_view()
        view["scalper_paper"] = (
            dict(self.scalper_paper.status()) if self.scalper_paper is not None else {"available": False}
        )
        if self.scalper_paper_result:
            view["scalper_paper"]["result"] = dict(self.scalper_paper_result)
            self.scalper_paper_result = {}
        if self.autopilot_result:
            view["result"] = dict(self.autopilot_result)
            self.autopilot_result = {}
        return view

    def autopilot_summary(self) -> dict[str, Any]:
        """The paper loop's state for the page chrome, or ``{}`` without one."""

        if self.autopilot is None:
            return {}
        try:
            return dict(self.autopilot.state_summary())
        except Exception as exc:  # chrome never raises into the page
            self._log(f"autopilot summary failed: {type(exc).__name__}")
            return {"available": False}

    def autopilot_live_view(self) -> dict[str, Any]:
        """The bridge's own view: what it would run, and why it may not.

        Read-only.  Reading a status starts nothing, arms nothing and sends
        nothing; every refusal it shows comes from the live path underneath it.
        """

        pilot = self.autopilot_live
        if pilot is None:
            return {"available": False}
        try:
            view = dict(pilot.status())
        except Exception as exc:  # a read model never raises into the page
            self._log(f"live autopilot view failed: {type(exc).__name__}")
            return {
                "available": False,
                "error": type(exc).__name__,
                "message": "The live bridge's state could not be read. Nothing was started.",
            }
        view.setdefault("available", True)
        return view

    def _autopilot_live_action(self, action: str) -> dict[str, Any]:
        """Start or stop the session /live wired.  Never arms, never sends."""

        pilot = self.autopilot_live
        starting = action == "autopilot-live-start"
        if pilot is None:
            # Say what was asked for.  A Stop answered with a sentence about
            # starting reads as if the click did something it did not.
            return {
                "ok": False,
                "reason": "live_autopilot_unavailable",
                "message": (
                    "This workstation has no live bridge, so no live session can be "
                    "started or stopped here. Nothing changed and nothing was sent."
                    if starting
                    else "This workstation has no live bridge, so there is no live "
                    "session here to stop. Nothing changed and nothing was sent."
                ),
            }
        view = pilot.start() if starting else pilot.stop()
        state = str(getattr(view, "state", "") or "")
        blockers = [item.as_dict() for item in getattr(view, "blockers", ()) or ()]
        ok = state == "RUNNING" if starting else True
        reason = ""
        if not ok:
            reason = str(getattr(view, "reason", "") or "")
            if not reason and blockers:
                reason = str(blockers[0].get("reason") or "")
        return {
            "ok": ok,
            "reason": reason,
            "message": str(getattr(view, "message", "") or ""),
            "live": dict(view.as_dict()),
        }

    def _autopilot_action(
        self, action: str, form: Mapping[str, list[str]]
    ) -> tuple[int, str, str]:
        if action == "autopilot-live-start":
            return (HTTPStatus.CONFLICT, "/live",
                    "The older bar-based LIVE start is disabled in this scalper-only build. Use the REAL-only AX-SCALPER arm and start controls on /live.")
        if self.autopilot is None and action not in {"scalper-paper-start", "scalper-paper-observe", "scalper-paper-stop", "scalper-paper-select-symbol", "scalper-paper-acknowledge-recovery"}:
            return (
                HTTPStatus.CONFLICT,
                "/autopilot",
                "There is no autopilot on this workstation, so there is nothing to start. Nothing was run and no mode changed.",
            )
        payload: dict[str, Any] = {}
        for name, values in form.items():
            if name in {"nonce", "return_to"}:
                continue
            payload[name] = values if len(values) > 1 else (values[0] if values else "")
        try:
            if action in {"scalper-paper-start", "scalper-paper-observe", "scalper-paper-stop", "scalper-paper-select-symbol", "scalper-paper-acknowledge-recovery"}:
                if self.scalper_paper is None:
                    outcome = {
                        "ok": False,
                        "reason": "scalper_paper_unavailable",
                        "message": "AX-SCALPER PAPER is not configured in this workstation. Nothing started or changed.",
                    }
                else:
                    outcome = dict(
                        self.scalper_paper.start()
                        if action == "scalper-paper-start"
                        else self.scalper_paper.start(observation_only=True)
                        if action == "scalper-paper-observe"
                        else self.scalper_paper.stop()
                        if action == "scalper-paper-stop"
                        else self.scalper_paper.select_symbol(
                            symbol=str((form.get("symbol") or [""])[0])
                        )
                        if action == "scalper-paper-select-symbol"
                        else self.scalper_paper.acknowledge_recovery(
                            confirmation=str((form.get("confirmation") or [""])[0])
                        )
                    )
                self.scalper_paper_result = dict(outcome)
                self._log(f"AX-SCALPER PAPER {action}: " + ("ok" if outcome.get("ok") else str(outcome.get("reason") or "refused")))
                if outcome.get("ok"):
                    return HTTPStatus.SEE_OTHER, "/autopilot", ""
                return HTTPStatus.CONFLICT, "/autopilot", str(outcome.get("message") or outcome.get("reason") or "The action was refused.")
            if action == "autopilot-start":
                symbols = payload.get("symbols")
                frames = payload.get("timeframes")
                if isinstance(symbols, str):
                    symbols = [item.strip() for item in symbols.split(",") if item.strip()]
                if isinstance(frames, str):
                    frames = [item.strip() for item in frames.split(",") if item.strip()]
                outcome = dict(
                    self.autopilot.start(
                        symbols=symbols if isinstance(symbols, list) else None,
                        timeframes=frames if isinstance(frames, list) else None,
                    )
                )
            elif action == "autopilot-stop":
                outcome = dict(self.autopilot.stop(reason="operator_stop"))
            elif action == "autopilot-flat":
                outcome = dict(self.autopilot.flatten())
            elif action == "autopilot-kronos":
                outcome = dict(
                    self.autopilot.set_kronos(
                        str(payload.get("kronos_mode") or "OFF"),
                        required=str(payload.get("kronos_required") or "") in {"1", "on", "yes", "true"},
                    )
                )
            elif action in {"autopilot-live-start", "autopilot-live-stop"}:
                outcome = self._autopilot_live_action(action)
            else:  # pragma: no cover - the action set above is exhaustive
                outcome = {"ok": False, "reason": "unknown_action", "message": "Not an autopilot action."}
        except Exception as exc:  # the autopilot promises not to raise; this is the wall
            self._log(f"autopilot action {action} raised: {type(exc).__name__}")
            outcome = {
                "ok": False,
                "reason": type(exc).__name__,
                "message": (
                    "That step could not be completed. Nothing was traded, no mode "
                    "changed, and no position was closed."
                ),
            }
        if not outcome.get("message"):
            outcome["message"] = (
                "Done." if outcome.get("ok") else "The step was refused; the reason is on the page."
            )
        self.autopilot_result = dict(outcome)
        self._log(
            f"autopilot action {action}: "
            + ("ok" if outcome.get("ok") else str(outcome.get("reason") or "refused"))
        )
        if outcome.get("ok"):
            return HTTPStatus.SEE_OTHER, "/autopilot", ""
        return HTTPStatus.CONFLICT, "/autopilot", str(outcome.get("message") or "")

    def _paper_capital_action(
        self, form: Mapping[str, list[str]]
    ) -> tuple[int, str, str]:
        """Record the local simulated paper starting capital.

        One document, two values, both typed by the operator.  It changes no
        execution mode, touches no broker setting, is never read from or written
        to an account, and cannot size or send anything: it is the basis for the
        paper P&L percentages and for nothing else.  An amount that is not a
        positive number is refused rather than guessed at.
        """

        amount = str((form.get("amount") or [""])[0])
        currency = str((form.get("currency") or [""])[0])
        try:
            capital = write_capital(paper_root(self), amount, currency)
        except (ValueError, OSError) as exc:
            self._log("paper capital refused")
            return HTTPStatus.CONFLICT, "/performance", f"Not saved: {exc}"
        self._log(
            f"paper starting capital set to {capital.amount} {capital.currency} (local, simulated)"
        )
        return (
            HTTPStatus.SEE_OTHER,
            "/performance",
            f"Paper starting capital set to {capital.amount} {capital.currency} "
            "(local simulated capital, not a broker balance).",
        )

    def _catalog_action(self, action: str, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        if self.catalog is None:
            return (
                HTTPStatus.CONFLICT,
                "/quick-setup",
                "This workstation has no catalog panel, so there is nothing to run.",
            )
        payload: dict[str, Any] = {}
        for name, values in form.items():
            if name in {"nonce", "return_to"}:
                continue
            payload[name] = values if len(values) > 1 else (values[0] if values else "")
        # The guided page and the full catalog page share these actions; the form
        # says which one it came from, and only those two are accepted.
        return_to = str((form.get("return_to") or [""])[0])
        # The guided start page, the full catalog page, the strategy page and the
        # paper positions page post these actions; only those are accepted as
        # return targets, so a form cannot bounce an operator somewhere else.
        back = (
            return_to
            if return_to in {"/", "/quick-setup", "/strategies", "/positions", "/autopilot"}
            else "/quick-setup"
        )
        try:
            outcome = dict(self.catalog.act(action, payload))
        except Exception as exc:  # the panel promises not to raise; this is the wall
            self._log(f"catalog action {action} raised: {type(exc).__name__}")
            outcome = {
                "ok": False,
                "reason": type(exc).__name__,
                "message": (
                    "That step could not be completed. Nothing was traded, no mode "
                    "changed, and no paper fill was invented."
                ),
                "path": "/quick-setup",
            }
        self.catalog_result = dict(outcome)
        self._log(
            f"catalog action {action}: "
            + ("ok" if outcome.get("ok") else str(outcome.get("reason") or "refused"))
        )
        if outcome.get("ok"):
            return HTTPStatus.SEE_OTHER, back, ""
        return HTTPStatus.CONFLICT, back, str(outcome.get("message") or "")

    def _strategies_action(self, action: str, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        if self.strategies is None:
            return (
                HTTPStatus.CONFLICT,
                "/strategies",
                "This workstation has no strategy library, so there is nothing to record.",
            )
        payload = {name: (values[0] if values else "") for name, values in form.items()}
        outcome = self.strategies.act(action, payload)
        self.strategies_result = dict(outcome)
        self._log(
            f"strategy action {action}: "
            + ("ok" if outcome.get("ok") else str(outcome.get("reason") or "refused"))
        )
        if outcome.get("ok"):
            return HTTPStatus.SEE_OTHER, str(outcome.get("path") or "/strategies"), ""
        return HTTPStatus.CONFLICT, "/strategies", str(outcome.get("message") or "")

    def _kronos_action(self, action: str, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        if self.kronos is None:
            return (
                HTTPStatus.CONFLICT,
                "/kronos",
                "This workstation has no Kronos panel, so there is nothing to configure.",
            )
        payload = {name: (values[0] if values else "") for name, values in form.items()}
        outcome = self.kronos.act(action, payload)
        self.kronos_result = dict(outcome)
        self._log(
            f"kronos action {action}: "
            + ("ok" if outcome.get("ok") else str(outcome.get("reason") or "refused"))
        )
        if outcome.get("ok"):
            # Redirect so the destination page re-reads the runtime and history
            # instead of rendering a stale view; the message rides on that render.
            return HTTPStatus.SEE_OTHER, str(outcome.get("path") or "/kronos"), ""
        return HTTPStatus.CONFLICT, "/kronos", str(outcome.get("message") or "")

    # -- actions -----------------------------------------------------------
    def act(self, action: str, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        """Run one action. Returns ``(status, redirect_path, message)``."""

        if action not in POST_ACTIONS:
            return HTTPStatus.NOT_FOUND, "/", "unknown action"
        if str((form.get("nonce") or [""])[0]) != self.nonce:
            return HTTPStatus.FORBIDDEN, "/", "this form is stale; reload the page and try again"
        if any(name in form for name in CREDENTIAL_FIELDS):
            return (
                HTTPStatus.BAD_REQUEST,
                "/setup",
                "this form must not carry credentials; AXIOM never accepts an MT5 password",
            )

        with self.lock:
            try:
                result = self._dispatch(action, form)
            except Exception as exc:  # never leak a stack trace into the page
                self._log(f"action {action} failed: {type(exc).__name__}")
                result = (
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    "/",
                    f"{action} failed ({type(exc).__name__})",
                )
            self._record_feedback(action, result)
            return result

    def _terminal_choice_action(
        self, action: str, form: Mapping[str, list[str]]
    ) -> tuple[int, str, str]:
        """Record the operator's running terminal. Connects nothing, sends nothing.

        Refused while a session is open and on an ambiguous path, so a choice can
        never move a live session -- or an order route -- to another process.
        """

        source = getattr(self.wizard.session, "source", None)
        chooser = getattr(source, "select_terminal", None)
        if not callable(chooser):
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "This session has no terminal to choose; the offline simulator is "
                "running. Terminal selection applies to a real MetaTrader 5 session.",
            )
        if action == "clear-terminal":
            try:
                source.clear_terminal_choice()
            except Exception as exc:
                reason = str(getattr(exc, "reason", "") or type(exc).__name__)
                hint = str(getattr(exc, "hint", "") or "")
                self._log(f"terminal choice not cleared: {reason}")
                return HTTPStatus.CONFLICT, "/setup", f"Choice not cleared: {reason}. {hint}".strip()
            self._log("terminal choice cleared; the configured path answers again")
            return (
                HTTPStatus.SEE_OTHER,
                "/setup",
                "Choice cleared. Connect uses the terminal path named in "
                "mt5_settings.local.json.",
            )
        key = str((form.get("terminal_key") or [""])[0])
        try:
            chosen = chooser(key)
        except Exception as exc:
            reason = str(getattr(exc, "reason", "") or type(exc).__name__)
            hint = str(getattr(exc, "hint", "") or "")
            self._log(f"terminal choice refused: {reason}")
            return HTTPStatus.CONFLICT, "/setup", f"Terminal not selected: {reason}. {hint}".strip()
        label = str(chosen.get("label") or chosen.get("executable_path") or "")
        self._log("terminal selected for the next Connect")
        return (
            HTTPStatus.SEE_OTHER,
            "/setup",
            f"Terminal selected: {label}. Press Connect to attach to it; nothing "
            "was started, closed, or signed in.",
        )

    def _switch_configured_account_action(
        self, form: Mapping[str, list[str]]
    ) -> tuple[int, str, str]:
        """Run the narrow no-credential account-switch action from Setup.

        The target cannot be named by the form: it is the configured local
        account. All runner checks are deliberately fail-closed; an unreadable
        status is never interpreted as an idle worker while a terminal identity
        could change underneath it.
        """

        allowed = {"nonce", "switch_confirmation"}
        if set(form) - allowed or any(
            not isinstance(values, (list, tuple)) or len(values) != 1
            for values in form.values()
        ):
            return (
                HTTPStatus.BAD_REQUEST,
                "/setup",
                "The account-switch form is invalid. No login was attempted.",
            )
        confirmation = str((form.get("switch_confirmation") or [""])[0]).strip()
        if confirmation != ACCOUNT_SWITCH_CONFIRMATION_PHRASE:
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                f'Type "{ACCOUNT_SWITCH_CONFIRMATION_PHRASE}" exactly. No login was attempted.',
            )
        live = self.live
        if live is None or self.wizard.simulated:
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "The selected-terminal account switch is unavailable in the simulator or without the shared live adapter.",
            )
        # The app lock serializes browser actions. Each owner-thread runner still
        # has to report an idle/readable state before the adapter lock can start a
        # switch; none is stopped, closed, or otherwise changed by this check.
        try:
            if self.runner is not None:
                view = dict(self.runner.view() or {})
                if view.get("available") is False or view.get("running"):
                    return (
                        HTTPStatus.CONFLICT,
                        "/setup",
                        "Stop the paper runner and wait for a readable idle status before switching accounts.",
                    )
            if self.autopilot is not None:
                view = dict(self.autopilot.status() or {})
                if view.get("running") or str(view.get("state") or "") in {
                    "RUNNING", "PREPARING", "STARTING", "PAUSED"
                }:
                    return (
                        HTTPStatus.CONFLICT,
                        "/setup",
                        "Stop the paper autopilot before switching accounts.",
                    )
            if self.catalog is not None:
                view = dict(self.catalog.paper_view() or {})
                if view.get("running"):
                    return (
                        HTTPStatus.CONFLICT,
                        "/setup",
                        "Stop the catalog paper session before switching accounts.",
                    )
            if self.scalper_paper is not None:
                view = dict(self.scalper_paper.status() or {})
                if (
                    str(view.get("state") or "") in {"RUNNING", "STARTING", "PAUSED"}
                    or view.get("recovery")
                ):
                    return (
                        HTTPStatus.CONFLICT,
                        "/setup",
                        "Stop AX-SCALPER PAPER and resolve its recovery before switching accounts.",
                    )
            autonomous = self.scalper_autonomous_view()
            if autonomous.get("available"):
                if str(autonomous.get("state") or "") == "UNAVAILABLE":
                    return (
                        HTTPStatus.CONFLICT,
                        "/setup",
                        "The AX-SCALPER LIVE status is unreadable. Verify it is stopped before switching accounts.",
                    )
                if (
                    str(autonomous.get("state") or "")
                    in {"ARMED", "RUNNING", "PAUSED", "RECOVERY_REQUIRED"}
                    or autonomous.get("owner_open")
                    or autonomous.get("open_positions")
                    or autonomous.get("pending_submission")
                    or autonomous.get("order_sending")
                ):
                    return (
                        HTTPStatus.CONFLICT,
                        "/setup",
                        "Stop AX-SCALPER LIVE and reconcile its managed positions or requests before switching accounts.",
                    )
            if self.autopilot_live is not None:
                view = dict(self.autopilot_live.status() or {})
                if view.get("running") or view.get("next_signal_sends_real_order"):
                    return (
                        HTTPStatus.CONFLICT,
                        "/setup",
                        "Stop the LIVE handoff session before switching accounts.",
                    )
        except Exception:
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "A runner status is unreadable. Stop every runner and verify its state before switching accounts.",
            )

        # Invalidate the Setup acknowledgement before the login attempt. The
        # live controller invalidates its own mode/arm under the adapter lock.
        self.wizard.reset_confirmation()
        outcome = dict(live.switch_to_configured_account() or {})
        reason = str(outcome.get("reason") or "mt5_account_switch_unverified")
        self._log("configured account switch: " + ("verified" if outcome.get("ok") else reason))
        if outcome.get("ok"):
            return (
                HTTPStatus.SEE_OTHER,
                "/setup",
                "Configured account verified on the selected terminal. LIVE is off; review, confirm and arm again before any order can be sent.",
            )
        return (
            HTTPStatus.CONFLICT,
            "/setup",
            "Account switch was not verified ("
            + reason
            + "). LIVE remains blocked; no order was sent.",
        )

    def _record_feedback(
        self, action: str, result: tuple[int, str, str]
    ) -> None:
        """Keep one POST's own sentence for the GET it redirects to.

        A 4xx is rendered immediately by the handler, so it needs no stored
        notice.  A redirect with no message already has a page-specific result
        card (catalog, autopilot, research, Kronos, …); inventing a generic
        "Done." here would create a second, weaker status source.
        """

        status, path, message = result
        if int(status) not in (HTTPStatus.SEE_OTHER, HTTPStatus.FOUND) or not message:
            self.action_feedback = {}
            return
        tone = _feedback_tone(int(status), str(message))
        destination = str(path) if str(path) in GET_ROUTES else "/"
        self.action_feedback = {
            "path": destination,
            "action": str(action),
            "tone": tone,
            "title": _FEEDBACK_TITLES[tone],
            "message": str(message),
        }

    def _dispatch(self, action: str, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        wizard = self.wizard
        if action == "paper-capital":
            return self._paper_capital_action(form)
        if action.startswith("kronos-"):
            return self._kronos_action(action, form)
        if action in {"demo-test-submit", "demo-test-reconcile"}:
            return (HTTPStatus.CONFLICT, "/live",
                    "DEMO trading is disabled in this workstation. Only the explicitly armed REAL-account AX-SCALPER lane is available.")
        if action.startswith("ax-scalper-live-"):
            return self._scalper_autonomous_action(action, form)
        if action.startswith("scalper-live-"):
            if action != "scalper-live-reconcile":
                return (HTTPStatus.CONFLICT, "/live",
                        "The one-shot LIVE intent path is disabled in this scalper-only build. Use the continuous REAL-only AX-SCALPER controls on /live; existing requests may still be reconciled by their exact id.")
            return self._scalper_live_action(action, form)
        if action.startswith("autopilot-") or action.startswith("scalper-paper-"):
            return self._autopilot_action(action, form)
        if action.startswith("catalog-"):
            # The audit reads the panel's stored record and writes a report; it is
            # not a panel action, so it is dispatched before the panel sees it.
            if action == "catalog-audit":
                return self._catalog_audit()
            return self._catalog_action(action, form)
        if action.startswith("strategy-"):
            return self._strategies_action(action, form)
        if action.startswith("research-") or action == "quick-setup-save":
            return self._research_action(action, form)
        if action in {"select-terminal", "clear-terminal"}:
            return self._terminal_choice_action(action, form)
        if action == "switch-configured-account":
            return self._switch_configured_account_action(form)
        if action == "connect":
            session = wizard.session
            simulated = wizard.simulated
            self._log(
                "simulator preview requested" if simulated else "connect requested (data only)"
            )
            session.connect()
            if session.connected:
                self._log(f"session active: source={session.view().get('source_kind')}")
                live_note = ""
                if self.live is not None and not simulated:
                    # The trading adapter adopts this terminal; it opens no second
                    # session and sends nothing. A refusal is reported, not hidden.
                    try:
                        outcome = self.live.connect()
                    except Exception as exc:
                        outcome = {"connected": False, "reason": type(exc).__name__}
                    if not outcome.get("connected"):
                        self._log(
                            f"live adapter not attached: {outcome.get('reason') or 'unknown'}"
                        )
                        live_note = (
                            " The live trading adapter did not attach ("
                            f"{outcome.get('reason') or 'unknown'}); the Live execution "
                            "page shows the blocker and no order can be sent."
                        )
                if simulated:
                    return (
                        HTTPStatus.SEE_OTHER,
                        "/setup",
                        "Simulator preview started. No terminal is attached and this "
                        "preview can never reach observation mode.",
                    )
                return (
                    HTTPStatus.SEE_OTHER,
                    "/",
                    "Connected to the terminal. Choose how orders would be executed on "
                    "the Trading mode screen." + live_note,
                )
            error = (session.view().get("error") or {})
            reason = str(error.get("reason", "unknown"))
            self._log(f"connect failed: {reason}")
            return HTTPStatus.SEE_OTHER, "/setup", f"Could not connect: {reason}"
        if action == "disconnect":
            scalper_state = self.scalper_autonomous_view()
            scalper_positions = list(scalper_state.get("open_positions") or ())
            if scalper_positions:
                controller = getattr(self.live, "scalper_autonomous", None) if self.live is not None else None
                if controller is not None:
                    controller.stop()
                return (HTTPStatus.CONFLICT, "/live",
                        "Disconnect blocked: AX-SCALPER has broker positions under management. Keep MT5 connected and LIVE enabled until those exact positions close or are reconciled. Stop prevents new entries; it does not close positions.")
            if str(scalper_state.get("state") or "") in {"RUNNING", "PAUSED", "ARMED"}:
                controller = getattr(self.live, "scalper_autonomous", None) if self.live is not None else None
                if controller is not None:
                    controller.stop()
            self._log("disconnect requested")
            if self.scalper_paper is not None:
                try:
                    self.scalper_paper.stop()
                except Exception as exc:
                    self._log(f"AX-SCALPER PAPER stop on disconnect failed: {type(exc).__name__}")
            simulate = wizard.simulated
            # Closing the adapter first disarms it and closes the shared terminal
            # session; the session's own disconnect then finds nothing to shut down.
            if self.live is not None:
                try:
                    self.live.disconnect(reason="disconnect_action")
                except Exception as exc:
                    self._log(f"live adapter disconnect failed: {type(exc).__name__}")
            self._stop_live(detail="disconnect action")
            wizard.session.disconnect()
            # Live execution depends on the session that was just closed, so the
            # mode returns to paper -- because the operator clicked Disconnect,
            # not because anything ran in the background.
            ended = self.mode.end_live(reason=REASON_SESSION_ENDED, detail="disconnect action") if self.mode else None
            mode_note = (
                " Live mode ended with the session; paper mode is active."
                if ended is not None and ended.changed
                else ""
            )
            if simulate:
                return HTTPStatus.SEE_OTHER, "/setup", "Simulator preview stopped." + mode_note
            return (
                HTTPStatus.SEE_OTHER,
                "/",
                "Disconnected. Nothing reconnects automatically." + mode_note,
            )
        if action == "mode-paper":
            if self.mode is None:
                return HTTPStatus.INTERNAL_SERVER_ERROR, "/mode", "mode controller unavailable"
            scalper_state = self.scalper_autonomous_view()
            scalper_positions = list(scalper_state.get("open_positions") or ())
            if scalper_positions:
                controller = getattr(self.live, "scalper_autonomous", None) if self.live is not None else None
                if controller is not None:
                    controller.stop()
                return (HTTPStatus.CONFLICT, "/live",
                        "Switch to PAPER blocked while AX-SCALPER has broker positions under management. Stop has prevented new entries; keep LIVE connected until those positions close or are reconciled.")
            if str(scalper_state.get("state") or "") in {"RUNNING", "PAUSED", "ARMED"}:
                controller = getattr(self.live, "scalper_autonomous", None) if self.live is not None else None
                if controller is not None:
                    controller.stop()
            # Paper takes effect before anything else happens, so nothing can be
            # authorised in the gap.  Then the live session is stopped and disarmed:
            # simulated fills and real orders must never be one click apart.  No
            # broker position is closed here -- a mode switch ends authorisation,
            # not the operator's positions, which stay open and theirs to manage.
            change = self.mode.set_paper(detail="workstation mode selector")
            self._stop_live(detail="mode switched to paper")
            self._log(f"execution mode: {change.to_mode} ({change.reason})")
            return HTTPStatus.SEE_OTHER, "/", change.message
        if action == "mode-live":
            if self.mode is None:
                return HTTPStatus.INTERNAL_SERVER_ERROR, "/mode", "mode controller unavailable"
            # The mode switch is always offered: what the account, the settings,
            # or a strategy rule out is shown as an order-level reason, never as a
            # disabled button.  Selecting LIVE names the account it means.
            confirmation = str((form.get("confirmation") or [""])[0])
            account_confirmation = str((form.get("account_confirmation") or [""])[0])
            change = self.mode.enable_live(
                confirmation=confirmation,
                account_fingerprint=self.connected_account_fingerprint(),
                account_confirmation=account_confirmation,
                detail="workstation mode selector",
            )
            if change.changed:
                self._log(f"execution mode: {change.to_mode} ({change.reason})")
                return HTTPStatus.SEE_OTHER, "/", change.message
            self._log(f"live mode refused: {change.reason}")
            return HTTPStatus.SEE_OTHER, "/mode", change.message
        if action in {"runner-start", "runner-stop"}:
            runner = self.runner
            if runner is None:
                return (
                    HTTPStatus.BAD_REQUEST,
                    "/positions",
                    "No paper runner is configured for this workstation.",
                )
            if action == "runner-start":
                try:
                    view = runner.start_runner()
                except Exception as exc:
                    self._log(f"runner start failed: {type(exc).__name__}")
                    return (
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        "/positions",
                        f"The paper runner could not be started ({type(exc).__name__}). "
                        "Nothing was traded.",
                    )
                if view.get("running"):
                    self._log("paper runner started")
                    return (
                        HTTPStatus.SEE_OTHER,
                        "/positions",
                        "Paper runner started. Every fill it produces is simulated locally.",
                    )
                blockers = view.get("blockers") or []
                first = blockers[0] if blockers else {}
                reason = str(first.get("reason") or view.get("reason") or "refused")
                message = str(first.get("message") or "").strip()
                self._log(f"paper runner refused to start: {reason}")
                return (
                    HTTPStatus.SEE_OTHER,
                    "/positions",
                    (
                        f"The paper runner did not start: {reason}."
                        + (f" {message}" if message else "")
                        + " Nothing was traded and the mode was not changed."
                    ),
                )
            try:
                view = runner.stop_runner()
            except Exception as exc:
                self._log(f"runner stop failed: {type(exc).__name__}")
                return (
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    "/positions",
                    f"The paper runner could not be stopped cleanly ({type(exc).__name__}). "
                    "No order was sent by this interface in any case.",
                )
            self._log("paper runner stopped")
            return (
                HTTPStatus.SEE_OTHER,
                "/positions",
                "Paper runner stopped. Open paper positions remain in the local ledger.",
            )
        if action == "provider-setup-save":
            return self._provider_setup_save(form)
        if action in {
            "live-arm",
            "live-disarm",
            "live-start",
            "live-stop",
            "live-stop-settings",
        }:
            if action in {"live-arm", "live-start"}:
                return (HTTPStatus.CONFLICT, "/live",
                        "The manual non-scalper LIVE entry lane is disabled in this scalper-only build. Use AX-SCALPER on /live.")
            return self._live_action(action, form)
        if action in {"imports-refresh", "ticks-convert", "dataset-evaluate"}:
            return self._data_action(action, form)
        if action == "acknowledge-sign-in":
            wizard.acknowledge_sign_in()
            return HTTPStatus.SEE_OTHER, "/setup", "Noted: you signed in inside MetaTrader 5."
        if action == "confirm":
            try:
                wizard.confirm()
            except Exception as exc:
                reason = str(exc) or type(exc).__name__
                self._log(f"confirm refused: {type(exc).__name__}")
                return HTTPStatus.SEE_OTHER, "/account", CONFIRM_REFUSALS.get(
                    reason, f"Not confirmed: {reason}"
                )
            self._log("configuration confirmed")
            return HTTPStatus.SEE_OTHER, "/", "Account and symbols confirmed."
        if action == "unconfirm":
            wizard.reset_confirmation()
            return HTTPStatus.SEE_OTHER, "/account", "Confirmation withdrawn."
        if action == "symbols":
            return self._symbols_action(wizard, form)
        return HTTPStatus.NOT_FOUND, "/", "unknown action"

    # -- symbol selection ---------------------------------------------------
    def _symbols_action(
        self, wizard: SetupWizard, form: Mapping[str, list[str]]
    ) -> tuple[int, str, str]:
        """Save a symbol selection, or one of the two bulk choices.

        The selection is verified against what the terminal reports: a name it did
        not report is dropped, never substituted.  A symbol is only selectable when
        the terminal describes it as a currency pair; "Select all" takes exactly the
        verified pairs the broker reports as tradable.  Nothing is placed, and no
        connection is opened or closed.
        """

        try:
            records = tuple(wizard.session.symbol_records() or ())
        except Exception:
            records = ()
        catalogue = build_catalogue(records)
        # The guided start page and the symbol page share this action; the form
        # says which page to return to, and only those two are accepted.
        return_to = str((form.get("return_to") or [""])[0])
        back = return_to if return_to in {"/", "/account"} else "/account"
        bulk = str((form.get("bulk") or [""])[0] or "").strip()
        unknown: tuple[str, ...] = ()
        unverified: tuple[str, ...] = ()
        if bulk == "all":
            if not catalogue.select_all_available:
                self._log("select all refused: no verified tradable forex pair")
                return (
                    HTTPStatus.SEE_OTHER,
                    back,
                    "Select all was not applied: the terminal reported no verified, "
                    "tradable currency pair.",
                )
            chosen = list(catalogue.select_all)
            message = f"All {len(chosen)} verified forex pair(s) selected."
        elif bulk == "clear":
            chosen = []
            message = "Symbol selection cleared."
        else:
            wanted = [value for value in form.get("symbol", []) if value]
            if catalogue.available:
                kept, unknown, unverified = catalogue.split_selectable(wanted)
                chosen = list(kept)
            else:
                # Nothing was reported to check against (a source that cannot
                # describe its symbols).  The names are kept exactly as posted,
                # and confirmation still requires a real terminal and account.
                chosen = wanted
            message = f"{len(chosen)} symbol(s) selected."
            if not catalogue.available and chosen:
                # Nothing was reported to check the names against, so they are kept
                # as typed -- and the operator is told that, rather than being left
                # with a count that reads like a verification.
                message += (
                    " The terminal did not report a symbol list, so these names were "
                    "kept exactly as posted and could not be verified here; "
                    "confirmation still needs a connected terminal and account."
                )
        was_confirmed = bool(wizard.choices.confirmed)
        wizard.choose_symbols(chosen)
        self._log(f"symbols selected: {len(chosen)}")
        if unknown:
            message += (
                f" Ignored {len(unknown)} name(s) the terminal did not report: "
                f"{_name_list(unknown)}."
            )
        if unverified:
            message += (
                f" Ignored {len(unverified)} symbol(s) that are not a verified, "
                f"tradable currency pair: {_name_list(unverified)}."
            )
        if was_confirmed and not wizard.choices.confirmed:
            message += " The configuration is unconfirmed until you confirm it again."
        return HTTPStatus.SEE_OTHER, back, message

    # -- guarded AX-SCALPER LIVE bridge --------------------------------------
    def _scalper_live_action(self, action: str, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        """One exact typed-intent decision at a time; the bridge owns the gates."""
        bridge = getattr(self.live, "scalper_bridge", None) if self.live is not None else None
        if bridge is None:
            return (
                HTTPStatus.BAD_REQUEST,
                "/live",
                "No guarded AX-SCALPER LIVE bridge is wired into this workstation. "
                "No proposal was recorded and no order was submitted.",
            )

        def field(name: str) -> str:
            raw = form.get(name)
            if isinstance(raw, (list, tuple)):
                raw = raw[0] if raw else ""
            return str(raw if raw is not None else "").strip()

        intent_id = field("intent_id")
        try:
            if action == "scalper-live-register":
                outcome = bridge.register(field("intent_json"))
            elif action == "scalper-live-review":
                outcome = bridge.review(
                    intent_id,
                    reviewed=field("reviewed") == "yes",
                    phrase=field("phrase"),
                    account_confirmation=field("account_confirmation"),
                )
            elif action == "scalper-live-approve":
                outcome = bridge.approve(
                    intent_id,
                    plan_fingerprint_value=field("plan_fingerprint"),
                    phrase=field("phrase"),
                    account_confirmation=field("account_confirmation"),
                )
            elif action == "scalper-live-arm":
                outcome = bridge.arm(
                    intent_id,
                    confirmation=field("confirmation"),
                    account_confirmation=field("account_confirmation"),
                )
            elif action == "scalper-live-submit":
                outcome = bridge.submit(intent_id)
            elif action == "scalper-live-reconcile":
                reconciled = bridge.reconcile(intent_id)
                if isinstance(reconciled, Mapping) and reconciled.get("ok") is False:
                    outcome = dict(reconciled)
                else:
                    outcome = {
                        "ok": True,
                        "reason": "reconciled",
                        "message": "The same durable request identity was reconciled; no order was resent.",
                        "state": dict(reconciled or {}),
                    }
            else:
                return HTTPStatus.NOT_FOUND, "/live", "unknown action"
        except Exception as exc:
            outcome = {
                "ok": False,
                "reason": type(exc).__name__,
                "message": "The exact-plan bridge refused this action. Nothing was armed or submitted.",
                "blockers": [],
            }
        result = dict(outcome or {})
        self.scalper_live_result = result
        self._log(
            f"AX-SCALPER LIVE {action}: "
            + ("ok" if result.get("ok") else str(result.get("reason") or "refused"))
        )
        reason = str(result.get("reason") or ("accepted" if result.get("ok") else "refused"))
        message = str(result.get("message") or reason)
        status = (
            HTTPStatus.SEE_OTHER
            if result.get("ok") or action == "scalper-live-submit"
            else HTTPStatus.CONFLICT
        )
        return status, "/live", f"AX-SCALPER LIVE {action}: {reason}. {message}"


    def _scalper_autonomous_action(self, action: str,
                                   form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        controller = getattr(self.live, "scalper_autonomous", None) if self.live is not None else None
        if controller is None:
            return (HTTPStatus.BAD_REQUEST, "/live",
                    "No REAL-only AX-SCALPER runner is wired into this workstation. Nothing was armed or started.")

        def field(name: str) -> str:
            raw = form.get(name)
            if isinstance(raw, (list, tuple)):
                raw = raw[0] if raw else ""
            return str(raw if raw is not None else "").strip()

        try:
            if action == "ax-scalper-live-arm":
                outcome = controller.arm(candidate_id=field("candidate_id"),
                                          confirmation=field("confirmation"),
                                          account_confirmation=field("account_confirmation"))
            elif action == "ax-scalper-live-start":
                outcome = controller.start(candidate_id=field("candidate_id"),
                                            confirmation=field("confirmation"),
                                            account_confirmation=field("account_confirmation"))
            elif action == "ax-scalper-live-stop":
                outcome = controller.stop()
            elif action == "ax-scalper-live-reconcile":
                outcome = controller.reconcile()
            elif action == "ax-scalper-live-reconcile-close":
                outcome = controller.reconcile_close(position_id=field("position_id"))
            else:
                return HTTPStatus.NOT_FOUND, "/live", "Unknown AX-SCALPER LIVE action."
        except Exception as exc:
            outcome = {"ok": False, "reason": type(exc).__name__,
                       "message": "The guarded AX-SCALPER LIVE action failed. No retry was made."}
        result = dict(outcome or {})
        reason = str(result.get("reason") or ("accepted" if result.get("ok") else "refused"))
        message = str(result.get("message") or reason)
        self._log(f"AX-SCALPER REAL LIVE {action}: {reason}")
        status = HTTPStatus.SEE_OTHER if result.get("ok") else HTTPStatus.CONFLICT
        return status, "/live", f"AX-SCALPER LIVE: {reason}. {message}"

    # -- DEMO execution test is disabled in this LIVE-only workstation ------
    def demo_test_view(self) -> dict[str, Any]:
        """The demo test's own model.  Reads only; sends nothing."""

        controller = getattr(self.live, "demo_test", None) if self.live is not None else None
        if controller is None:
            return {
                "available": False,
                "reason": "demo_test_unavailable",
                "message": (
                    "This workstation has no MetaTrader 5 adapter wired in, so there is "
                    "nothing to send a demo order with."
                ),
                "account": {},
                "symbols": [],
                "blockers": [],
                "record": {},
            }
        try:
            view = dict(controller.view())
        except Exception as exc:
            return {
                "available": False,
                "reason": "demo_test_view_unreadable",
                "message": f"The demo test could not read its state ({type(exc).__name__}).",
                "account": {},
                "symbols": [],
                "blockers": [],
                "record": {},
            }
        if self.demo_test_result:
            view["result"] = dict(self.demo_test_result)
            self.demo_test_result = {}
        return view

    def _demo_test_action(self, action: str, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        """One demo order, at most once, through the guarded live leg."""

        controller = getattr(self.live, "demo_test", None) if self.live is not None else None
        if controller is None:
            return (
                HTTPStatus.BAD_REQUEST,
                "/live",
                "No MetaTrader 5 adapter is wired into this workstation, so no demo test "
                "order was built or sent.",
            )

        def field(name: str) -> str:
            raw = form.get(name)
            if isinstance(raw, (list, tuple)):
                raw = raw[0] if raw else ""
            return str(raw if raw is not None else "").strip()

        values = {
            "symbol": field("symbol"),
            "side": field("side"),
            "volume": field("volume"),
            "stop_points": field("stop_points"),
            "confirmation": field("confirmation"),
            "account_confirmation": field("account_confirmation"),
        }
        try:
            if action == "demo-test-submit":
                outcome = controller.submit(values)
            elif action == "demo-test-reconcile":
                outcome = controller.reconcile()
            else:
                return HTTPStatus.NOT_FOUND, "/live", "unknown action"
        except Exception as exc:
            outcome = {
                "ok": False,
                "reason": type(exc).__name__,
                "message": (
                    "The demo execution test refused this action. No order was sent from "
                    "here."
                ),
                "blockers": [],
            }
        result = dict(outcome or {})
        # Never keep the typed confirmation phrase in memory after the attempt.
        for key in ("confirmation", "account_confirmation"):
            values.pop(key, None)
        self.demo_test_result = {**result, "values": {**values, **(result.get("values") or {})}}
        reason = str(result.get("reason") or ("accepted" if result.get("ok") else "refused"))
        message = str(result.get("message") or reason)
        self._log(
            f"DEMO execution test {action}: {reason}"
            + (f" request={result.get('request_id')}" if result.get("request_id") else "")
        )
        return (
            HTTPStatus.SEE_OTHER,
            "/live",
            f"DEMO execution test: {reason}. {message}",
        )

    # -- live execution -----------------------------------------------------
    def _live_action(self, action: str, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        """Arm, disarm, start, or stop the live session.  Sends nothing by itself."""

        live = self.live
        if live is None:
            return (
                HTTPStatus.BAD_REQUEST,
                "/live",
                "This workstation has no live trading adapter, so it cannot send a real "
                "order. Start it with the terminal settings to enable live execution.",
            )

        def field(name: str) -> str:
            raw = form.get(name)
            if isinstance(raw, (list, tuple)):
                raw = raw[0] if raw else ""
            return str(raw if raw is not None else "").strip()

        autonomous = self.scalper_autonomous_view()
        autonomous_controller = getattr(live, "scalper_autonomous", None)
        autonomous_state = str(autonomous.get("state") or "")
        autonomous_positions = list(autonomous.get("open_positions") or ())
        autonomous_reserved = autonomous_state in {
            "ARMED", "RUNNING", "PAUSED", "RECOVERY_REQUIRED"
        } or bool(autonomous_positions)

        if action in {"live-arm", "live-start"} and autonomous_reserved:
            return (
                HTTPStatus.CONFLICT,
                "/live",
                "The AX-SCALPER LIVE lane already holds the adapter reservation. "
                "Stop it and resolve its managed positions before arming or starting "
                "the other LIVE strategy session.",
            )

        if action in {"live-disarm", "live-stop"} and autonomous_reserved:
            stopped = (
                dict(autonomous_controller.stop() or {})
                if autonomous_controller is not None
                else {"ok": False, "message": "The AX-SCALPER owner is unavailable."}
            )
            if autonomous_positions:
                return (
                    HTTPStatus.SEE_OTHER if stopped.get("ok") else HTTPStatus.CONFLICT,
                    "/live",
                    str(
                        stopped.get("message")
                        or "No new AX-SCALPER entries will be sent; managed broker "
                        "positions remain open."
                    ),
                )
            return (
                HTTPStatus.SEE_OTHER if stopped.get("ok") else HTTPStatus.CONFLICT,
                "/live",
                str(stopped.get("message") or "AX-SCALPER stop was refused."),
            )

        if action == "live-arm":
            values = {
                "candidate_id": field("candidate_id"),
                "pair": field("pair"),
                "timeframe": field("timeframe"),
                "quantity": field("quantity"),
                "max_open_positions": field("max_open_positions"),
                "max_daily_loss_account": field("max_daily_loss_account"),
                "protective_stop_pips": field("protective_stop_pips"),
            }
            result = live.arm(
                values,
                confirmation=field("confirmation"),
                reviewed=field("reviewed") == "yes",
                # The operator repeats the account signature shown on the page, so
                # arming names one account rather than "whatever is in the terminal".
                account_confirmation=field("account_confirmation"),
            )
            self.live_result = result.audit_view()
            if result.armed:
                self._log(
                    "live plan armed: "
                    f"{values['candidate_id'] or 'unknown'} "
                    f"{values['pair'] or 'unknown'} "
                    f"qty={values['quantity'] or 'unset'}"
                )
                return (
                    HTTPStatus.SEE_OTHER,
                    "/live",
                    "Armed. The next strategy signal would send a REAL order. "
                    "Press Start to begin the session.",
                )
            self._log(f"live arm refused: {result.reason}")
            detail = "; ".join(
                f"{item.message}" for item in result.blockers[:3] if item.message
            )
            return (
                HTTPStatus.SEE_OTHER,
                "/live",
                f"Nothing was armed: {result.message}"
                + (f" ({detail})" if detail and detail != result.message else ""),
            )

        if action == "live-disarm":
            self._stop_live(detail="operator disarm", close=False)
            self._log("live plan disarmed")
            return (
                HTTPStatus.SEE_OTHER,
                "/live",
                "Disarmed. No signal can send an order until you arm again.",
            )

        if action == "live-start":
            outcome = live.start_session()
            if outcome.get("started"):
                self._log("live session started")
                return (
                    HTTPStatus.SEE_OTHER,
                    "/live",
                    "Live session running. Every approved signal now goes to MetaTrader 5.",
                )
            self._log(f"live session refused: {outcome.get('reason')}")
            return (
                HTTPStatus.SEE_OTHER,
                "/live",
                f"The live session did not start: {outcome.get('reason')}. "
                f"{outcome.get('message', '')} Nothing was sent.",
            )

        if action == "live-stop-settings":
            return self._save_stop_setting(live, field)

        # live-stop: the prominent control.  Always allowed, never refused, and it
        # closes nothing: stopping the loop is not the same act as flattening the
        # account, and the page must never do the second one silently.
        live.stop_session(reason="operator_stop", close=False)
        self._log("live session stopped and disarmed")
        try:
            open_positions = len((live.view() or {}).get("positions") or [])
        except Exception:
            open_positions = 0
        return (
            HTTPStatus.SEE_OTHER,
            "/live",
            "Stopped and disarmed: no further order can be sent from this session. "
            "No position was closed"
            + (
                f"; {open_positions} position(s) are still open in MetaTrader 5 and are "
                "yours to manage."
                if open_positions
                else "."
            ),
        )

    def _save_stop_setting(self, live: Any, field: Any) -> tuple[int, str, str]:
        """Set one per-symbol broker-side stop distance, judged by the broker.

        The value is checked against the connected terminal's own symbol record
        before anything is written, and the write is refused while trading is armed
        or a session is running.  Only ``protective_stops`` in the local settings
        document changes; nothing here touches the plan, the mode, the account, or
        any order.
        """

        pair = field("pair")
        distance = field("distance")
        unit = field("unit")
        if not pair:
            # An unnamed symbol is not a per-symbol distance.  Refused here rather
            # than resolved against whatever the stack builder happens to return.
            self._log("stop setting refused: no symbol chosen")
            return (
                HTTPStatus.SEE_OTHER,
                "/live",
                "Choose the symbol this distance applies to. Nothing was saved.",
            )
        if unit not in {"points", "pips"}:
            self._log("stop setting refused: no unit chosen")
            return (
                HTTPStatus.SEE_OTHER,
                "/live",
                "Choose the unit explicitly: points or pips. Nothing was saved.",
            )
        if not distance:
            self._log("stop setting refused: empty distance")
            return HTTPStatus.SEE_OTHER, "/live", "Enter a distance. Nothing was saved."
        text = f"{distance} {unit}"
        result = live.save_stop_setting(pair, text)
        if not result.get("saved"):
            self._log(f"stop setting refused: {result.get('reason')}")
            return (
                HTTPStatus.SEE_OTHER,
                "/live",
                f"Not saved: {result.get('message', result.get('reason', ''))}",
            )
        self._log(f"stop setting saved: {result.get('pair')} {result.get('distance')}")
        return HTTPStatus.SEE_OTHER, "/live", str(result.get("message", "Saved."))

    def _stop_live(self, *, detail: str, close: bool = True) -> None:
        """Stop the live session and disarm, swallowing nothing a page needs."""

        live = self.live
        if live is None:
            return
        try:
            live.stop_session(reason=detail.replace(" ", "_"), close=close)
        except Exception as exc:
            self._log(f"live stop failed: {type(exc).__name__}")
            try:
                live.disarm(reason="stop_failed")
            except Exception:
                pass

    # -- data workflow -----------------------------------------------------
    def _data_action(self, action: str, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        """Scan, convert, or evaluate -- local files only, never an order."""

        from . import dataflow

        if action == "imports-refresh":
            self.data_result = {"action": "scan", "ok": True}
            self._log("import folder re-scanned")
            return HTTPStatus.SEE_OTHER, "/data", "Import folder re-scanned."

        def field(name: str) -> str:
            raw = form.get(name)
            if isinstance(raw, (list, tuple)):
                raw = raw[0] if raw else ""
            return str(raw if raw is not None else "").strip()

        if self.import_dir is None:
            return (
                HTTPStatus.BAD_REQUEST,
                "/data",
                "This workstation has no import folder configured. Start it with "
                "--imports-dir <folder> to enable the data workflow.",
            )

        try:
            if action == "ticks-convert":
                report = dataflow.convert_tick_export(
                    self.import_dir,
                    name=field("file"),
                    pair=field("pair"),
                    server_offset_minutes=field("server_offset_minutes") or None,
                    server_timezone=field("server_timezone"),
                    interval_seconds=int(field("interval_seconds") or 60),
                )
                self.data_result = {"action": "convert", "ok": True, **report}
                self._log(
                    f"tick export converted: {report['output_file']} "
                    f"({report['bars_written']} bars from {report['tick_count']} ticks)"
                )
                gaps = report.get("coverage", {}).get("empty_windows", 0)
                return (
                    HTTPStatus.SEE_OTHER,
                    "/data",
                    f"Converted {report['source_file']} into {report['output_file']}: "
                    f"{report['bars_written']} bids and asks from "
                    f"{report['tick_count']} ticks, {gaps} empty window(s) reported as "
                    "gaps. Nothing was filled in. Evaluate the canonical file next.",
                )

            # dataset-evaluate
            if self.evaluation_platform_builder is None:
                raise dataflow.DataflowRefused(
                    "evaluation_not_configured",
                    "this workstation was started without an evaluation platform; "
                    "no candidate can be scored here",
                )
            data_class = field("data_class").upper()
            if not data_class:
                raise dataflow.DataflowRefused(
                    "data_class_required",
                    "declare what this file is; AXIOM will not guess a data class",
                )
            if data_class not in self._data_class_choices():
                raise dataflow.DataflowRefused(
                    "data_class_unknown", data_class
                )
            if field("declare") != "yes":
                raise dataflow.DataflowRefused(
                    "declaration_required",
                    "tick this only after confirming the file is data you exported "
                    "yourself; AXIOM does not vouch for it",
                )
            pair = field("pair").upper()
            if not pair:
                raise dataflow.DataflowRefused(
                    "pair_required", "declare which pair this file is for"
                )
            platform, refusal = self.evaluation_platform_builder(pair)
            if platform is None:
                raise dataflow.DataflowRefused(
                    getattr(refusal, "reason", "platform_unavailable"),
                    getattr(refusal, "detail", ""),
                )
            bars, meta = dataflow.load_bars(
                self.import_dir, name=field("file"), spec=platform.spec
            )
            outcome = dataflow.evaluate_dataset(
                platform=platform,
                bars=bars,
                dataset_id=dataflow.dataset_id_for(meta),
                data_class=data_class,
            )
            self.data_result = {
                "action": "evaluate",
                "ok": True,
                "meta": meta,
                **outcome,
            }
            self._log(
                f"evaluation recorded: {meta['pair']} {meta['bars']} bars, "
                f"{len(outcome['selected'])} candidate(s) at SELECTED_FOR_PAPER"
            )
            if outcome["selected"]:
                message = (
                    f"Evaluated {meta['bars']} bars of {meta['pair']} and recorded the "
                    f"evidence. {len(outcome['selected'])} candidate(s) met the "
                    "predeclared criteria on this sample. That is historical evidence, "
                    "not a forecast; the paper runner must still be started by hand."
                )
            else:
                message = (
                    f"Evaluated {meta['bars']} bars of {meta['pair']} and recorded the "
                    "evidence. No candidate met the predeclared criteria, so the paper "
                    "runner stays blocked. The reasons are on the Data & evaluation page."
                )
            return HTTPStatus.SEE_OTHER, "/data", message
        except dataflow.DataflowRefused as exc:
            self.data_result = {"action": action, "ok": False, **exc.audit_view()}
            self._log(f"data action refused: {exc.reason}")
            return (
                HTTPStatus.SEE_OTHER,
                "/data",
                f"Nothing was written or evaluated: {exc.reason}"
                + (f" ({exc.detail})" if exc.detail else ""),
            )
        except (OSError, ValueError) as exc:
            self.data_result = {
                "action": action,
                "ok": False,
                "reason": type(exc).__name__,
                "detail": str(exc),
            }
            self._log(f"data action failed: {type(exc).__name__}")
            return (
                HTTPStatus.SEE_OTHER,
                "/data",
                f"Nothing was written or evaluated: {type(exc).__name__}: {exc}",
            )

    def _data_class_choices(self) -> tuple[str, ...]:
        """The data classes the operator may *declare*, never one AXIOM picks."""

        return (
            "USER_SUPPLIED_HISTORICAL",
            "USER_SUPPLIED_DEMO",
            "USER_SUPPLIED_PRODUCTION",
        )

    def data_view(self) -> dict[str, Any]:
        """Everything the data page shows: files, the last result, and evidence.

        The tooling behind this page is imported *here*, not at module import,
        because importing it pulls in the provider profiles and the conformance
        package, which resolve the synthetic calendar and therefore need a
        time-zone database (Windows ships none unless ``tzdata`` is installed).
        A missing runtime dependency must not turn the home page into a 500:
        every page renders, this one says what is missing and how to install it.
        """

        # Cached for the life of the process.  A failed import leaves some of the
        # chain in ``sys.modules``, so a retry can succeed while the dependency it
        # needed is still missing -- and a warning that disappears on reload is
        # exactly the kind of disagreement this page must not produce.
        unavailable = getattr(self, "_dataflow_error", "")
        if unavailable:
            dataflow = None
        else:
            try:
                from . import dataflow
            except Exception as exc:  # noqa: BLE001 - reported on the page, not raised
                self._log(f"data tools unavailable: {type(exc).__name__}")
                unavailable = str(exc) or type(exc).__name__
                self._dataflow_error = unavailable
                dataflow = None
        if dataflow is None:
            return {
                "configured": False,
                "unavailable_reason": unavailable,
                "import_dir": "",
                "scan_error": "",
                "files": [],
                "tick_files": [],
                "dataset_files": [],
                "data_classes": list(self._data_class_choices()),
                "promoting_classes": [],
                "last": dict(self.data_result),
                "evaluation_available": False,
                "evidence": {"available": False, "reason": "data_tools_unavailable", "rows": []},
            }

        files: list[dict[str, Any]] = []
        scan_error = ""
        if self.import_dir is not None:
            try:
                files = [entry.audit_view() for entry in dataflow.scan(self.import_dir)]
            except OSError as exc:
                scan_error = type(exc).__name__
        return {
            "configured": self.import_dir is not None,
            "unavailable_reason": "",
            "import_dir": str(self.import_dir) if self.import_dir is not None else "",
            "scan_error": scan_error,
            "files": files,
            "tick_files": [item for item in files if item["can_convert"]],
            "dataset_files": [item for item in files if item["can_evaluate"]],
            "data_classes": list(self._data_class_choices()),
            "promoting_classes": list(dataflow.PROMOTING_DATA_CLASSES),
            "last": dict(self.data_result),
            "evaluation_available": self.evaluation_platform_builder is not None,
            "evidence": self.evidence_view(),
        }

    def evidence_view(self) -> dict[str, Any]:
        """The recorded evidence per candidate, read from the research database.

        Read-only and short: the last recorded evaluation for each candidate the
        runner knows about, plus what the runner currently requires.
        """

        if not self.research_db_path:
            return {"available": False, "reason": "no_research_database", "rows": []}
        from pathlib import Path as _Path

        if not _Path(self.research_db_path).exists():
            # Opening the store would create it; a page render must not write.
            return {"available": False, "reason": "no_evidence_recorded_yet", "rows": []}
        try:
            from axiom_forex.database.repository import ForexRepository
            from axiom_forex.paper_runner import evaluation
            from axiom_forex.paper_runner.strategy import STATUS_SELECTED
            from axiom_forex.paper_runner.strategy import candidate_family, status_of

            repository = ForexRepository(self.research_db_path)
            rows = []
            for candidate in candidate_family():
                latest = evaluation.latest_evidence(
                    repository=repository, candidate_id=candidate.candidate_id
                )
                if latest is None:
                    rows.append(
                        {
                            "candidate_id": candidate.candidate_id,
                            "status": "NO_EVIDENCE",
                            "detail": "never evaluated on a dataset you imported",
                        }
                    )
                    continue
                status = status_of(candidate.candidate_id, latest)
                rows.append(
                    {
                        "candidate_id": candidate.candidate_id,
                        "status": status,
                        "selected": status == STATUS_SELECTED,
                        "passed": bool(latest.get("passed")),
                        "failed_criteria": list(latest.get("failed_criteria", [])),
                        "dataset_id": latest.get("dataset_id", ""),
                        "data_class": latest.get("data_class", ""),
                        "evaluated_at": latest.get("evaluated_at", ""),
                        "summary": evaluation.evidence_view(latest),
                    }
                )
            return {"available": True, "reason": "", "rows": rows}
        except Exception as exc:  # a read failure shows as an empty table
            return {
                "available": False,
                "reason": type(exc).__name__,
                "rows": [],
            }

    # -- guided provider setup ---------------------------------------------
    def project_root_path(self) -> Any:
        from pathlib import Path as _Path

        return _Path(self.project_root) if self.project_root else _Path.cwd()

    def provider_setup_file(self) -> Any:
        from axiom_forex.config.provider_setup_wizard import setup_path

        return setup_path(self.project_root_path())

    def provider_setup_view(self) -> dict[str, Any]:
        """What the setup page shows: the terminal's facts, and the file's state."""

        from axiom_forex.config import provider_setup_wizard as wizard

        session = getattr(self.wizard, "session", None)
        facts = wizard.terminal_facts(session)
        path = self.provider_setup_file()
        status: dict[str, Any] = {
            "path": str(path),
            "exists": path.exists(),
            "valid": False,
            "problems": [],
        }
        if path.exists():
            from axiom_forex.config.provider_setup import (
                ProviderSetupError,
                load_provider_setup,
            )

            try:
                setup = load_provider_setup(path)
            except ProviderSetupError as exc:
                status["problems"] = [
                    {
                        "path": exc.reason,
                        "kind": "invalid",
                        "message": wizard.ERROR_HELP.get(
                            exc.reason, f"The runner refused this document: {exc.reason}"
                        ),
                        "field_kind": wizard.OPERATOR,
                    }
                ]
            else:
                status["valid"] = True
                status["summary"] = setup.audit_view()
        return {
            "facts": facts.audit_view(),
            "file": status,
            "fields": [item.audit_view() for item in wizard.FIELDS],
            "list_formats": dict(wizard.LIST_FORMATS),
            "example_path": str(wizard.EXAMPLE_PATH),
            "setup_filename": wizard.SETUP_FILENAME,
            "last": dict(self.data_result) if self.data_result.get("page") == "provider-setup" else {},
            "blockers": self.runner_setup_blockers(
                {"blockers": []}, self.data_view()
            ),
        }

    def _provider_setup_save(self, form: Mapping[str, list[str]]) -> tuple[int, str, str]:
        from axiom_forex.config import provider_setup_wizard as wizard

        def value_of(key: str) -> str:
            """One form value, whether the caller passed a list (HTTP) or a string."""

            raw = form.get(key)
            if isinstance(raw, (list, tuple)):
                raw = raw[0] if raw else ""
            return str(raw if raw is not None else "").strip()

        values = {
            key: value_of(key) for key in form if key not in {"nonce", "overwrite"}
        }
        overwrite = value_of("overwrite") == "yes"
        session = getattr(self.wizard, "session", None)
        payload, problems = wizard.validate(values, session=session)
        if problems:
            self.data_result = {
                "page": "provider-setup",
                "action": "provider-setup-save",
                "ok": False,
                "problems": [item.audit_view() for item in problems],
            }
            self._log(f"provider setup refused: {problems[0].path}")
            return (
                HTTPStatus.SEE_OTHER,
                "/provider-setup",
                f"Nothing was written: {wizard.describe_problems(problems)}",
            )
        path = self.provider_setup_file()
        try:
            written = wizard.write_payload(payload, path, overwrite=overwrite)
        except FileExistsError:
            self.data_result = {
                "page": "provider-setup",
                "action": "provider-setup-save",
                "ok": False,
                "problems": [
                    {
                        "path": "file",
                        "kind": "invalid",
                        "message": (
                            f"{path.name} already exists. Tick 'replace the existing file' "
                            "if you mean to overwrite it."
                        ),
                        "field_kind": "OPERATOR",
                    }
                ],
            }
            return (
                HTTPStatus.SEE_OTHER,
                "/provider-setup",
                f"Nothing was written: {path.name} already exists.",
            )
        except wizard.SetupIncomplete as exc:
            self.data_result = {
                "page": "provider-setup",
                "action": "provider-setup-save",
                "ok": False,
                "problems": exc.audit_view()["problems"],
            }
            return (
                HTTPStatus.SEE_OTHER,
                "/provider-setup",
                "Nothing was written: the document contained a credential field.",
            )
        except OSError as exc:
            self.data_result = {
                "page": "provider-setup",
                "action": "provider-setup-save",
                "ok": False,
                "problems": [
                    {
                        "path": "file",
                        "kind": "invalid",
                        "message": f"The file could not be written ({type(exc).__name__}).",
                        "field_kind": "OPERATOR",
                    }
                ],
            }
            return (
                HTTPStatus.SEE_OTHER,
                "/provider-setup",
                "Nothing was written: the file could not be saved.",
            )
        # The runner reads this path from here on, so a saved file clears the
        # "missing provider setup" blocker without a restart.
        self.provider_setup_path = str(written)
        self.data_result = {"page": "provider-setup", "action": "provider-setup-save", "ok": True}
        self._log(f"provider setup written: {written.name} (valid)")
        return (
            HTTPStatus.SEE_OTHER,
            "/provider-setup",
            f"Saved {written.name}. It is Git-ignored and stays on this machine. Next: "
            "import broker tick history, evaluate a candidate, then start the runner.",
        )

    def _log(self, message: str) -> None:
        line = f"[axiom-workstation] {message}"
        print(line, file=sys.stderr, flush=True)
        if self.on_event is not None:
            try:
                self.on_event(message)
            except Exception:
                pass


class _Handler(BaseHTTPRequestHandler):
    server_version = "AxiomWorkstation"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    app: WorkstationApp  # set on the subclass created by make_server

    # -- helpers -----------------------------------------------------------
    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", csp_header(self.app.allow_framing))
        if not self.app.allow_framing:
            self.send_header("X-Frame-Options", "SAMEORIGIN")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _html(self, status: int, html: str, headers: Mapping[str, str] | None = None) -> None:
        self._send(status, html.encode("utf-8"), "text/html; charset=utf-8", headers)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        print(f"[axiom-workstation] {self.address_string()} {format % args}", file=sys.stderr, flush=True)

    # -- verbs -------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        status, html = self.app.page(parsed.path, parse_qs(parsed.query))
        self._html(int(status), html)

    def do_HEAD(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        status, html = self.app.page(parsed.path, parse_qs(parsed.query))
        self._html(int(status), html)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        prefix = "/actions/"
        if not parsed.path.startswith(prefix):
            self._html(
                HTTPStatus.METHOD_NOT_ALLOWED,
                "<!doctype html><title>405</title><p>This workstation has no writable endpoints.</p>",
                {"Allow": "GET, HEAD"},
            )
            return
        action = parsed.path[len(prefix):].strip("/")
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length > MAX_BODY_BYTES:
            self._html(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "<!doctype html><title>413</title>")
            return
        raw = self.rfile.read(length) if length else b""
        # Declared as form fields only; parse_qs keeps every value as a list and
        # never coerces types.
        form = parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True, strict_parsing=False)
        status, redirect_path, message = self.app.act(action, form)
        if status in (HTTPStatus.SEE_OTHER, HTTPStatus.FOUND):
            # Message travels in a header-free way: we redirect to a page that
            # re-reads state, and the "what just happened" line is shown by the
            # destination page's own state. Keeps the URL free of query strings.
            self._send(int(status), b"", "text/plain; charset=utf-8", {"Location": redirect_path})
            return
        ctx = self.app._context("overview", "Request refused", notice="")
        route = GET_ROUTES.get(redirect_path)
        back = (
            f"<a class='btn' href='{escape(redirect_path)}'>Back to {escape(route[1])}</a>"
            if route is not None
            else "<a class='btn' href='/'>Back to the workstation</a>"
        )
        self._html(
            int(status),
            render_message(
                ctx,
                tone="error",
                title="Request refused",
                message=message,
                actions=back,
            ),
        )

    def do_PUT(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_PATCH(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_DELETE(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def _method_not_allowed(self) -> None:
        self._html(
            HTTPStatus.METHOD_NOT_ALLOWED,
            "<!doctype html><title>405</title><p>This workstation has no writable endpoints.</p>",
            {"Allow": "GET, HEAD"},
        )


class WorkstationServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], app: WorkstationApp) -> None:
        handler = type("BoundHandler", (_Handler,), {"app": app})
        super().__init__(address, handler)
        self.app = app


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def make_server(
    app: WorkstationApp,
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    allow_remote: bool = False,
) -> WorkstationServer:
    """Bind a loopback server.

    ``allow_remote`` exists only so a simulated session can be previewed from
    another machine in a development sandbox.  The launcher refuses to set it for
    a real terminal session, so a live session is never reachable off-host.
    """

    if host not in LOOPBACK_HOSTS and not allow_remote:
        raise ValueError("the workstation only binds to a loopback address")
    return WorkstationServer((host, port), app)


__all__ = [
    "CONFIRM_REFUSALS",
    "CREDENTIAL_FIELDS",
    "csp_header",
    "GET_ROUTES",
    "LOOPBACK_HOSTS",
    "POST_ACTIONS",
    "WorkstationApp",
    "WorkstationServer",
    "make_server",
]
