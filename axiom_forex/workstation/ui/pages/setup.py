"""Institutional MT5 workstation setup and explicit local sign-in.

This page is intentionally the only browser surface that can carry transient MT5
password material.  It keeps discovery, terminal selection, non-secret profile
persistence, optional OS-vault storage, and selected-terminal readback in one
operator-visible sequence.  Nothing here arms an execution route or sends an
order.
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
    field,
    notice,
    page_head,
    readout,
    section,
    table,
    workgrid,
)
from ..format import attr as hattr


_STATE_TONE = {
    "connected": "ok",
    "saved": "paper",
    "refused": "warn",
}


def _initialize_diagnostic_detail(result: Mapping[str, Any]) -> str:
    """Format only the bounded MT5 attach evidence accepted by Setup.

    Rebuilding the diagnostic here is defense in depth for render callers: this
    page never treats arbitrary error text as safe, even when a test or another
    in-process caller constructs its view directly.
    """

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
        "connected": "Identity verified on the selected terminal",
        "saved": "Connection profile saved",
        "refused": "Setup request was refused",
    }.get(state, "Setup status")
    detail = {
        "connected": (
            "The terminal read back the configured server and masked account identity. "
            "Execution remains separate: PAPER is active and nothing was armed."
        ),
        "saved": (
            "The local profile contains only terminal path, server, account number, "
            "and observe-only settings. It contains no password."
        ),
        "refused": (
            "AXIOM left the connection unverified. Resolve the named safety condition, "
            "then make a new explicit request."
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
    vault = dict(setup.get("vault") or {})
    observation = dict(setup.get("observed_identity") or {})
    source = "Connected" if setup.get("connected") else "Profile saved" if configured else "Not configured"
    account = str(profile.get("account") or "not saved")
    if observation and not setup.get("connected"):
        source = "Last sign-in not verified"
    return deck(
        "MT5 connection control",
        id="connection-control",
        lane="paper",
        state=source,
        note="Connection is observation only; execution authorization is separate.",
        readouts=(
            readout("Terminal", escape(terminal or "Select a running terminal"), small=True),
            readout("Broker server", escape(str(profile.get("server") or "not saved")), small=True),
            readout("Account", escape(account), small=True),
            readout(
                "Secure vault",
                "available" if vault.get("available") else "unavailable",
                foot="optional; never plaintext",
                tone="ok" if vault.get("available") else "warn",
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
        note="This inventory is separate from the sign-in target list below.",
    )


def _candidate_detail(item: Mapping[str, Any]) -> str:
    state = str(item.get("state") or "")
    if item.get("ambiguous"):
        return "This target is ambiguous: more than one process shares this executable path. AXIOM refuses to guess which one would receive the sign-in."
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
            "A terminal must be running with one readable, unique executable path before Setup can connect.",
            tone="warn",
        )
    return section(
        "Running MetaTrader 5 terminals",
        running_table + "<div class='actions' style='margin-top:12px'>" + controls + "</div>" + notes,
        id="running-terminals",
        note="Selection records process evidence for this workstation lifetime only. It does not connect, sign in, arm, or trade.",
    )


def _connection_form(ctx: Any, setup: Mapping[str, Any]) -> str:
    profile = dict(setup.get("profile") or {})
    vault = dict(setup.get("vault") or {})
    selected = str(setup.get("selected_terminal") or "")
    connected = bool(setup.get("connected"))
    if bool(setup.get("simulation")):
        return section(
            "Connection profile",
            notice(
                "The simulator has no MetaTrader 5 sign-in",
                "Start the workstation on the local Windows machine with MetaTrader 5 to use this form. The simulator never accepts a real terminal password.",
                tone="warn",
            ),
            id="connection-profile",
        )
    if connected:
        return section(
            "Connection profile",
            notice(
                "Selected terminal is connected",
                "Disconnect before changing server, account, or terminal. Connect did not arm AXIOM and did not place an order.",
                tone="ok",
            ),
            id="connection-profile",
        )
    selected_note = (
        f"Selected running terminal: {escape(selected)}."
        if selected
        else "Select one currently running terminal above before saving or connecting."
    )
    vault_note = (
        "If selected, Remember password writes only to the operating-system credential vault."
        if vault.get("available")
        else "The credential vault is unavailable. You may connect without remembering; selecting Remember will be refused with no plaintext fallback."
    )
    # Password material is intentionally blank on every render.  The server never
    # reflects the submitted value, including after a failed login.
    form = (
        "<form class='form' method='post' action='/actions/connect' autocomplete='off'>"
        f"<input type='hidden' name='nonce' value='{hattr(ctx.action_nonce)}'>"
        "<div class='form-row'>"
        + field(
            "mt5_server",
            "Broker server",
            value=str(profile.get("server") or ""),
            placeholder="Broker server name",
            hint="Saved locally as a non-secret connection setting. Exact readback is required after sign-in.",
            required=True,
        )
        + field(
            "mt5_account_number",
            "Account number",
            kind="text",
            value="",
            placeholder="Account number",
            hint="Saved locally, but always masked in workstation status displays.",
            required=True,
            field_id="mt5-account-number",
        )
        + field(
            "mt5_password",
            "Terminal password",
            kind="password",
            value="",
            placeholder="Enter only to connect",
            hint="Used only for this local request. Never displayed, logged, or written to settings.",
            field_id="mt5-password",
        )
        + "</div>"
        + "<div class='field'><label for='mt5-profile-mode'>Local execution setting</label>"
        + "<select id='mt5-profile-mode' name='mt5_profile_mode'>"
        + "<option value='OBSERVE_ONLY'" + (" selected" if str(profile.get("mode") or "") == "OBSERVE_ONLY" else "") + ">Observe only — LIVE cannot be enabled from this profile</option>"
        + "<option value='TRADING_ENABLED'" + (" selected" if str(profile.get("mode") or "") == "TRADING_ENABLED" else "") + ">Trading eligible — still requires separate LIVE review and arming</option>"
        + "</select><span class='hint'>This saved non-secret setting does not place an order, change the active execution mode, or arm a session.</span></div>"
        + field(
            "remember_password",
            "Remember password securely",
            kind="checkbox",
            value="",
            hint=vault_note,
            field_id="remember-password",
        )
        + "<p class='inline-note'><strong>Selected terminal binding.</strong> "
        + selected_note
        + " AXIOM rechecks process evidence before and after sign-in."
        + "</p><div class='actions'>"
        "<button class='btn' type='submit' name='setup_intent' value='save'>Save connection profile</button>"
        "<button class='btn btn--primary' type='submit' name='setup_intent' value='connect'>Connect to selected terminal</button>"
        "</div></form>"
    )
    return section(
        "Connection profile & sign-in",
        form,
        id="connection-profile",
        note="Save requires the password field to stay blank and writes non-secret settings only. Connect uses the masked-password field for that one request and keeps execution in PAPER mode.",
    )


def _observed_identity(setup: Mapping[str, Any]) -> str:
    observed = dict(setup.get("observed_identity") or {})
    if not observed:
        return section(
            "Observed identity readback",
            notice(
                "No sign-in readback yet",
                "After a Connect request, this panel shows only the selected terminal, broker server, and masked account identity that MetaTrader 5 reported. AXIOM refuses success on a mismatch or uncertainty.",
                tone="info",
            ),
            id="identity-readback",
        )
    return section(
        "Observed identity readback",
        facts(
            [
                ("Selected terminal", escape(str(observed.get("terminal") or "not available"))),
                ("Observed server", escape(str(observed.get("server") or "not available"))),
                ("Observed account", escape(str(observed.get("account") or "not available"))),
                ("Verification", chip("connected" if setup.get("connected") else "not accepted", "ok" if setup.get("connected") else "warn")),
            ]
        ),
        id="identity-readback",
        note="Full account numbers and password material are never displayed in this panel.",
    )


def _vault_section(setup: Mapping[str, Any]) -> str:
    vault = dict(setup.get("vault") or {})
    available = bool(vault.get("available"))
    saved = bool(vault.get("saved_this_process"))
    body = facts(
        [
            ("Storage backend", escape(str(vault.get("backend") or "unavailable"))),
            ("Availability", chip("available" if available else "unavailable", "ok" if available else "warn")),
            ("Plaintext fallback", chip("never", "ok")),
            (
                "This Setup session",
                chip("remembered securely" if saved else "not checked", "ok" if saved else "muted"),
            ),
        ]
    ) + "<p class='inline-note'><strong>Vault boundary.</strong> " + escape(
        str(vault.get("note") or "")
    ) + "</p>"
    return section(
        "Credential vault",
        body,
        id="credential-vault",
        note="AXIOM does not inspect existing vault entries while rendering Setup. Remembering requires an explicit checked box on a Connect request.",
    )


def _guarded_switch(ctx: Any, setup: Mapping[str, Any]) -> str:
    terminals = dict(setup.get("terminals") or {})
    phrase = str(terminals.get("switch_confirmation_phrase") or "")
    if not phrase or not dict(setup.get("profile") or {}).get("configured"):
        return ""
    fields = (
        "<div class='field'><label for='switch-confirmation'>Type confirmation phrase</label>"
        f"<input id='switch-confirmation' name='switch_confirmation' autocomplete='off' required placeholder='{hattr(phrase)}'>"
        "<span class='hint'>Uses a matching credential already in the OS vault. It does not use the browser password field above.</span></div>"
    )
    return section(
        "Guarded configured-account switch",
        "<p class='inline-note'><strong>Separate safety route.</strong> This legacy guarded switch remains available only for the already-saved configured account, a uniquely selected terminal, and an idle/no-exposure state. It invalidates approvals and does not arm or send an order.</p>"
        + action_form(
            "switch-configured-account",
            ctx.action_nonce,
            "Switch to configured account",
            tone="danger",
            fields=fields,
            title="Requires exact phrase and all selected-terminal safety checks",
        ),
        id="guarded-switch",
    )


def render_setup(ctx: Any) -> str:
    setup = dict((ctx.extra or {}).get("mt5_setup") or {})
    terminal = dict(setup.get("terminals") or (ctx.extra or {}).get("terminal_choice") or {})
    wizard = dict(ctx.wizard.view())
    profile = dict(setup.get("profile") or {})
    vault = dict(setup.get("vault") or {})
    badges = chip_row(
        (
            chip("CONNECTED" if setup.get("connected") else "DISCONNECTED", "ok" if setup.get("connected") else "muted", dot=True),
            chip("PROFILE SAVED" if profile.get("configured") else "PROFILE REQUIRED", "paper" if profile.get("configured") else "warn"),
            chip("VAULT AVAILABLE" if vault.get("available") else "VAULT UNAVAILABLE", "ok" if vault.get("available") else "warn"),
        )
    )
    head = page_head(
        "Connectivity",
        "MetaTrader 5 connection setup",
        "Select one terminal that is already running, save the non-secret profile through AXIOM, then connect with an exact selected-terminal identity readback. Connection never authorizes execution.",
        badges=badges,
        actions=button_link("/account", "Review account", small=True)
        + button_link("/mode", "Execution mode", small=True),
    )
    main = (
        _profile_summary(setup)
        + _terminal_picker(ctx, terminal)
        + _connection_form(ctx, setup)
        + _observed_identity(setup)
        + _guarded_switch(ctx, setup)
    )
    aside = (
        _installed_terminals(terminal)
        + _vault_section(setup)
        + section(
            "Machine readiness",
            _machine_checks(wizard),
            id="machine-readiness",
            note="Resolve machine blockers independently. AXIOM never installs packages, starts a terminal, or changes Windows permissions from this page.",
        )
        + section(
            "Execution boundary",
            facts(
                [
                    ("Connection", "selected terminal observation and identity readback"),
                    ("Execution mode", chip(str(ctx.execution_mode.get("mode") or "PAPER"), "paper")),
                    ("Arming", chip("not changed by Connect", "ok")),
                    ("Order placement", chip("not available from Setup", "ok")),
                ]
            ),
            id="execution-boundary",
            note="PAPER/LIVE choice, approval, arming, and order workflows stay separate from terminal sign-in.",
        )
    )
    return head + workgrid(main, aside)
