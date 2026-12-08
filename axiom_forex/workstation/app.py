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
    the runner uses, so a saved file is one the runner accepts. It is separate
    from the MT5 connection profile and refuses credential fields.
``POST /actions/{mode-paper,mode-live}``
    The execution-mode switch, and the whole of it. Both modes are always on
    offer. ``mode-paper`` is immediate and unconditional. ``mode-live`` requires
    the typed confirmation phrase and the signature of the account connected
    right now -- and it sends no order, connects nothing, and arms nothing.
    Changing modes is not a trade, and nothing a preflight reports can take the
    switch away; those checks refuse orders, with their reasons, further down.

Anything else is a 405/404. There is no JSON API, no generic order endpoint,
and no background timer. The legacy `switch-configured-account` POST name is an
explicit refusal only: Setup instructs the operator to change accounts inside
MetaTrader 5 and never invokes a browser-triggered account switch. The LIVE
arming actions exist only on the /live route and are guarded by the live workflow
and the exact typed-intent bridge; they are not reachable from any paper page. A
request renders the current state and then the process waits. Nothing polls or
reconnects.

Setup is not a credential boundary. Its Attach request has no server, account,
or password value: it opens only the selected already-running terminal, reads its
existing identity, displays a mask, and requires a separate confirmation before
writing a first non-secret profile. It never calls MT5 login, reads/writes vault
material, changes an account, arms execution, or places an order.
"""

from __future__ import annotations

import secrets
import sys
import threading
from dataclasses import dataclass, field, replace
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, urlparse

from app.audit.log import sanitize_audit_value

from ..brokers.mt5.terminal import mt5_failure_diagnostic
from ..brokers.mt5.terminals import (
    MT5TerminalChoiceRefused,
    discovery_report,
    resolve as resolve_terminal_choice,
)
from ..config.mt5 import (
    MT5ExecutionMode,
    MT5Settings,
    mask_account_login,
    write_settings_file,
)
from .context import PaperSnapshot, PageContext, build_context, read_paper_snapshot
from .mode import (
    REASON_SESSION_ENDED,
    ExecutionModeController,
    build_controller,
    default_mode_view,
)
from axiom_forex.paper_runner.accounting import write_capital
from .paper_account import paper_root, read_paper_account
from .preflight import LivePreflight, StrategyBinding, facts_from
from .probes import TerminalCandidate as EnvironmentTerminalCandidate
from .setup import SetupWizard
from .session import ConnectionRefused, ExistingSessionIdentity, MT5ObservationSource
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
#:     Setup's Connect form is a two-phase existing-session attach/confirmation
#:     boundary, while the ordinary button remains an attach/preview action;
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
#: A generic account-switch surface remains absent by construction. The legacy
#: ``switch-configured-account`` name remains only to return an explicit
#: attach-only refusal; no Setup POST can invoke MT5 login or change an account.
#: Note what the mode actions do *not* do: they never connect, never arm, never
#: submit, and never touch the account. Switching modes cannot place an order.
POST_ACTIONS: frozenset[str] = frozenset(
    {
        "connect",
        "disconnect",
        # Choosing which already-running MT5 terminal to attach to. It records the
        # choice and connects nothing; Connect is still the only thing that opens
        # a session, and the choice is refused while one is open.
        "select-terminal",
        "clear-terminal",
        # Retained only so stale local forms receive an explicit attach-only
        # refusal. It never calls MT5 login or changes an account.
        "switch-configured-account",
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


#: Credential- and browser-profile-shaped fields rejected by every action.
#: Setup no longer has an exception: it attaches only to the account MT5 already
#: has open, so a browser cannot smuggle in a server, identity, password, vault,
#: or profile declaration and have it ignored by an ordinary Connect request.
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
        # Former Setup fields are explicitly credential/account/profile-shaped
        # too. They must never fall through to ordinary Connect and be ignored.
        "mt5_password",
        "mt5_account_number",
        "mt5_server",
        "mt5_profile_mode",
        "remember_password",
    }
)

#: Exact non-secret fields the two-phase Setup attach flow may carry. A browser
#: cannot declare an account/server, request a login, or choose a profile mode:
#: Attach reads the selected terminal, and Confirm persists only that readback.
SETUP_ATTACH_FIELDS: frozenset[str] = frozenset(
    {"nonce", "setup_intent", "attach_confirmation"}
)

#: Recognized only so old credential/profile form posts are rejected by the
#: attach validator instead of being treated as an ordinary Connect request.
_RETIRED_SETUP_CONNECT_FIELDS: frozenset[str] = frozenset(
    {"mt5_server", "mt5_account_number", "mt5_profile_mode", "mt5_password", "remember_password"}
)

#: Kept as the common recognizer for POST routing. Only
#: :data:`SETUP_ATTACH_FIELDS` passes the attach action's exact validation.
SETUP_CONNECT_FIELDS: frozenset[str] = SETUP_ATTACH_FIELDS | _RETIRED_SETUP_CONNECT_FIELDS

MAX_BODY_BYTES = 64 * 1024


def _setup_initialize_diagnostic(error: Mapping[str, Any]) -> dict[str, Any]:
    """Return the one safe API diagnostic that Setup may render or log.

    The terminal wrapper creates a bounded diagnostic from ``last_error()``.
    Rebuild it here rather than trusting an arbitrary session mapping, so neither
    a raw path nor credential-shaped text can escape through an unexpected source.
    """

    if str(error.get("reason") or "") != "mt5_initialize_refused":
        return {}
    raw = error.get("diagnostic")
    if not isinstance(raw, Mapping) or str(raw.get("operation") or "") != "initialize":
        return {}
    return mt5_failure_diagnostic(
        "initialize", raw.get("code"), raw.get("message")
    ).audit_view()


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


def _has_open_items(value: Any) -> bool:
    """Treat an unreadable/typed position count conservatively but predictably."""

    if isinstance(value, Mapping):
        return bool(value)
    if isinstance(value, (list, tuple, set, frozenset)):
        return bool(value)
    if isinstance(value, bool):
        return value
    try:
        return int(value or 0) > 0
    except (TypeError, ValueError):
        return bool(value)


@dataclass(frozen=True)
class _PendingSetupAttach:
    """One local attach read awaiting an operator's explicit confirmation.

    The raw login is deliberately private and excluded from ``repr``. It exists
    only for exact equality checks during the immediately following confirmation;
    every UI model uses :meth:`view`, which carries a fixed mask instead.
    """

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
    #: The local non-secret MT5 profile document.  The launcher passes the path
    #: it was started with; bare tests may leave it unset and get an explicit
    #: refusal instead of writing beside an arbitrary working directory.
    settings_path: Any = None
    #: Test injection points for the local Setup flow. Production leaves these
    #: empty and uses the official MT5 module plus the Windows process probe for
    #: attach-only identity readback; Setup has no credential-vault path.
    setup_source_factory: Callable[[MT5Settings], Any] | None = None
    mt5_module: Any = None
    terminal_process_lister: Any = None
    terminal_title_lookup: Any = None
    #: The launcher supplies this opaque hook for fresh profile-bound paper and
    #: LIVE wiring. It runs only after Setup has replaced the observation source
    #: and retired all old authority; the browser layer never constructs an adapter.
    setup_runtime_rebuilder: Callable[[MT5Settings], None] | None = None
    #: Process-lifetime-only selected terminal before a profile exists. It is a
    #: private key containing the current pid/path evidence, never written to
    #: settings or rendered in a browser view.
    setup_terminal_key: str = ""
    #: Browser-facing selection tokens map to private pid/path keys only in this
    #: workstation process. A form therefore never carries a raw local path.
    _setup_terminal_tokens: dict[str, str] = field(default_factory=dict, init=False, repr=False)
    _setup_terminal_token_by_key: dict[str, str] = field(
        default_factory=dict, init=False, repr=False
    )
    #: A successful path-bound attach read that has not yet been confirmed. The
    #: raw login stays private to this process and is never put in setup_result,
    #: a view, an audit record, a URL, or a settings document before confirmation.
    setup_pending_attach: _PendingSetupAttach | None = field(default=None, repr=False)
    #: The latest safe (masked) identity readback, including a mismatch refusal.
    setup_observed_identity: dict[str, Any] = field(default_factory=dict)
    setup_result: dict[str, Any] = field(default_factory=dict)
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
            # Unknown paths get the current workstation shell plus the dedicated
            # unavailable-route renderer. They never borrow an operational page
            # such as Start or Overview as an implicit fallback.
            ctx = self._context("unavailable", "Route unavailable", path=path)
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

    def _terminal_choice_token(self, raw_key: Any) -> str:
        """Return an opaque browser token for one private pid/path selection key."""

        key = str(raw_key or "")
        if not key:
            return ""
        selection_token = self._setup_terminal_token_by_key.get(key)
        if selection_token:
            return selection_token
        selection_token = "terminal-" + secrets.token_urlsafe(12)
        while selection_token in self._setup_terminal_tokens:
            selection_token = "terminal-" + secrets.token_urlsafe(12)
        self._setup_terminal_tokens[selection_token] = key
        self._setup_terminal_token_by_key[key] = selection_token
        return selection_token

    def _raw_terminal_choice_key(self, token: Any) -> str:
        """Resolve a browser token without accepting a raw path-shaped fallback."""

        return str(self._setup_terminal_tokens.get(str(token or ""), "") or "")

    @staticmethod
    def _private_terminal_candidate(candidate: Any) -> dict[str, Any]:
        """Build in-process selection evidence; never return it to a browser."""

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
        """Render only label/PID/state evidence, never a local executable path."""

        item = dict(candidate or {})
        raw_key = str(item.get("key") or "")
        processes = tuple(item.get("processes") or ())
        return {
            "key": self._terminal_choice_token(raw_key),
            "label": str(item.get("label") or item.get("folder") or "MetaTrader 5"),
            "folder": str(item.get("folder") or ""),
            "pid": int(item.get("pid") or 0),
            "state": str(item.get("state") or "unknown"),
            "ambiguous": bool(item.get("ambiguous")),
            "path_known": bool(item.get("path_known", False)),
            "selectable": bool(item.get("selectable")),
            # The view needs only a running-count signal; individual process
            # paths and their normalized keys stay inside discovery/session code.
            "process_count": len(processes),
        }

    def terminal_choice_view(self) -> dict[str, Any]:
        """Installed/running terminal evidence for Setup, without connecting.

        A fresh workstation may have no settings document yet, so discovery must
        not depend on an already-configured ``MT5ObservationSource``.  In that
        state this method reads the same Windows process table directly and keeps
        the selected pid/path key in memory only.  Once settings exist, the source
        owns the choice as before.  Neither branch launches, closes, signs in to,
        or otherwise changes a terminal.
        """

        session = self.wizard.session
        source = getattr(session, "source", None)
        kind = str(getattr(source, "kind", "") or "")
        configured_path = str(getattr(self.settings, "terminal_path", "") or "")
        if kind == "LIVE_TERMINAL":
            reader = getattr(source, "terminals", None)
            if callable(reader):
                try:
                    payload = dict(reader() or {})
                except Exception as exc:
                    payload = {
                        "candidates": [],
                        "errors": [
                            {"reason": "mt5_terminal_probe_failed", "detail": type(exc).__name__}
                        ],
                    }
            else:
                payload = {"candidates": [], "errors": []}
            # ``terminals()`` intentionally returns safe presentation records.
            # Keep the live source's private candidate objects only long enough
            # to mint browser tokens and resolve a later selection POST.
            private_candidates = tuple(getattr(source, "_candidates", ()) or ())
            if private_candidates:
                payload["candidates"] = [
                    self._private_terminal_candidate(item) for item in private_candidates
                ]
            payload["selected_key"] = str(
                payload.get("selected_key")
                or getattr(source, "selected_terminal_key", lambda: "")()
                or ""
            )
        elif kind == "SIMULATED":
            payload = {"candidates": [], "errors": [], "selected_key": ""}
        else:
            try:
                report = discovery_report(
                    configured_path=configured_path,
                    process_lister=self.terminal_process_lister,
                    title_lookup=self.terminal_title_lookup,
                )
                payload = {
                    "candidates": [
                        self._private_terminal_candidate(item)
                        for item in report["candidates"]
                    ],
                    "errors": [item.audit_view() for item in report["errors"]],
                    "selected_key": self.setup_terminal_key,
                }
            except Exception as exc:
                payload = {
                    "candidates": [],
                    "errors": [
                        {"reason": "mt5_terminal_probe_failed", "detail": type(exc).__name__}
                    ],
                    "selected_key": self.setup_terminal_key,
                }
        # Discovery/session code keeps private pid/path keys so it can bind and
        # revalidate a process. The browser gets only random selection tokens and
        # safe label/PID/state facts; raw executable paths and normalized keys are
        # never serialized into a page, form, result, or diagnostic.
        raw_candidates = tuple(payload.get("candidates") or ())
        raw_selected_key = str(payload.get("selected_key") or "")
        candidates = tuple(
            self._safe_terminal_candidate(dict(candidate or {}))
            for candidate in raw_candidates
        )
        installed: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        for raw_candidate, candidate in zip(raw_candidates, candidates):
            item = dict(raw_candidate or {})
            private_key = str(item.get("path_key") or item.get("executable_path") or "")
            if private_key and private_key not in seen_paths:
                seen_paths.add(private_key)
                installed.append(
                    {
                        "label": str(candidate.get("folder") or candidate.get("label") or "MetaTrader 5"),
                        "state": "running" if int(candidate.get("process_count") or 0) else "not running",
                        "source": "running-terminal-discovery",
                    }
                )
        for candidate in tuple(getattr(self.wizard.environment, "terminal_candidates", ()) or ()):
            if not bool(getattr(candidate, "exists", False)):
                continue
            raw_path = str(getattr(candidate, "path", "") or "")
            path_key = raw_path.replace("\\", "/").lower()
            if path_key in seen_paths:
                continue
            seen_paths.add(path_key)
            folder = raw_path.replace("\\", "/").rsplit("/", 2)
            label = folder[-2] if len(folder) >= 2 else "MetaTrader 5"
            installed.append(
                {
                    "label": label or "MetaTrader 5",
                    "state": "not running",
                    "source": str(getattr(candidate, "origin", "machine-check")),
                }
            )
        payload["candidates"] = candidates
        payload["installed"] = tuple(installed)
        payload["running"] = tuple(
            item for item in candidates if int(dict(item).get("process_count") or 0) > 0
        )
        payload["selected_key"] = self._terminal_choice_token(raw_selected_key)
        payload["errors"] = tuple(payload.get("errors") or ())
        # These fields carry raw paths in low-level discovery reports. The Setup
        # page has no need for either fact once candidate state is rendered.
        payload.pop("configured_path", None)
        payload.pop("ambiguous_paths", None)
        return payload

    def mt5_setup_view(self, terminal_choice: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """The safe, non-secret read model for Setup's attach/confirm flow."""

        choice = dict(terminal_choice or self.terminal_choice_view())
        current = self.settings if isinstance(self.settings, MT5Settings) else None
        source = getattr(self.wizard.session, "source", None)
        # App-owned observation takes precedence because it may describe a
        # refused mismatch. It is already masked; no raw login is copied from a
        # source or pending state into this browser-facing model.
        observation = dict(self.setup_observed_identity or {})
        if not observation:
            observation = dict(getattr(source, "attach_observation", {}) or {})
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
            "simulation": bool(self.wizard.simulated),
        }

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
        # Setup is deliberately the one place that reads terminal-process evidence.
        # Build it once: the installed/running split and the attach form must refer
        # to the same process-table snapshot, never two racing snapshots.
        terminal_choice = self.terminal_choice_view() if page == "setup" else {}
        mt5_setup = self.mt5_setup_view(terminal_choice) if page == "setup" else {}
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
                "terminal_choice": terminal_choice,
                # In-app attach/profile state and selected-running-terminal
                # evidence. It contains only masked identity readback: no password,
                # vault entry name, terminal path, or full account number.
                "mt5_setup": mt5_setup,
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
        # Setup is attach-only. Its small field set can reach ``connect`` only
        # for the two-phase read/confirmation validator below; credential and
        # browser-declared account fields remain refused before any value is
        # inspected, including on Setup itself.
        setup_connect = action == "connect" and self._setup_form_present(form)
        generic_credentials = set(form) & CREDENTIAL_FIELDS
        setup_fields = (set(form) - {"nonce"}) & (SETUP_CONNECT_FIELDS - {"nonce"})
        if setup_connect:
            if generic_credentials:
                return (
                    HTTPStatus.BAD_REQUEST,
                    "/setup",
                    "this action does not accept server, account, credential, vault, or profile fields; Setup attaches only to the account already open in MetaTrader 5",
                )
        elif generic_credentials:
            return (
                HTTPStatus.BAD_REQUEST,
                "/setup",
                "this form must not carry credentials, browser-declared server/account, vault data, or profile values; Setup attaches only to the account already open in MetaTrader 5",
            )
        elif setup_fields:
            return (
                HTTPStatus.BAD_REQUEST,
                "/setup",
                "Setup connection fields are accepted only by the explicit Setup Connect action.",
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
        """Record one currently-running MT5 terminal; never connect or log in.

        The pre-profile branch is intentionally just as strict as the configured
        source branch: it resolves a fresh process report, declines unknown or
        duplicate paths, and retains only the pid/path key for this process.
        """

        session = self.wizard.session
        source = getattr(session, "source", None)
        kind = str(getattr(source, "kind", "") or "")
        if kind == "SIMULATED":
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "Terminal selection is unavailable in the offline simulator. Use a real Windows MetaTrader 5 workstation.",
            )
        if session.connected:
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "Disconnect before changing the selected terminal. AXIOM never swaps a process under an open session.",
            )
        chooser = getattr(source, "select_terminal", None)
        clearer = getattr(source, "clear_terminal_choice", None)
        if action == "clear-terminal":
            try:
                if callable(clearer):
                    clearer()
                self.setup_terminal_key = ""
                self.setup_pending_attach = None
                self.setup_observed_identity = {}
            except Exception as exc:
                reason = str(getattr(exc, "reason", "") or type(exc).__name__)
                self._log(f"terminal choice not cleared: {reason}")
                return HTTPStatus.CONFLICT, "/setup", f"Choice not cleared: {reason}."
            self._log("terminal choice cleared")
            return (
                HTTPStatus.SEE_OTHER,
                "/setup",
                "Choice cleared. Select one currently running terminal before attaching its existing MT5 session.",
            )
        selection_token = str((form.get("terminal_key") or [""])[0])
        key = self._raw_terminal_choice_key(selection_token)
        if not key:
            self._log("terminal choice refused: mt5_terminal_not_listed")
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "Terminal not selected: mt5_terminal_not_listed. Reload Setup and choose a currently listed terminal.",
            )
        if callable(chooser):
            try:
                chooser(key)
            except Exception as exc:
                reason = str(getattr(exc, "reason", "") or type(exc).__name__)
                self._log(f"terminal choice refused: {reason}")
                return HTTPStatus.CONFLICT, "/setup", f"Terminal not selected: {reason}."
            self.setup_terminal_key = str(getattr(source, "selected_terminal_key", lambda: "")() or key)
        else:
            try:
                report = discovery_report(
                    configured_path=str(getattr(self.settings, "terminal_path", "") or ""),
                    process_lister=self.terminal_process_lister,
                    title_lookup=self.terminal_title_lookup,
                )
                errors = tuple(report.get("errors") or ())
                if errors:
                    first = errors[0]
                    raise ConnectionRefused(
                        str(getattr(first, "reason", "") or "mt5_terminal_probe_failed"),
                        str(getattr(first, "detail", "") or ""),
                    )
                selected = resolve_terminal_choice(tuple(report["candidates"]), key)
                if selected is None:
                    raise ConnectionRefused("mt5_terminal_not_listed")
                self.setup_terminal_key = f"{selected.path_key}#{int(selected.pid or 0)}"
            except (MT5TerminalChoiceRefused, ConnectionRefused) as exc:
                reason = str(getattr(exc, "reason", "") or type(exc).__name__)
                self._log(f"terminal choice refused: {reason}")
                return HTTPStatus.CONFLICT, "/setup", f"Terminal not selected: {reason}."
            except Exception as exc:
                self._log(f"terminal choice refused: {type(exc).__name__}")
                return HTTPStatus.CONFLICT, "/setup", "Terminal not selected: mt5_terminal_probe_failed."
        # Selection is process-bound evidence. Even reselecting the same row
        # gets a fresh process-table observation, so any prior attach read must
        # be confirmed only after a new Attach click.
        self.setup_pending_attach = None
        self.setup_observed_identity = {}
        self._log("running terminal selected for Setup")
        return (
            HTTPStatus.SEE_OTHER,
            "/setup",
            "Terminal selected. Saving a profile or connecting still requires an explicit next click; nothing was started, closed, or armed.",
        )

    def _setup_form_present(self, form: Mapping[str, list[str]]) -> bool:
        return bool((set(form) - {"nonce"}) & (SETUP_CONNECT_FIELDS - {"nonce"}))

    def _setup_selected_terminal_key(self) -> str:
        source = getattr(self.wizard.session, "source", None)
        getter = getattr(source, "selected_terminal_key", None)
        if callable(getter):
            try:
                value = str(getter() or "")
            except Exception:
                value = ""
            if value:
                return value
        return str(self.setup_terminal_key or "")

    def _setup_source(self, settings: MT5Settings) -> MT5ObservationSource:
        """One read-only MT5 source for a profile saved through Setup."""

        if self.setup_source_factory is not None:
            source = self.setup_source_factory(settings)
        else:
            source = MT5ObservationSource(
                settings=settings,
                module=self.mt5_module,
                process_lister=self.terminal_process_lister,
                title_lookup=self.terminal_title_lookup,
            )
        if not isinstance(source, MT5ObservationSource):
            raise TypeError("mt5_setup_source_invalid")
        return source

    def _settings_change_blocker(self) -> str:
        """Refuse a profile replacement while any runtime owns prior-profile state.

        A profile picks both a terminal process and account identity.  A stopped
        worker can still own a paper book, prepared one-shot stack, or account
        binding, so "not running" alone is not enough evidence that it is safe to
        replace. An unreadable status is intentionally a blocker, never an empty
        state inferred from an exception.
        """

        if self.wizard.session.connected:
            return "Disconnect before changing the connection profile."
        try:
            runner = dict(self.runner.view() or {}) if self.runner is not None else {}
            if runner.get("running") or str(runner.get("state") or "").upper() in {
                "STARTING", "RUNNING", "PAUSED", "PREPARING"
            }:
                return "Stop the paper runner before changing the connection profile."
            if _has_open_items(runner.get("positions") or runner.get("open_positions")):
                return "Resolve the paper runner's open positions before changing the connection profile."

            if self.catalog is not None:
                catalog = dict(self.catalog.paper_view() or {})
                snapshot = dict(catalog.get("snapshot") or {})
                if catalog.get("running") or snapshot.get("running"):
                    return "Stop the catalog PAPER session before changing the connection profile."
                if _has_open_items(snapshot.get("positions")):
                    return "Resolve catalog PAPER positions before changing the connection profile."
                recovery = snapshot.get("recovery")
                if isinstance(recovery, Mapping) and recovery and recovery.get("ok") is not True:
                    return "Resolve catalog PAPER recovery before changing the connection profile."
                evaluation = (
                    dict(self.catalog.view() or {}).get("evaluation")
                    if hasattr(self.catalog, "view")
                    else {}
                )
                if isinstance(evaluation, Mapping) and evaluation.get("running"):
                    return "Wait for the catalog evaluation to finish before changing the connection profile."

            if self.autopilot is not None:
                autopilot = dict(self.autopilot.status() or {})
                if autopilot.get("running") or str(autopilot.get("state") or "").upper() in {
                    "PREPARING", "STARTING", "RUNNING", "PAUSED"
                }:
                    return "Stop the PAPER command center before changing the connection profile."
                if _has_open_items(autopilot.get("positions") or autopilot.get("open_positions")):
                    return "Resolve command-center PAPER positions before changing the connection profile."
                stored_book = dict(autopilot.get("stored_book") or {})
                if _has_open_items(stored_book.get("positions") or stored_book.get("open")) or stored_book.get("blocked"):
                    return "Resolve the stored command-center PAPER book before changing the connection profile."

            if self.scalper_paper is not None:
                scalper_paper = dict(self.scalper_paper.status() or {})
                if (
                    str(scalper_paper.get("state") or "").upper()
                    in {"STARTING", "RUNNING", "PAUSED", "RECOVERY_REQUIRED"}
                    or scalper_paper.get("recovery")
                    or _has_open_items(scalper_paper.get("open_positions"))
                ):
                    return "Stop AX-SCALPER PAPER and resolve its recovery before changing the connection profile."

            if self.autopilot_live is not None:
                handoff = dict(self.autopilot_live.status() or {})
                if handoff.get("running") or handoff.get("next_signal_sends_real_order"):
                    return "Stop the LIVE handoff before changing the connection profile."

            autonomous = self.scalper_autonomous_view()
            if autonomous.get("available") and (
                _has_open_items(autonomous.get("open_positions"))
                or autonomous.get("owner_open")
                or autonomous.get("pending_submission")
                or autonomous.get("order_sending")
                or str(autonomous.get("state") or "")
                in {"ARMED", "RUNNING", "PAUSED", "RECOVERY_REQUIRED", "UNAVAILABLE"}
            ):
                return "Resolve or stop AX-SCALPER LIVE before changing the connection profile."

            if self.live is not None:
                summary = dict(self.live.summary() or {})
                if (
                    summary.get("armed")
                    or summary.get("next_signal_sends_real_order")
                    or summary.get("session_running")
                    or getattr(self.live, "session", None) is not None
                ):
                    return "Disarm, stop, and close the LIVE workflow before changing the connection profile."
                bridge = getattr(self.live, "scalper_bridge", None)
                loader = getattr(bridge, "stack_loader", None) if bridge is not None else None
                if bool(getattr(bridge, "_stack_prepared", False)) or getattr(loader, "_owner_host", None) is not None:
                    return "Close the prepared AX-SCALPER LIVE owner before changing the connection profile."
        except Exception:
            return "Execution status is unreadable. Stop and verify every runner before changing the connection profile."
        return ""

    def _refresh_setup_environment(self, settings: MT5Settings) -> None:
        """Make the wizard reflect a profile just saved through this process."""

        environment = self.wizard.environment
        candidates = list(getattr(environment, "terminal_candidates", ()) or ())
        known = {str(getattr(item, "path", "")).replace("\\", "/").lower() for item in candidates}
        key = str(settings.terminal_path).replace("\\", "/").lower()
        if key not in known:
            candidates.insert(
                0,
                EnvironmentTerminalCandidate(
                    path=str(settings.terminal_path), exists=True, origin="settings"
                ),
            )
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
        """Release every old-profile owner before the profile file can change.

        The caller has already proved all work is idle. This method still closes
        idle hosts rather than merely dropping references: a stopped owner can
        retain a terminal, paper stack, signed approval cache, or selected-process
        binding. Any failure refuses the profile replacement before the new
        document is written, leaving the old object reachable for diagnosis.
        """

        old_live = self.live
        if old_live is not None:
            invalidator = getattr(old_live, "invalidate_for_profile_replacement", None)
            try:
                if callable(invalidator):
                    outcome = invalidator()
                    if outcome is False or (
                        isinstance(outcome, Mapping) and outcome.get("ok") is False
                    ):
                        # LiveTrading deliberately exposes only a small allowlist
                        # of stage identifiers here. Do not surface arbitrary
                        # adapter/audit exception text in a Setup response.
                        reason = str(
                            getattr(old_live, "profile_retirement_reason", "") or ""
                        )
                        allowed = {
                            "profile_autonomous_shutdown_unavailable",
                            "profile_live_session_shutdown_unavailable",
                            "profile_bridge_invalidation_unavailable",
                            "profile_authority_runtime_clear_unavailable",
                            "profile_authority_epoch_unavailable",
                            "profile_authority_audit_unavailable",
                            "profile_authority_disarm_unavailable",
                            "profile_mode_reset_unavailable",
                        }
                        return reason if reason in allowed else "profile_authority_invalidation_unavailable"
                else:
                    self._stop_live(detail="setup profile changed", close=True)
                disconnect = getattr(old_live, "disconnect", None)
                if callable(disconnect):
                    disconnect(reason="setup_profile_changed")
            except Exception:
                # The exact exception may contain a SQLite path, a terminal
                # identity, or implementation-specific text. Preserve only a
                # stable failure category in the operator-visible result.
                return "profile_authority_invalidation_unavailable"

        for name, owner, method, kwargs in (
            ("paper_runner", self.runner, "close", {}),
            ("catalog", self.catalog, "stop", {}),
            ("paper_command_center", self.autopilot, "stop", {"reason": "setup_profile_changed"}),
            ("scalper_paper", self.scalper_paper, "stop", {}),
        ):
            if owner is None:
                continue
            closer = getattr(owner, method, None)
            if not callable(closer):
                continue
            try:
                outcome = closer(**kwargs)
            except Exception:
                return f"profile_{name}_shutdown_unavailable"
            if isinstance(outcome, Mapping) and outcome.get("ok") is False:
                return f"profile_{name}_shutdown_unavailable"
            if bool(getattr(owner, "alive", False)):
                return f"profile_{name}_shutdown_unavailable"

        if self.mode is not None:
            try:
                self.mode.set_paper(detail="setup connection profile changed")
            except Exception:
                return "profile_mode_reset_unavailable"

        # The old source will be replaced with a freshly revalidated choice below.
        # Clearing its in-memory choice makes it impossible for an old adapter or
        # discarded host to retain a process binding after the replacement.
        old_source = getattr(self.wizard.session, "source", None)
        clear_choice = getattr(old_source, "clear_terminal_choice", None)
        if callable(clear_choice):
            try:
                clear_choice()
            except Exception:
                return "profile_terminal_binding_clear_unavailable"
        self.setup_terminal_key = ""

        # No old view/result/owner survives to the new terminal. New components
        # are supplied only by the launcher's fresh-profile hook below.
        self.live = None
        self.runner = None
        self.strategies = None
        self.research = None
        self.catalog = None
        self.autopilot = None
        self.scalper_paper = None
        self.autopilot_live = None
        self.kronos = None
        self.evaluation_platform_builder = None
        self.live_result = {}
        self.strategies_result = {}
        self.research_result = {}
        self.catalog_result = {}
        self.catalog_audit = {}
        self.autopilot_result = {}
        self.scalper_paper_result = {}
        self.scalper_live_result = {}
        self.autopilot_live_result = {}
        self.demo_test_result = {}
        self.kronos_result = {}
        self.data_result = {}
        self.setup_pending_attach = None
        self.setup_observed_identity = {}
        self.wizard.reset_for_profile_change()
        return ""

    def _rebuild_profile_runtime(self, settings: MT5Settings) -> str:
        """Build fresh profile-bound owners only after source replacement succeeds."""

        rebuilder = self.setup_runtime_rebuilder
        if rebuilder is None:
            return ""
        try:
            rebuilder(settings)
        except Exception as exc:
            # A partial rebuild is no better than stale wiring. Leave every
            # profile-bound owner absent and PAPER until an operator restarts or
            # saves a fresh profile again.
            self.live = None
            self.runner = None
            self.strategies = None
            self.research = None
            self.catalog = None
            self.autopilot = None
            self.scalper_paper = None
            self.autopilot_live = None
            self.kronos = None
            self.evaluation_platform_builder = None
            self._log(f"profile runtime rebuild unavailable: {type(exc).__name__}")
            return "profile_runtime_rebuild_unavailable"
        return ""

    def _setup_selected_running_terminal(self) -> tuple[str, Any]:
        """Resolve the in-memory selection against fresh process evidence."""

        terminal_key = self._setup_selected_terminal_key()
        if not terminal_key:
            raise ConnectionRefused(
                "mt5_terminal_selection_required",
                "no selected running terminal",
                "Select one currently running terminal first. AXIOM will not guess a process or start a terminal.",
            )
        source = getattr(self.wizard.session, "source", None)
        report = discovery_report(
            configured_path="",
            process_lister=(
                self.terminal_process_lister
                if self.terminal_process_lister is not None
                else getattr(source, "process_lister", None)
            ),
            title_lookup=(
                self.terminal_title_lookup
                if self.terminal_title_lookup is not None
                else getattr(source, "title_lookup", None)
            ),
        )
        errors = tuple(report.get("errors") or ())
        if errors:
            first = errors[0]
            raise ConnectionRefused(
                str(getattr(first, "reason", "") or "mt5_terminal_probe_failed"),
                str(getattr(first, "detail", "") or ""),
            )
        selected = resolve_terminal_choice(tuple(report["candidates"]), terminal_key)
        if selected is None:
            raise ConnectionRefused("mt5_terminal_not_listed")
        return terminal_key, selected

    def _observe_setup_existing_identity(
        self, terminal_key: str, selected: Any
    ) -> ExistingSessionIdentity:
        """Use a disposable source to read (not adopt) the selected MT5 identity."""

        current = self.settings if isinstance(self.settings, MT5Settings) else None
        if current is None:
            # This is an inert construction seed only. The attach-only source
            # creates an MT5AttachTarget for its API call, so these values are
            # never passed to MT5, never rendered, and never persisted.
            seed = MT5Settings(
                terminal_path=str(selected.executable_path),
                server="AXIOM_ATTACH_ONLY",
                account_login=1,
                mode=MT5ExecutionMode.OBSERVE_ONLY,
            )
        else:
            # Retain the current timeout and non-identity defaults, but narrow
            # the disposable source to the process the operator just selected.
            seed = replace(current, terminal_path=str(selected.executable_path))
        source = self._setup_source(seed)
        try:
            source.select_terminal(terminal_key)
            observer = getattr(source, "observe_existing_selected_identity", None)
            if not callable(observer):
                raise ConnectionRefused(
                    "mt5_attach_unavailable",
                    "the selected terminal source has no attach-only identity reader",
                    "Restart the workstation and attach again; AXIOM will not fall back to a login request.",
                )
            identity = observer()
            if not isinstance(identity, ExistingSessionIdentity):
                raise ConnectionRefused(
                    "mt5_attach_unavailable",
                    "the attach-only identity reader returned no verified identity",
                    "Restart the workstation and attach again; AXIOM will not guess an account.",
                )
            return identity
        finally:
            # The observer itself releases its temporary MT5 session. Repeat the
            # best-effort disconnect here so a custom test source cannot retain a
            # pre-confirmation terminal attachment accidentally.
            try:
                source.disconnect()
            except Exception:
                pass

    @staticmethod
    def _attach_key(selected: Any) -> str:
        return f"{str(getattr(selected, 'path_key', '') or '')}#{int(getattr(selected, 'pid', 0) or 0)}"

    @staticmethod
    def _identity_matches_settings(identity: ExistingSessionIdentity, settings: MT5Settings) -> bool:
        return (
            int(identity.account_login) == int(settings.account_login)
            and str(identity.server) == str(settings.server)
        )

    @staticmethod
    def _settings_from_attached_identity(
        selected: Any, identity: ExistingSessionIdentity
    ) -> MT5Settings | None:
        """Turn a confirmed terminal readback into a new observe-only profile."""

        candidate = MT5Settings(
            terminal_path=str(getattr(selected, "executable_path", "") or ""),
            server=str(identity.server or ""),
            account_login=int(identity.account_login or 0),
            # A first attach never makes a profile trading-eligible. LIVE review,
            # mode, approval, arming and start remain later, separate actions.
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
        self._log(f"setup attach refused: {self.setup_result['reason']}")

    def _setup_attach_action(self) -> tuple[int, str, str]:
        """Phase one: attach path-only and show MT5's existing masked identity."""

        if self.wizard.session.connected:
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "Disconnect before attaching another terminal identity. AXIOM never swaps a process under an open session.",
            )
        try:
            terminal_key, selected = self._setup_selected_running_terminal()
            identity = self._observe_setup_existing_identity(terminal_key, selected)
        except (MT5TerminalChoiceRefused, ConnectionRefused) as exc:
            reason = str(getattr(exc, "reason", "") or type(exc).__name__)
            self._record_setup_attach_refusal(reason)
            raw_diagnostic = getattr(exc, "diagnostic", None)
            if raw_diagnostic is not None and hasattr(raw_diagnostic, "audit_view"):
                diagnostic = _setup_initialize_diagnostic(
                    {"reason": reason, "diagnostic": raw_diagnostic.audit_view()}
                )
                if diagnostic:
                    self.setup_result["diagnostic"] = diagnostic
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "Selected terminal was refused ("
                + reason
                + "). AXIOM remains disconnected, unarmed, and in PAPER mode; no login or account switch was attempted."
                + (
                    " The sanitized MetaTrader 5 initialization diagnostic is shown on Setup."
                    if self.setup_result.get("diagnostic")
                    else ""
                ),
            )
        except Exception as exc:
            self._record_setup_attach_refusal("mt5_attach_refused")
            self._log(f"setup attach identity read failed: {type(exc).__name__}")
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "The selected terminal could not be read safely. AXIOM remains disconnected, unarmed, and in PAPER mode; no login or account switch was attempted.",
            )

        observation = identity.view()
        self.setup_observed_identity = dict(observation)
        current = self.settings if isinstance(self.settings, MT5Settings) else None
        if current is not None and not self._identity_matches_settings(identity, current):
            self._record_setup_attach_refusal(
                "mt5_saved_identity_mismatch", observation=observation
            )
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "The selected terminal reports a different saved identity. Switch to the saved account inside MetaTrader 5, then attach again. AXIOM did not overwrite the expected profile, call login, or switch accounts.",
            )
        if current is None and self._settings_from_attached_identity(selected, identity) is None:
            self._record_setup_attach_refusal(
                "mt5_attach_identity_invalid", observation=observation
            )
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "The selected terminal did not report a usable server and account identity. No profile was saved; resolve it inside MetaTrader 5 and attach again.",
            )

        canonical_key = self._attach_key(selected)
        self.setup_pending_attach = _PendingSetupAttach(
            server=str(identity.server),
            account_login=int(identity.account_login),
            terminal_key=canonical_key,
            terminal_path=str(selected.executable_path),
            terminal_label=str(getattr(selected, "label", "") or "selected terminal"),
        )
        self.setup_result = {"state": "attached", "reason": "identity_observed"}
        self._log("setup attached to selected existing terminal; confirmation required")
        return (
            HTTPStatus.SEE_OTHER,
            "/setup",
            "AXIOM read the account already open in the selected terminal. Review the masked identity and explicitly confirm it before any non-secret profile is saved. No login, account switch, arming, or order was attempted.",
        )

    def _setup_confirm_existing_profile(
        self, current: MT5Settings, pending: _PendingSetupAttach
    ) -> tuple[int, str, str]:
        """Publish an already-saved matching profile without rewriting it."""

        source = getattr(self.wizard.session, "source", None)
        if not isinstance(source, MT5ObservationSource) or source.settings != current:
            self._record_setup_attach_refusal("mt5_attach_source_unavailable")
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "The saved profile source is unavailable for this confirmation. No profile was changed; restart the workstation and attach again.",
            )
        try:
            source.select_terminal(pending.terminal_key)
        except (MT5TerminalChoiceRefused, ConnectionRefused) as exc:
            reason = str(getattr(exc, "reason", "") or "mt5_terminal_selection_lost")
            self._record_setup_attach_refusal(reason)
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "The selected terminal could not be revalidated. No profile was changed; attach again after resolving the terminal selection.",
            )
        view = self.wizard.session.connect()
        if not view.get("connected"):
            error = dict(view.get("error") or {})
            reason = str(error.get("reason") or "mt5_attach_refused")
            diagnostic = _setup_initialize_diagnostic(error)
            try:
                self.wizard.session.disconnect()
            except Exception:
                pass
            self._record_setup_attach_refusal(reason)
            if diagnostic:
                self.setup_result["diagnostic"] = diagnostic
            return (
                HTTPStatus.SEE_OTHER,
                "/setup",
                "The confirmation recheck was not verified ("
                + reason
                + "). AXIOM left the saved expected identity unchanged, disconnected, unarmed, and in PAPER mode; no login or order was attempted.",
            )
        self.setup_pending_attach = None
        self.setup_result = {"state": "connected", "reason": "saved_identity_verified"}
        self._log("setup attach confirmed against saved selected-terminal identity")
        return (
            HTTPStatus.SEE_OTHER,
            "/setup",
            "Connected to the already-open selected terminal after a fresh identity recheck. The saved profile was not changed. AXIOM remains unarmed and PAPER mode remains active; no login or order was attempted.",
        )

    def _setup_confirm_new_profile(
        self,
        settings: MT5Settings,
        pending: _PendingSetupAttach,
    ) -> tuple[int, str, str]:
        """Persist a newly confirmed, observe-only identity and then attach it."""

        blocker = self._settings_change_blocker()
        if blocker:
            return HTTPStatus.CONFLICT, "/setup", blocker
        location_value = self.settings_path
        if not location_value:
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "This workstation has no local settings location configured, so the confirmed profile was not saved.",
            )
        try:
            replacement = self._setup_source(settings)
            replacement.select_terminal(pending.terminal_key)
        except (MT5TerminalChoiceRefused, ConnectionRefused) as exc:
            reason = str(getattr(exc, "reason", "") or "mt5_terminal_selection_lost")
            self._record_setup_attach_refusal(reason)
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "The selected terminal could not be prepared for the confirmed profile. No settings were changed; attach again after resolving the selection.",
            )
        except Exception as exc:
            self._record_setup_attach_refusal("mt5_attach_source_unavailable")
            self._log(f"setup confirmation source preparation failed: {type(exc).__name__}")
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "The selected terminal could not be prepared for the confirmed profile. No settings were changed and no login was attempted.",
            )

        # Retire every old-profile owner before the atomically written profile can
        # become visible. A failed retirement leaves the old profile intact rather
        # than risking a runner, approval, adapter, or process binding crossing
        # an identity boundary.
        retirement_reason = self._retire_profile_runtime()
        if retirement_reason:
            self.setup_result = {"state": "refused", "reason": retirement_reason}
            self._log(f"setup profile retirement refused: {retirement_reason}")
            message = (
                "The previous profile runtime could not be retired safely. No settings were changed; resolve every runner and execution owner before trying again."
            )
            if retirement_reason == "profile_authority_epoch_unavailable":
                message = (
                    "The previous profile authority could not be durably invalidated. "
                    "No settings were changed; retry only after the local execution database is available."
                )
            elif retirement_reason == "profile_authority_audit_unavailable":
                message = (
                    "The previous profile retirement could not be recorded in the local audit log. "
                    "No settings were changed; restart or repair the local execution database before trying again."
                )
            return HTTPStatus.CONFLICT, "/setup", message
        try:
            write_settings_file(Path(location_value), settings)
        except Exception as exc:
            reason = str(getattr(exc, "reason", "") or type(exc).__name__)
            self._record_setup_attach_refusal(reason)
            self._log(f"confirmed setup profile not saved: {reason}")
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "The confirmed connection profile was not saved. Previous runtime authority remains retired; reselect the terminal and attach again after checking local file permissions.",
            )

        # The disk profile now names only the identity the operator just
        # confirmed. If source replacement unexpectedly fails, leave all prior
        # owners retired and disconnect rather than retaining cross-profile state.
        self.settings = settings
        self.settings_reason = ""
        try:
            self.wizard.session.replace_source(replacement)
        except ConnectionRefused as exc:
            reason = str(getattr(exc, "reason", "") or "mt5_terminal_already_connected")
            try:
                self.wizard.session.disconnect()
                self.wizard.session.replace_source(replacement)
            except Exception:
                self.setup_terminal_key = ""
                self._record_setup_attach_refusal(reason)
                return (
                    HTTPStatus.CONFLICT,
                    "/setup",
                    "The confirmed profile was saved, but its observation source could not be replaced. AXIOM remains disconnected, unarmed, and in PAPER mode; restart the workstation before attaching.",
                )
        self.setup_terminal_key = str(replacement.selected_terminal_key() or pending.terminal_key)
        self._refresh_setup_environment(settings)
        runtime_reason = self._rebuild_profile_runtime(settings)

        # This is the third fresh process/identity proof in the two-phase flow:
        # attach for display, reattach for confirmation, then normal exact-profile
        # Connect after persistence. It remains existing-session-only and has no
        # login path. A failure disconnects and leaves the new expected identity
        # in place rather than silently adopting whatever MT5 changed to.
        view = self.wizard.session.connect()
        if not view.get("connected"):
            error = dict(view.get("error") or {})
            reason = str(error.get("reason") or "mt5_attach_refused")
            diagnostic = _setup_initialize_diagnostic(error)
            try:
                self.wizard.session.disconnect()
            except Exception:
                pass
            self._record_setup_attach_refusal(reason)
            if diagnostic:
                self.setup_result["diagnostic"] = diagnostic
            runtime_note = (
                " The optional LIVE runtime could not be rebuilt in this process, so it remains unavailable until the next launch."
                if runtime_reason
                else ""
            )
            return (
                HTTPStatus.SEE_OTHER,
                "/setup",
                "The confirmed profile was saved, but the final selected-terminal recheck was not verified ("
                + reason
                + "). AXIOM remains disconnected, unarmed, and in PAPER mode; no login or order was attempted."
                + runtime_note,
            )

        self.setup_pending_attach = None
        self.setup_result = {
            "state": "connected",
            "reason": "identity_confirmed",
            "runtime": runtime_reason or "ready",
        }
        self._log("setup attached to confirmed existing terminal; execution remains PAPER")
        runtime_note = (
            " The optional LIVE runtime could not be rebuilt in this process, so it remains unavailable until the next launch."
            if runtime_reason
            else ""
        )
        return (
            HTTPStatus.SEE_OTHER,
            "/setup",
            "Connected to the account already open in the selected terminal after explicit identity confirmation. AXIOM remains unarmed and PAPER mode remains active; no login or order was attempted."
            + runtime_note,
        )

    def _setup_confirm_attach_action(self) -> tuple[int, str, str]:
        """Phase two: reattach, reject drift, then save or use the exact profile."""

        pending = self.setup_pending_attach
        if pending is None:
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "Attach to one selected already-running terminal first. AXIOM will not save a profile without a fresh masked identity readback.",
            )
        if self.wizard.session.connected:
            self._record_setup_attach_refusal("mt5_terminal_already_connected")
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "Disconnect before confirming another terminal identity. AXIOM never swaps a process under an open session.",
            )
        try:
            terminal_key, selected = self._setup_selected_running_terminal()
        except (MT5TerminalChoiceRefused, ConnectionRefused) as exc:
            reason = str(getattr(exc, "reason", "") or "mt5_terminal_selection_lost")
            self._record_setup_attach_refusal(reason)
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "The selected terminal could not be revalidated. No profile was saved; select it again and make a new attach request.",
            )
        if self._attach_key(selected) != pending.terminal_key:
            self._record_setup_attach_refusal("mt5_attach_identity_changed")
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "The selected terminal process changed after the attach read. No profile was saved; select the intended running terminal and attach again.",
            )
        try:
            identity = self._observe_setup_existing_identity(terminal_key, selected)
        except (MT5TerminalChoiceRefused, ConnectionRefused) as exc:
            reason = str(getattr(exc, "reason", "") or "mt5_attach_refused")
            self._record_setup_attach_refusal(reason)
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "The confirmation attach was refused ("
                + reason
                + "). AXIOM remains disconnected, unarmed, and in PAPER mode; no profile was saved.",
            )
        except Exception as exc:
            self._record_setup_attach_refusal("mt5_attach_refused")
            self._log(f"setup confirmation identity read failed: {type(exc).__name__}")
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "The confirmation attach could not be completed safely. AXIOM remains disconnected, unarmed, and in PAPER mode; no profile was saved.",
            )

        observation = identity.view()
        self.setup_observed_identity = dict(observation)
        if (
            str(identity.server) != pending.server
            or int(identity.account_login) != int(pending.account_login)
        ):
            self._record_setup_attach_refusal(
                "mt5_attach_identity_changed", observation=observation
            )
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "The selected terminal's identity changed after the attach read. No profile was saved; attach again and confirm a fresh masked identity.",
            )

        current = self.settings if isinstance(self.settings, MT5Settings) else None
        if current is not None:
            if not self._identity_matches_settings(identity, current):
                self._record_setup_attach_refusal(
                    "mt5_saved_identity_mismatch", observation=observation
                )
                return (
                    HTTPStatus.CONFLICT,
                    "/setup",
                    "The selected terminal reports a different saved identity. Switch to the saved account inside MetaTrader 5, then attach again. AXIOM did not overwrite the expected profile, call login, or switch accounts.",
                )
            return self._setup_confirm_existing_profile(current, pending)

        settings = self._settings_from_attached_identity(selected, identity)
        if settings is None:
            self._record_setup_attach_refusal(
                "mt5_attach_identity_invalid", observation=observation
            )
            return (
                HTTPStatus.CONFLICT,
                "/setup",
                "The selected terminal did not report a usable server and account identity. No profile was saved; resolve it inside MetaTrader 5 and attach again.",
            )
        return self._setup_confirm_new_profile(settings, pending)

    def _setup_connect_action(
        self, form: Mapping[str, list[str]]
    ) -> tuple[int, str, str]:
        """Run the explicit two-phase existing-session Setup attach flow."""

        if set(form) - SETUP_ATTACH_FIELDS or any(
            not isinstance(values, (list, tuple)) or len(values) != 1
            for values in form.values()
        ):
            return (
                HTTPStatus.BAD_REQUEST,
                "/setup",
                "The Setup attach form is invalid. AXIOM accepts no server, account, password, vault, or account-switch fields here.",
            )
        intent = str((form.get("setup_intent") or [""])[0]).strip().lower()
        confirmation = str((form.get("attach_confirmation") or [""])[0])
        if intent == "attach":
            if "attach_confirmation" in form:
                return (
                    HTTPStatus.BAD_REQUEST,
                    "/setup",
                    "The Attach request is invalid. Review the identity only after AXIOM reads it from the selected terminal.",
                )
            return self._setup_attach_action()
        if intent == "confirm":
            if confirmation != "1":
                return (
                    HTTPStatus.CONFLICT,
                    "/setup",
                    "Tick the explicit identity confirmation before AXIOM can save a non-secret profile.",
                )
            return self._setup_confirm_attach_action()
        return (
            HTTPStatus.BAD_REQUEST,
            "/setup",
            "Choose Attach to open terminal identity or Confirm observed identity. No profile was saved and no login was attempted.",
        )

    def _switch_configured_account_action(
        self, form: Mapping[str, list[str]]
    ) -> tuple[int, str, str]:
        """Refuse the retired browser account-switch route without touching MT5.

        The underlying adapter still retains its guarded recovery/authority
        protections for legacy maintenance paths, but Setup is attach-only: a
        browser request must never invoke MT5 ``login`` or change an account.
        Keeping this named route as an explicit refusal avoids turning a stale
        bookmark into an ambiguous unknown action and gives the safe next step.
        """

        allowed = {"nonce", "switch_confirmation"}
        if set(form) - allowed or any(
            not isinstance(values, (list, tuple)) or len(values) != 1
            for values in form.values()
        ):
            return (
                HTTPStatus.BAD_REQUEST,
                "/setup",
                "The retired account-switch form is invalid. No login or account change was attempted.",
            )
        self._log("setup account-switch request refused: attach_only")
        return (
            HTTPStatus.CONFLICT,
            "/setup",
            "Account switching is not available from AXIOM Setup. Change the account inside MetaTrader 5, then select the terminal and attach again. No login, account switch, arming, or order was attempted.",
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
            if self._setup_form_present(form):
                return self._setup_connect_action(form)
            if self.setup_pending_attach is not None:
                return (
                    HTTPStatus.CONFLICT,
                    "/setup",
                    "Confirm or discard the observed terminal identity first. AXIOM will not bypass the attach/confirm flow with a generic Connect request.",
                )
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
        if getattr(self, "command", "") != "HEAD":
            self.wfile.write(body)

    def _html(self, status: int, html: str, headers: Mapping[str, str] | None = None) -> None:
        self._send(status, html.encode("utf-8"), "text/html; charset=utf-8", headers)

    def _message_document(
        self,
        status: int | HTTPStatus,
        *,
        title: str,
        message: str,
        tone: str = "warn",
        actions: str = "",
        headers: Mapping[str, str] | None = None,
    ) -> None:
        """Send an HTTP failure inside the same truthful workstation shell.

        A protocol refusal is still an operator-facing screen: it must retain the
        shell, data labels, CSP and security headers used by every GET route.  The
        context intentionally uses the read-only overview lane; no error response
        opens a terminal session, accepts a credential, or changes an action's
        route-local feedback state.
        """

        ctx = self.app._context("overview", title, notice="", path="/overview")
        self._html(
            int(status),
            render_message(
                ctx,
                tone=tone,
                title=title,
                message=message,
                actions=actions,
            ),
            headers,
        )

    def send_error(
        self,
        code: int,
        message: str | None = None,
        explain: str | None = None,
    ) -> None:
        """Render stdlib protocol errors without falling back to its bare page.

        ``BaseHTTPRequestHandler`` calls this for methods without a handler (for
        example ``OPTIONS`` or ``TRACE``) and for malformed HTTP before a route
        reaches :meth:`do_GET`.  Never echo its explanatory text: it may contain
        a malformed request line and it has no value to an operator.
        """

        del message, explain
        try:
            status: int | HTTPStatus = HTTPStatus(int(code))
        except (TypeError, ValueError):
            status = int(code) if isinstance(code, int) else HTTPStatus.BAD_REQUEST
        number = int(status)
        if number == HTTPStatus.NOT_IMPLEMENTED:
            title = "Method unavailable"
            detail = (
                "This workstation does not implement that HTTP method. Use GET or HEAD "
                "for screens, or submit one of the named action forms with POST."
            )
        elif number == HTTPStatus.BAD_REQUEST:
            title = "Request could not be read"
            detail = "The workstation could not read this request. Nothing was changed."
        elif number == HTTPStatus.REQUEST_URI_TOO_LONG:
            title = "Request path too long"
            detail = "The requested path is too long for this workstation. Nothing was changed."
        elif number == HTTPStatus.METHOD_NOT_ALLOWED:
            title = "Method not allowed"
            detail = (
                "This route accepts only the published GET and HEAD workstation screens. "
                "State changes are available only through named action forms."
            )
        else:
            title = "Request unavailable"
            detail = "The workstation could not serve this request. Nothing was changed."
        headers = {"Connection": "close"}
        if number == HTTPStatus.METHOD_NOT_ALLOWED:
            headers["Allow"] = "GET, HEAD"
        self._message_document(
            status,
            title=title,
            message=detail,
            tone="danger" if number >= 500 else "warn",
            actions="<a class='btn btn--primary' href='/autopilot'>Open command center</a>",
            headers=headers,
        )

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
            self._method_not_allowed()
            return
        action = parsed.path[len(prefix):].strip("/")
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length > MAX_BODY_BYTES:
            # Do not leave an unconsumed oversized body in an HTTP/1.1 connection:
            # the next parser pass could mistake its bytes for a request line. The
            # request has not been parsed or acted on, so closing is both safe and
            # honest about the failed request.
            self.close_connection = True
            self._message_document(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                title="Request too large",
                message=(
                    f"This action request exceeds the {MAX_BODY_BYTES // 1024} KiB safety limit. "
                    "No fields were processed and nothing was changed."
                ),
                tone="warn",
                actions="<a class='btn btn--primary' href='/autopilot'>Back to command center</a>",
                headers={"Connection": "close"},
            )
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
        self._message_document(
            HTTPStatus.METHOD_NOT_ALLOWED,
            title="Method not allowed",
            message=(
                "This route accepts only the published GET and HEAD workstation screens. "
                "State changes are available only through named action forms."
            ),
            tone="warn",
            actions="<a class='btn btn--primary' href='/autopilot'>Open command center</a>",
            headers={"Allow": "GET, HEAD"},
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
