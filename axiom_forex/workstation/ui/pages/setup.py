"""Institutional MT5 workstation setup through an attach/confirm flow.

Setup never accepts an MT5 password, server, or account number from the browser.
The operator chooses one already-running process, AXIOM reads the identity that
terminal already has open, displays only a masked account, and requires a second
explicit confirmation before it saves a non-secret profile. Nothing on this page
arms execution, starts LIVE work, switches accounts, or sends an order.
"""

from __future__ import annotations

from html import escape
from typing import Any, Mapping, Sequence

from ....brokers.mt5.terminal import mt5_failure_diagnostic
from ..components import (
    action_form,
    button_link,
    chip,
    chip_row,
    deck,
    facts,
    notice,
    page_head,
    readout,
    section,
    table,
    workgrid,
)
from ..format import attr as hattr


_STATE_TONE = {
    "attached": "paper",
    "connected": "ok",
    "refused": "warn",
}


def _initialize_diagnostic_detail(result: Mapping[str, Any]) -> str:
    """Format only the bounded MT5 attach evidence accepted by Setup."""

    if str(result.get("reason") or "") != "mt5_initialize_refused":
        return ""
    raw = result.get("diagnostic")
    if not isinstance(raw, Mapping) or str(raw.get("operation") or "") != "initialize":
        return ""
    diagnostic = mt5_failure_diagnostic(
        "initialize", raw.get("code"), raw.get("message")
    ).audit_view()
    message = str(diagnostic.get("message") or "no diagnostic text was supplied")
    return (
        " MetaTrader 5 attach diagnostic: API code "
        + escape(str(diagnostic["code"]))
        + " ("
        + escape(str(diagnostic["category_label"]))
        + "). Sanitized message: "
        + escape(message)
        + ". This documented API category is generic; it does not identify a "
        "terminal title, executable path, account, or broker cause."
    )


def _machine_checks(view: Mapping[str, Any]) -> str:
    items = tuple(view.get("prerequisites") or ())
    if not items:
        return notice(
            "Machine checks are clear",
            "Windows, the MetaTrader 5 package, and the local workstation prerequisites are available.",
            tone="ok",
        )
    return "".join(
        notice(
            str(item.get("title") or "Machine check needs attention"),
            escape(str(item.get("detail") or "")),
            tone="warn",
        )
        for item in items
    )


def _state_notice(setup: Mapping[str, Any]) -> str:
    result = dict(setup.get("result") or {})
    state = str(result.get("state") or "")
    if not state:
        return ""
    reason = str(result.get("reason") or "")
    title = {
        "attached": "Observed identity awaits confirmation",
        "connected": "Identity verified on the selected terminal",
        "refused": "Setup request was refused",
    }.get(state, "Setup status")
    detail = {
        "attached": (
            "AXIOM read the identity already open in the selected terminal. "
            "Review the masked account and explicitly confirm before any profile is saved."
        ),
        "connected": (
            "The selected terminal passed a fresh process and exact identity recheck. "
            "Execution remains separate: PAPER is active and nothing was armed."
        ),
        "refused": (
            "AXIOM left the connection unverified. Resolve the named safety condition, "
            "then make a new explicit attach request."
        ),
    }.get(state, "")
    if reason:
        detail += f" Reason: {escape(reason)}."
    detail += _initialize_diagnostic_detail(result)
    return notice(title, detail, tone=_STATE_TONE.get(state, "info"), role="status")


def _profile_summary(setup: Mapping[str, Any]) -> str:
    profile = dict(setup.get("profile") or {})
    configured = bool(profile.get("configured"))
    terminal = str(setup.get("selected_terminal") or "")
    pending = bool(setup.get("confirmation_required"))
    source = (
        "Connected"
        if setup.get("connected")
        else "Confirmation required"
        if pending
        else "Profile saved"
        if configured
        else "Not configured"
    )
    account = str(profile.get("account") or "not saved")
    return deck(
        "MT5 connection control",
        id="connection-control",
        lane="paper",
        state=source,
        note="Connection is observation only; execution authorization is separate.",
        readouts=(
            readout("Terminal", escape(terminal or "Select a running terminal"), small=True),
            readout("Broker server", escape(str(profile.get("server") or "not saved")), small=True),
            readout("Saved account", escape(account), small=True),
            readout(
                "Attach flow",
                "confirm identity" if pending else "ready to attach",
                foot="existing terminal session only",
                tone="paper" if pending else "ok",
                small=True,
            ),
        ),
        body=_state_notice(setup),
        foot="Selected terminal binding is process-lifetime only. A saved profile never records a PID.",
    )


def _installed_rows(items: Sequence[Mapping[str, Any]]) -> list[list[str]]:
    rows: list[list[str]] = []
    for item in items:
        state = str(item.get("state") or "not running")
        tone = "ok" if state == "running" else "muted"
        rows.append(
            [
                f"<td data-label='Installation'>{escape(str(item.get('label') or 'MetaTrader 5'))}</td>",
                f"<td data-label='Observed state'>{chip(state.title(), tone)}</td>",
                f"<td data-label='Evidence'>{escape(str(item.get('source') or 'machine check'))}</td>",
            ]
        )
    return rows


def _installed_terminals(terminal: Mapping[str, Any]) -> str:
    installed = tuple(terminal.get("installed") or ())
    body = table(
        (("Installation", False), ("Observed state", False), ("Evidence", False)),
        _installed_rows(installed),
        caption="Installed terminal evidence. An installation is never automatically opened.",
        empty=(
            "No installed terminal could be confirmed yet. AXIOM can still list a terminal "
            "when Windows reports one running."
        ),
    )
    return section(
        "Installed terminals",
        body,
        id="installed-terminals",
        note="This inventory is separate from the attach target list below.",
    )


def _candidate_detail(item: Mapping[str, Any]) -> str:
    state = str(item.get("state") or "")
    if item.get("ambiguous"):
        return "This target is ambiguous: more than one process shares this executable path. AXIOM refuses to guess which one it would attach to."
    if not item.get("path_known", True):
        return "Windows could not provide this process executable path, so it cannot be targeted safely."
    if state == "not_running":
        return "Installed/configured path is not currently running. Open it yourself; AXIOM will not start it."
    if state == "configured":
        return "Known installation; it is not an eligible running target."
    if bool(item.get("selectable")):
        return "Eligible: exactly one running process and a readable executable path."
    return "Not eligible for selection."


def _running_rows(items: Sequence[Mapping[str, Any]], selected_key: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for item in items:
        key = str(item.get("key") or "")
        selected = key == selected_key
        state = str(item.get("state") or "unknown")
        tone = "ok" if bool(item.get("selectable")) else "warn"
        label = str(item.get("label") or item.get("folder") or "MetaTrader 5")
        selection = chip("Selected", "paper") if selected else chip("Not selected", "muted")
        rows.append(
            [
                f"<td data-label='Running terminal'>{escape(label)}</td>",
                f"<td data-label='Binding'>{selection}</td>",
                f"<td data-label='Eligibility'>{chip(state.replace('_', ' '), tone)}</td>",
                f"<td data-label='Why'>{escape(_candidate_detail(item))}</td>",
            ]
        )
    return rows


def _terminal_picker(ctx: Any, terminal: Mapping[str, Any]) -> str:
    candidates = tuple(terminal.get("candidates") or ())
    selected_key = str(terminal.get("selected_key") or "")
    errors = tuple(terminal.get("errors") or ())
    notes = "".join(
        notice(
            "Running terminal discovery is unavailable",
            escape(str(item.get("detail") or item.get("reason") or "")),
            tone="warn",
        )
        for item in errors
    )
    rows = _running_rows(candidates, selected_key)
    running_table = table(
        (("Running terminal", False), ("Binding", False), ("Eligibility", False), ("Why", False)),
        rows,
        caption="Currently running terminal processes. Only one unambiguous row can be selected.",
        empty="No running MetaTrader 5 terminal was found. Open the intended terminal yourself, then refresh this page.",
    )
    options: list[str] = []
    selectable = False
    for item in candidates:
        key = str(item.get("key") or "")
        allowed = bool(item.get("selectable"))
        selectable = selectable or allowed
        label = str(item.get("label") or item.get("folder") or "MetaTrader 5")
        suffix = "" if allowed else " — not eligible"
        options.append(
            f"<option value='{hattr(key)}'{' selected' if key == selected_key else ''}{'' if allowed else ' disabled'}>"
            f"{escape(label + suffix)}</option>"
        )
    controls = ""
    if selectable and not bool(getattr(ctx.terminal, "connected", False)):
        controls = (
            "<form class='form-row' method='post' action='/actions/select-terminal'>"
            f"<input type='hidden' name='nonce' value='{hattr(ctx.action_nonce)}'>"
            "<div class='field'><label for='terminal-key'>Choose one running terminal</label>"
            f"<select id='terminal-key' name='terminal_key'>{''.join(options)}</select>"
            "<span class='hint'>Only an unambiguous process can be selected.</span></div>"
            "<button class='btn btn--primary' type='submit'>Select running terminal</button></form>"
        )
        if selected_key:
            controls += action_form("clear-terminal", ctx.action_nonce, "Clear selection", small=True)
    elif bool(getattr(ctx.terminal, "connected", False)):
        controls = notice(
            "Terminal selection is locked while connected",
            "Disconnect before selecting another process. AXIOM never swaps a terminal under an open session.",
            tone="info",
        )
    else:
        controls = notice(
            "No selectable running terminal",
            "A terminal must be running with one readable, unique executable path before Setup can attach.",
            tone="warn",
        )
    return section(
        "Running MetaTrader 5 terminals",
        running_table + "<div class='actions' style='margin-top:12px'>" + controls + "</div>" + notes,
        id="running-terminals",
        note="Selection records process evidence for this workstation lifetime only. It does not attach, arm, switch accounts, or trade.",
    )


def _connection_form(ctx: Any, setup: Mapping[str, Any]) -> str:
    profile = dict(setup.get("profile") or {})
    selected = str(setup.get("selected_terminal") or "")
    connected = bool(setup.get("connected"))
    pending = bool(setup.get("confirmation_required"))
    configured = bool(profile.get("configured"))
    if bool(setup.get("simulation")):
        return section(
            "Attach an existing terminal session",
            notice(
                "The simulator has no MetaTrader 5 terminal",
                "Start the workstation on the local Windows machine with MetaTrader 5 to attach an already-open account. The simulator accepts no broker identity fields.",
                tone="warn",
            ),
            id="connection-profile",
        )
    if connected:
        return section(
            "Attach an existing terminal session",
            notice(
                "Selected terminal is connected",
                "Disconnect before selecting another process. Connecting did not arm AXIOM, switch accounts, or place an order.",
                tone="ok",
            ),
            id="connection-profile",
        )
    selected_note = (
        f"Selected running terminal: {escape(selected)}."
        if selected
        else "Select one currently running terminal above before attaching."
    )
    if pending:
        action_label = "Confirm observed identity and reconnect" if configured else "Confirm observed identity and save profile"
        form = (
            "<form class='form' method='post' action='/actions/connect'>"
            f"<input type='hidden' name='nonce' value='{hattr(ctx.action_nonce)}'>"
            "<input type='hidden' name='setup_intent' value='confirm'>"
            "<div class='field check-field'><label for='attach-confirmation'>"
            "<input id='attach-confirmation' name='attach_confirmation' type='checkbox' value='1' required> "
            "I confirm that the masked identity above is the account already open in this selected terminal."
            "</label><span class='hint'>Confirmation reattaches and revalidates the same process and identity. It never signs in, switches accounts, arms execution, or submits an order.</span></div>"
            "<div class='actions'><button class='btn btn--primary' type='submit'>"
            + escape(action_label)
            + "</button></div></form>"
        )
        return section(
            "Confirm existing terminal identity",
            form,
            id="connection-profile",
            note="No profile is saved until this second explicit confirmation passes its fresh process and identity checks.",
        )
    form = (
        "<form class='form' method='post' action='/actions/connect'>"
        f"<input type='hidden' name='nonce' value='{hattr(ctx.action_nonce)}'>"
        "<div class='inline-note'><strong>Attach only.</strong> "
        + selected_note
        + " AXIOM reads the server and account currently open in MetaTrader 5; it does not ask for them, authenticate, or change them.</div>"
        + "<div class='actions'><button class='btn btn--primary' type='submit' name='setup_intent' value='attach'>"
        "Connect to the account already open in MT5</button></div></form>"
    )
    return section(
        "Attach an existing terminal session",
        form,
        id="connection-profile",
        note="Attach shows only a masked identity first. You must explicitly confirm it before AXIOM saves a new non-secret profile. A different saved identity must be changed inside MetaTrader 5, then attached again.",
    )


def _observed_identity(setup: Mapping[str, Any]) -> str:
    pending = dict(setup.get("pending_identity") or {})
    observed = pending or dict(setup.get("observed_identity") or {})
    if not observed:
        return section(
            "Observed identity readback",
            notice(
                "No attach readback yet",
                "After an Attach request, this panel shows only the selected terminal, broker server, and masked account identity that MetaTrader 5 already reported. AXIOM refuses ambiguity, mismatch, or uncertainty.",
                tone="info",
            ),
            id="identity-readback",
        )
    verification = (
        "awaiting confirmation"
        if pending
        else "connected"
        if setup.get("connected")
        else "not accepted"
    )
    verification_tone = "paper" if pending else "ok" if setup.get("connected") else "warn"
    return section(
        "Observed identity readback",
        facts(
            [
                ("Selected terminal", escape(str(observed.get("terminal") or "not available"))),
                ("Observed server", escape(str(observed.get("server") or "not available"))),
                ("Observed account", escape(str(observed.get("account") or "not available"))),
                ("Verification", chip(verification, verification_tone)),
            ]
        ),
        id="identity-readback",
        note="The full account number, terminal path, and all credential material are never displayed in this panel.",
    )


def render_setup(ctx: Any) -> str:
    setup = dict((ctx.extra or {}).get("mt5_setup") or {})
    terminal = dict(setup.get("terminals") or (ctx.extra or {}).get("terminal_choice") or {})
    wizard = dict(ctx.wizard.view())
    profile = dict(setup.get("profile") or {})
    pending = bool(setup.get("confirmation_required"))
    badges = chip_row(
        (
            chip("CONNECTED" if setup.get("connected") else "DISCONNECTED", "ok" if setup.get("connected") else "muted", dot=True),
            chip("PROFILE SAVED" if profile.get("configured") else "PROFILE REQUIRED", "paper" if profile.get("configured") else "warn"),
            chip("CONFIRM IDENTITY" if pending else "ATTACH ONLY", "paper" if pending else "ok"),
        )
    )
    head = page_head(
        "Connectivity",
        "Connect to the account already open in MT5",
        "Select one terminal that is already running. AXIOM reads its existing identity, shows a masked account, and saves a non-secret profile only after your explicit confirmation. Connection never authorizes execution.",
        badges=badges,
        actions=button_link("/account", "Review account", small=True)
        + button_link("/mode", "Execution mode", small=True),
    )
    main = (
        _profile_summary(setup)
        + _terminal_picker(ctx, terminal)
        + _observed_identity(setup)
        + _connection_form(ctx, setup)
    )
    aside = (
        _installed_terminals(terminal)
        + section(
            "Machine readiness",
            _machine_checks(wizard),
            id="machine-readiness",
            note="Resolve machine blockers independently. AXIOM never installs packages, starts a terminal, changes Windows permissions, signs in, or changes an MT5 account from this page.",
        )
        + section(
            "Execution boundary",
            facts(
                [
                    ("Connection", "selected terminal observation and identity readback"),
                    ("Execution mode", chip(str(ctx.execution_mode.get("mode") or "PAPER"), "paper")),
                    ("Arming", chip("not changed by attach", "ok")),
                    ("Account switching", chip("only inside MetaTrader 5", "ok")),
                    ("Order placement", chip("not available from Setup", "ok")),
                ]
            ),
            id="execution-boundary",
            note="PAPER/LIVE choice, approval, arming, and order workflows stay separate from terminal attachment.",
        )
    )
    return head + workgrid(main, aside)
