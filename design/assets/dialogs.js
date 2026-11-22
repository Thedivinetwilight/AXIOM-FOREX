/* ==========================================================================
   AXIOM Forex workstation — dialogs, blocking progress and prototype drawer
   ========================================================================== */

"use strict";

function renderOverlay() {
  const host = document.getElementById("overlay-host");
  if (!host) return;
  if (state.dialog) {
    host.innerHTML = dialogMarkup(state.dialog);
    return;
  }
  if (state.drawerOpen) {
    host.innerHTML = drawerMarkup();
    return;
  }
  host.innerHTML = "";
}

function dialogFrame(o) {
  return (
    '<div class="scrim" id="dialog-scrim">' +
    '<div class="dialog' + (o.wide ? " dialog--wide" : "") + (o.compact ? " dialog--compact" : "") + '" role="dialog" aria-modal="true" aria-labelledby="dialog-title" tabindex="-1" id="dialog">' +
    '<div class="dialog__head">' +
    '<div class="dialog__head-copy">' +
    (o.badge ? '<div style="margin-bottom:6px">' + o.badge + "</div>" : "") +
    '<h2 class="dialog__title" id="dialog-title">' + esc(o.title) + "</h2>" +
    (o.sub ? '<p class="dialog__sub">' + o.sub + "</p>" : "") +
    "</div>" +
    (o.closable === false
      ? ""
      : '<button type="button" class="icon-btn" data-action="close-dialog" aria-label="Close dialog">' + icon("x", "", 18) + "</button>") +
    "</div>" +
    '<div class="dialog__body">' + o.body + "</div>" +
    (o.foot || "") +
    "</div></div>"
  );
}

function dialogFoot(buttons, note) {
  return (
    '<div class="dialog__foot">' +
    (note ? '<p class="dialog__foot-note">' + note + "</p>" : "") +
    buttons +
    "</div>"
  );
}

function dialogMarkup(dialog) {
  switch (dialog.type) {
    case "switch-confirm":
      return switchConfirm();
    case "progress":
      return progressDialog(dialog);
    case "switch-result":
      return switchResult(dialog);
    case "connect-confirm":
      return connectConfirm();
    case "connect-result":
      return connectResult(dialog);
    case "mode-confirm":
      return modeConfirm(dialog);
    case "paper-confirm":
      return paperConfirm(dialog);
    case "arm-confirm":
      return armConfirm(dialog);
    case "disarm-confirm":
      return disarmConfirm();
    case "map-symbol":
      return mapSymbol(dialog);
    case "read-broker-confirm":
      return readBrokerConfirm();
    case "read-result":
      return readResult();
    case "paper-journal":
      return paperJournal();
    case "run-record":
      return runRecord();
    case "evidence":
      return evidenceDialog();
    case "risk-evidence":
      return riskEvidence();
    case "readback":
      return readbackDialog();
    case "symbol-review":
      return symbolReview(dialog);
    default:
      return dialogFrame({
        title: "Nothing to show",
        sub: "The prototype has no dialog for this action.",
        body: '<p class="muted">Close this dialog and try another action.</p>',
        closable: true,
        foot: dialogFoot(btn("Close", { action: "close-dialog", variant: "primary" })),
      });
  }
}

/* --------------------------------------------------------------------------
   Account switch: confirmation
   -------------------------------------------------------------------------- */
function switchConfirm() {
  const requested = effectiveSelection();
  const active = state.mt5 && state.mt5.available ? state.mt5 : null;
  const checks = safetyChecks();
  const can = canRequestSwitch();
  const preview = !!previewAccount();

  const processSteps =
    '<div class="dialog__section"><div class="dialog__section-title">' + icon("list", "", 14) + "What happens next</div>" +
    '<ol class="stages" style="margin-top:12px">' +
    '<li class="stage"><span class="stage__mark">1</span><div><div class="stage__title">AXIOM checks that it is idle</div><div class="stage__text">No run, order, close, or LIVE recovery item may be in progress.</div></div></li>' +
    '<li class="stage"><span class="stage__mark">2</span><div><div class="stage__title">MT5 is asked to log in</div><div class="stage__text">AXIOM requests the login and server shown above. MT5 performs the login.</div></div></li>' +
    '<li class="stage"><span class="stage__mark">3</span><div><div class="stage__title">AXIOM reads the account back</div><div class="stage__text">Login, server, mode, and currency are read from the terminal, not assumed.</div></div></li>' +
    '<li class="stage"><span class="stage__mark">4</span><div><div class="stage__title">The readback is compared</div><div class="stage__text">Success is reported only if the readback matches the requested identity.</div></div></li>' +
    "</ol></div>";

  const safety =
    '<div class="dialog__section"><div class="dialog__section-title">' + icon("shield", "", 14) + "Safety checks</div>" +
    '<ul class="checklist" style="margin-top:12px">' +
    checks
      .map(function (c) {
        return '<li class="checklist__item checklist__item--' + (c.pass ? "pass" : "fail") + '">' +
          '<span class="checklist__mark">' + icon(c.pass ? "check" : "x", "", 12) + "</span>" +
          '<div><div class="checklist__title">' + esc(c.title) + "</div>" +
          '<div class="checklist__text">' + esc(c.detail) + "</div></div></li>";
      })
      .join("") +
    "</ul></div>";

  return dialogFrame({
    title: "Request account switch?",
    sub: "This is a consequential action. MT5 will be asked to log in to a different account.",
    badge: badge("Changes the MT5 login", "warn", { plain: true, icon: "alertTriangle" }),
    body:
      notice({
        tone: "warn",
        title: "The terminal will change",
        text: "AXIOM cannot undo a completed login. If verification fails, LIVE controls stay blocked and AXIOM will not claim which account MT5 is on.",
      }) +
      '<div class="dialog__section"><div class="dialog__section-title">' + icon("terminal", "", 14) + "Identities" +
      (preview ? " · using preview selection" : "") + "</div>" +
      '<div class="dialog__facts" style="margin-top:12px">' +
      '<div class="kv"><dt class="kv__k">Current MT5 identity</dt><dd class="kv__v">' +
      (active ? '<span class="mono">' + maskHTML(active.mask) + "</span><br>" + esc(active.server) + " · " + esc(active.mode) : "Not read") +
      "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Requested identity</dt><dd class="kv__v">' +
      (requested ? '<span class="mono">' + maskHTML(requested.mask) + "</span><br>" + esc(requested.server) + " · " + esc(requested.mode) : "None selected") +
      "</dd></div>" +
      "</div></div>" +
      processSteps +
      safety +
      '<div class="dialog__section">' +
      '<div class="dialog__section-title">' + icon("key", "", 14) + "Password</div>" +
      '<label class="check" style="margin-top:10px"><input type="checkbox" id="provide-password">' +
      "<span>Provide a one-time password for this request</span></label>" +
      '<p class="field__hint" id="password-path" style="margin-top:6px">AXIOM will use the credentials already saved for this terminal. Nothing is typed here, saved, or shown again.</p>' +
      '<div id="password-field" hidden style="margin-top:10px">' +
      '<div class="field"><label for="switch-password">One-time password</label>' +
      '<div class="field__row"><input class="input" type="password" id="switch-password" autocomplete="off" spellcheck="false" aria-describedby="switch-password-hint" style="flex:1 1 auto">' +
      '<button type="button" class="btn btn--secondary btn--sm" data-action="toggle-password" aria-pressed="false">Show</button></div>' +
      '<p class="field__hint" id="switch-password-hint">Leave blank to use the credentials already saved in the MT5 terminal. A typed password is used for this request only — never saved, logged, or included in the audit record.</p>' +
      "</div></div></div>" +
      (!can.ok ? notice({ tone: "warn", title: "Switch unavailable", text: esc(can.reason) }) : ""),
    foot: dialogFoot(
      btn("Cancel", { action: "close-dialog", variant: "secondary" }) +
        btn("Request account switch", {
          variant: "primary",
          action: "confirm-switch",
          icon: "refresh",
          blockedReason: can.ok ? "" : can.reason,
          attrs: "data-autofocus",
        }),
      "Success is reported only after MT5 reads the account back and the identity matches."
    ),
    wide: true,
  });
}

/* --------------------------------------------------------------------------
   Blocking progress
   -------------------------------------------------------------------------- */
const SWITCH_STAGES = [
  { title: "Checking AXIOM is idle and recovery is resolved", text: "No LIVE order or run is in progress. One PAPER recovery item stays attributed to PAPER." },
  { title: "Requesting login through MT5", text: "MT5 is being asked to log in to the requested account." },
  { title: "Reading the account back from MT5", text: "Reading login, server, account mode, and currency from the terminal." },
  { title: "Confirming account identity", text: "Comparing the readback with the requested identity before reporting success." },
];
const CONNECT_STAGES = [
  { title: "Opening a read-only terminal session", text: "AXIOM connects to the MT5 terminal that is already running." },
  { title: "Reading the active account", text: "Reading login, server, account mode, and currency from MT5." },
  { title: "Comparing with the AXIOM selection", text: "Checking whether the active identity agrees with AXIOM's selection. Nothing is changed." },
];
const READ_STAGES = [
  { title: "Reading positions and pending orders", text: "Reading the broker's records for the active MT5 account." },
  { title: "Checking recent deals for the unresolved close", text: "Looking for broker evidence. This read sends no order and retries nothing." },
];

function progressDialog(dialog) {
  const stages = dialog.kind === "switch" ? SWITCH_STAGES : dialog.kind === "connect" ? CONNECT_STAGES : READ_STAGES;
  const requested = dialog.requested;
  const title = dialog.kind === "switch" ? "Requesting account switch" : dialog.kind === "connect" ? "Connecting to MT5" : "Reading broker state";
  const sub =
    dialog.kind === "switch"
      ? "AXIOM is asking MT5 to log in to " + (requested ? maskHTML(requested.mask) + " on " + esc(requested.server) : "the requested account") + ". Do not close MT5 or AXIOM."
      : dialog.kind === "connect"
      ? "AXIOM is reading the account that is already active in MT5. It is not requesting a login."
      : "AXIOM is reading broker records. No order, close, or protection change will be sent.";

  return dialogFrame({
    title: title,
    sub: sub,
    closable: false,
    badge:
      dialog.kind === "switch"
        ? badge("Do not close", "warn", { plain: true, icon: "lock" })
        : badge("Read-only", "ok", { plain: true, icon: "shield" }),
    body:
      '<div class="progress" data-progress aria-live="polite">' +
      '<ol class="stages">' +
      stages
        .map(function (s, i) {
          return (
            '<li class="stage' + (i === 0 ? " is-active" : "") + '" data-stage="' + i + '">' +
            '<span class="stage__mark">' + (i === 0 ? '<span class="spinner spinner--sm" aria-hidden="true"></span>' : i + 1) + "</span>" +
            "<div><div class=\"stage__title\">" + esc(s.title) + "</div>" +
            '<div class="stage__text">' + esc(s.text) + "</div></div></li>"
          );
        })
        .join("") +
      "</ol></div>" +
      '<p class="progress-note">' +
      (dialog.kind === "switch"
        ? "This screen cannot be cancelled while MT5 is being asked to log in. If AXIOM cannot verify the readback, LIVE controls stay blocked and you will be asked to check the account in MT5."
        : "This is a read-only operation. It does not change the account, any order, or any protection level.") +
      "</p>" +
      '<p class="sr-only" id="progress-live" aria-live="polite">Stage 1 of ' + stages.length + "</p>",
  });
}

/* --------------------------------------------------------------------------
   Switch result
   -------------------------------------------------------------------------- */
function switchResult(dialog) {
  const last = state.lastSwitch || {};
  if (dialog.outcome === "success") {
    const mt5 = state.mt5;
    return dialogFrame({
      title: "Switch verified",
      sub: "MT5 readback confirms the requested account. The terminal is the source of truth.",
      badge: badge("Verified by MT5 readback", "ok", { icon: "check" }),
      body:
        notice({
          tone: "ok",
          title: "The readback matches the request",
          text: "AXIOM updated <strong>Active in MT5</strong> from the terminal's readback. It did not infer success from the login request.",
        }) +
        readbackTable(mt5) +
        (!state.modeConfirmed
          ? notice({
              tone: "warn",
              title: "Trading mode needs confirmation",
              text: "The account changed. Confirm PAPER or LIVE before LIVE controls can be armed. LIVE remains blocked until then.",
            })
          : "") +
        (mt5 && mt5.mode === "REAL"
          ? notice({
              tone: "warn",
              title: "REAL account verified",
              text: "This is a real-money account. LIVE controls remain blocked until the account is bound, the mode is confirmed, and every readiness check passes.",
            })
          : ""),
      foot: dialogFoot(
        btn("Return to overview", { action: "return-overview", variant: "secondary" }) +
          btn("Confirm trading mode", { action: "confirm-mode-from-result", variant: "primary", icon: "check", attrs: "data-autofocus" }),
        "The earlier request is now a verified fact. The audit record keeps both the request and the readback."
      ),
      wide: true,
    });
  }
  if (dialog.outcome === "failed") {
    return dialogFrame({
      title: "Switch not verified",
      sub: "AXIOM asked MT5 to log in, but the request failed before a usable readback.",
      badge: badge("Attempted · failed", "danger", { icon: "xCircle" }),
      body:
        notice({
          tone: "danger",
          title: "AXIOM cannot confirm the terminal account",
          text: "The switch was attempted. AXIOM does not assume MT5 stayed on the previous account, and it does not report a new account without a successful read.",
        }) +
        '<div class="dialog__section"><div class="dialog__facts">' +
        '<div class="kv"><dt class="kv__k">Attempted at</dt><dd class="kv__v mono">' + esc(last.at || clockNow()) + "</dd></div>" +
        '<div class="kv"><dt class="kv__k">Requested identity</dt><dd class="kv__v mono">' + (last.requested ? maskHTML(last.requested.mask) + " · " + esc(last.requested.server) : "—") + "</dd></div>" +
        '<div class="kv"><dt class="kv__k">MT5 result</dt><dd class="kv__v">Login rejected · authorization failed</dd></div>' +
        '<div class="kv"><dt class="kv__k">Active in MT5</dt><dd class="kv__v">Not read</dd></div>' +
        "</div></div>" +
        '<div class="dialog__section"><div class="dialog__section-title">' + icon("arrowRight", "", 14) + "Safe next step</div>" +
        '<p class="field__hint" style="margin-top:8px">Check the account in MetaTrader 5. When the terminal shows the account you expect, return here and read it again. LIVE controls stay blocked, and settings, run state, and recovery records are preserved.</p></div>',
      foot: dialogFoot(
        btn("Return to overview", { action: "return-overview", variant: "secondary" }) +
          btn("Review account details", { action: "review-account-after-switch", variant: "primary", icon: "terminal", attrs: "data-autofocus" })
      ),
      wide: true,
    });
  }
  return dialogFrame({
    title: "Switch result unknown",
    sub: "MT5 accepted the request, but two readbacks disagreed.",
    badge: badge("Attempted · ambiguous", "warn", { icon: "helpCircle" }),
    body:
      notice({
        tone: "warn",
        title: "AXIOM will not choose one reading",
        text: "An inconsistent readback is not a verified account. LIVE controls stay blocked and no new switch is offered until a consistent read succeeds.",
      }) +
      '<div class="dialog__section"><div class="dialog__facts">' +
      '<div class="kv"><dt class="kv__k">Requested identity</dt><dd class="kv__v mono">' + (last.requested ? maskHTML(last.requested.mask) + " · " + esc(last.requested.server) : "—") + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Attempted at</dt><dd class="kv__v mono">' + esc(last.at || clockNow()) + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">First read</dt><dd class="kv__v mono">' + (last.firstRead ? maskHTML(last.firstRead.mask) + " · " + esc(last.firstRead.server) : "—") + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Second read</dt><dd class="kv__v mono">' + (last.secondRead ? maskHTML(last.secondRead.mask) + " · " + esc(last.secondRead.server) : "—") + "</dd></div>" +
      "</div></div>" +
      '<p class="field__hint">Check the account in MT5 yourself, then read the terminal again. A read verifies the active account; it does not change it.</p>',
    foot: dialogFoot(
      btn("Review account details", { action: "review-account-after-switch", variant: "secondary" }) +
        btn("Read MT5 again", { action: "read-from-dialog", variant: "primary", icon: "refresh", attrs: "data-autofocus" })
    ),
    wide: true,
  });
}

/* --------------------------------------------------------------------------
   Connect & verify
   -------------------------------------------------------------------------- */
function connectConfirm() {
  return dialogFrame({
    title: "Connect to MetaTrader 5?",
    sub: "This connects to the account already active in MT5 and verifies it against AXIOM's selection.",
    badge: badge("Read-only verification", "ok", { plain: true, icon: "shield" }),
    body:
      notice({
        tone: "info",
        title: "Connect does not switch accounts",
        text: "AXIOM opens a session with the running terminal, reads the active account, and compares it with AXIOM's selected identity. It does not ask MT5 to log in to a different account.",
      }) +
      '<ul class="checklist" style="margin-top:4px">' +
      '<li class="checklist__item checklist__item--pass"><span class="checklist__mark">' + icon("check", "", 12) + "</span><div><div class=\"checklist__title\">Reads the active identity</div><div class=\"checklist__text\">Login, server, account mode, and currency are read from MT5.</div></div></li>" +
      '<li class="checklist__item checklist__item--pass"><span class="checklist__mark">' + icon("check", "", 12) + "</span><div><div class=\"checklist__title\">Sends no order</div><div class=\"checklist__text\">Connecting is read-only and does not change any order or protection level.</div></div></li>" +
      '<li class="checklist__item checklist__item--pass"><span class="checklist__mark">' + icon("check", "", 12) + "</span><div><div class=\"checklist__title\">Does not change the account</div><div class=\"checklist__text\">A different account is reported as a mismatch, never accepted silently.</div></div></li>" +
      "</ul>" +
      '<div class="dialog__section"><div class="dialog__facts">' +
      '<div class="kv"><dt class="kv__k">AXIOM expects</dt><dd class="kv__v mono">' + (selectedAccount() ? maskHTML(selectedAccount().mask) + " · " + esc(selectedAccount().server) : "No account selected") + '<br><span class="muted" style="font-size:11px">Saved selection</span></dd></div>' +
      '<div class="kv"><dt class="kv__k">Active in MT5</dt><dd class="kv__v mono">' + (state.mt5 && state.mt5.available ? maskHTML(state.mt5.mask) + " · " + esc(state.mt5.server) + '<br><span class="muted" style="font-size:11px">Last read ' + esc(state.mt5.readAt) + '</span>' : "Not read") + "</dd></div>" +
      "</div></div>",
    foot: dialogFoot(
      btn("Cancel", { action: "close-dialog", variant: "secondary" }) +
        btn("Connect & verify", { action: "confirm-connect", variant: "primary", icon: "plug", attrs: "data-autofocus" }),
      "Read-only. No order can be sent from this action."
    ),
  });
}

function connectResult(dialog) {
  const info = accountStatusInfo();
  if (dialog.outcome === "match") {
    return dialogFrame({
      title: "Accounts match",
      sub: "The terminal account and AXIOM's selection agree. Nothing was changed.",
      badge: badge("Verified", "ok", { icon: "check" }),
      body:
        readbackTable(state.mt5) +
        notice({
          tone: "info",
          title: "This was a read, not a switch",
          text: "The terminal was already on this account. AXIOM did not request a login.",
        }),
      foot: dialogFoot(
        btn("Close", { action: "close-dialog", variant: "secondary" }) +
          btn("Review account", { action: "return-account", variant: "primary", attrs: "data-autofocus" })
      ),
    });
  }
  if (dialog.outcome === "mismatch") {
    return dialogFrame({
      title: "Accounts do not match",
      sub: "The read completed, and the identities differ. The terminal was not changed.",
      badge: badge("Mismatch", "warn", { icon: "alertTriangle" }),
      body:
        notice({
          tone: "warn",
          title: "Account mismatch",
          text: info.sentence + " Connecting only reads the active account; it does not switch it.",
        }) +
        '<p class="field__hint" style="margin-top:8px">Reason code: <span class="mono">' + esc(info.code || "unknown") + "</span></p>" +
        '<div class="dialog__section"><div class="dialog__facts">' +
        '<div class="kv"><dt class="kv__k">Expected in AXIOM</dt><dd class="kv__v mono">' + (selectedAccount() ? maskHTML(selectedAccount().mask) + " · " + esc(selectedAccount().server) : "None") + "</dd></div>" +
        '<div class="kv"><dt class="kv__k">Active in MT5</dt><dd class="kv__v mono">' + (state.mt5 && state.mt5.available ? maskHTML(state.mt5.mask) + " · " + esc(state.mt5.server) : "Not read") + "</dd></div>" +
        '<div class="kv"><dt class="kv__k">Differing field</dt><dd class="kv__v">' + esc(info.differing) + "</dd></div>" +
        '<div class="kv"><dt class="kv__k">Verified at</dt><dd class="kv__v mono">' + esc(state.lastReadAt) + "</dd></div>" +
        "</div></div>" +
        '<p class="field__hint">To change the account, use <strong>Switch MT5 to this account</strong> and complete the readback verification. LIVE controls stay blocked.</p>',
      foot: dialogFoot(
        btn("Close", { action: "close-dialog", variant: "secondary" }) +
          btn("Review identities", { action: "return-account-scroll", variant: "primary", attrs: "data-autofocus" })
      ),
      wide: true,
    });
  }
  if (dialog.outcome === "disconnected") {
    return dialogFrame({
      title: "Terminal not connected",
      sub: "AXIOM could not read the active account because MT5 did not return a usable session.",
      badge: badge("Not verified", "neutral", { icon: "plug" }),
      body:
        notice({
          tone: "warn",
          title: "Nothing was changed",
          text: "Open MetaTrader 5, sign in to the account you expect, and connect again. AXIOM did not request a login and cannot report an identity it did not read.",
        }),
      foot: dialogFoot(btn("Close", { action: "close-dialog", variant: "primary", attrs: "data-autofocus" })),
    });
  }
  return dialogFrame({
    title: "Account not verified",
    sub: "The terminal answered, but the account read did not return a consistent identity.",
    badge: badge("Unverified", "warn", { icon: "helpCircle" }),
    body:
      notice({
        tone: "warn",
        title: "No identity is shown as verified",
        text: "AXIOM will not substitute the last known identity for a fresh read. LIVE controls stay blocked until a consistent readback succeeds.",
      }) +
      '<div class="dialog__section"><div class="dialog__facts">' +
      '<div class="kv"><dt class="kv__k">Expected in AXIOM</dt><dd class="kv__v mono">' + (selectedAccount() ? maskHTML(selectedAccount().mask) + " · " + esc(selectedAccount().server) : "None") + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Active in MT5</dt><dd class="kv__v">Not read</dd></div>' +
      '<div class="kv"><dt class="kv__k">Last attempt</dt><dd class="kv__v mono">' + esc(state.readFailedAt) + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Terminal</dt><dd class="kv__v">' + (state.connection === "disconnected" ? "Disconnected" : "Connected") + "</dd></div>" +
      "</div></div>",
    foot: dialogFoot(
      btn("Close", { action: "close-dialog", variant: "secondary" }) +
        btn("Review account details", { action: "return-account", variant: "primary", attrs: "data-autofocus" })
    ),
  });
}

/* --------------------------------------------------------------------------
   Trading-mode confirmation
   -------------------------------------------------------------------------- */
function modeConfirm(dialog) {
  return dialogFrame({
    title: "Confirm trading mode",
    sub: "Because the account identity changed or was re-read, AXIOM needs a fresh mode confirmation.",
    badge: badge("Required before arming LIVE", "warn", { plain: true, icon: "alertTriangle" }),
    body:
      notice({
        tone: "info",
        title: "This does not arm LIVE",
        text: "Confirming LIVE selects the mode. Arming is a separate review and readiness gate. Confirming PAPER never sends a real order.",
      }) +
      '<div class="dialog__section"><div class="dialog__facts">' +
      '<div class="kv"><dt class="kv__k">Active in MT5</dt><dd class="kv__v mono">' + (state.mt5 && state.mt5.available ? maskHTML(state.mt5.mask) : "Not read") + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">AXIOM selection</dt><dd class="kv__v mono">' + (selectedAccount() ? maskHTML(selectedAccount().mask) : "None") + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Account type</dt><dd class="kv__v">' + (state.mt5 && state.mt5.available ? modeBadge(state.mt5.mode) : "Not read") + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Last confirmation</dt><dd class="kv__v mono">' + esc(state.modeConfirmedAt) + "</dd></div>" +
      "</div></div>" +
      '<fieldset class="proto-group"><legend>Trading mode for this account</legend>' +
      '<label class="check" style="padding:8px 0"><input type="radio" name="confirm-mode" value="PAPER"' + (state.tradingMode === "PAPER" ? " checked" : "") + ">" +
      "<span><strong>PAPER</strong> — simulated fills. Orders never reach MT5.</span></label>" +
      '<label class="check" style="padding:8px 0"><input type="radio" name="confirm-mode" value="LIVE"' + (state.tradingMode === "LIVE" ? " checked" : "") + ">" +
      "<span><strong>LIVE</strong> — real orders are possible after a separate arming review.</span></label></fieldset>" +
      '<label class="check" style="margin-top:4px"><input type="checkbox" id="mode-live-ack">' +
      "<span>I understand that confirming LIVE allows AXIOM to submit real orders once LIVE is armed.</span></label>" +
      '<p class="notice tone--danger" id="mode-error" hidden role="alert" style="margin-top:12px">Confirm the acknowledgement before selecting LIVE.</p>',
    foot: dialogFoot(
      btn("Cancel", { action: "close-dialog", variant: "secondary" }) +
        btn("Confirm mode", { action: "confirm-mode", variant: "primary", icon: "check", attrs: "data-autofocus" }),
      "A mode confirmation is session-only. It is not written to the settings file."
    ),
  });
}

/* --------------------------------------------------------------------------
   PAPER start / stop
   -------------------------------------------------------------------------- */
function paperConfirm(dialog) {
  const starting = dialog.intent === "start";
  return dialogFrame({
    title: starting ? "Start PAPER session?" : "Stop PAPER session?",
    sub: starting
      ? "AXIOM begins a simulated session. PAPER orders never reach MT5."
      : "AXIOM stops new PAPER activity. Existing PAPER state is preserved.",
    badge: starting ? badge("PAPER", "paper", { plain: true }) : badge("PAPER", "paper", { plain: true }),
    body:
      '<div class="dialog__section"><div class="dialog__facts">' +
      '<div class="kv"><dt class="kv__k">Account attribution</dt><dd class="kv__v mono">' + (state.mt5 && state.mt5.available ? maskHTML(state.mt5.mask) : "Not read") + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Fills</dt><dd class="kv__v">Local PAPER engine</dd></div>' +
      '<div class="kv"><dt class="kv__k">Broker impact</dt><dd class="kv__v">None</dd></div>' +
      '<div class="kv"><dt class="kv__k">Recovery item</dt><dd class="kv__v">1 unresolved · remains visible</dd></div>' +
      "</div></div>" +
      notice({
        tone: starting ? "info" : "warn",
        title: starting ? "No MT5 order is sent" : "Stopping does not settle anything",
        text: starting
          ? "The session reads market data but records simulated fills only. It does not change the account or create broker orders."
          : "Stopping does not close positions and does not resolve the unresolved PAPER close. It remains in Activity & recovery.",
      }),
    foot: dialogFoot(
      btn("Cancel", { action: "close-dialog", variant: "secondary" }) +
        btn(starting ? "Start PAPER session" : "Stop PAPER session", {
          action: starting ? "confirm-start-paper" : "confirm-stop-paper",
          variant: starting ? "primary" : "secondary",
          icon: starting ? "play" : "square",
          attrs: "data-autofocus",
        })
    ),
  });
}

/* --------------------------------------------------------------------------
   LIVE arm / disarm
   -------------------------------------------------------------------------- */
function armConfirm(dialog) {
  const reviewing = liveStateInfo().state === "ready";
  return dialogFrame({
    title: reviewing ? "LIVE scope" : "Review and arm LIVE",
    sub: reviewing
      ? "LIVE is armed in this illustrative state. Review the binding and scope below."
      : "Arming authorizes AXIOM to submit real orders for the reviewed plan and bound account.",
    badge: badge("LIVE", "live", { plain: true }) + " " + badge(reviewing ? "Armed" : "Not armed", reviewing ? "danger" : "neutral", { plain: true }),
    body:
      (state.demoChecks
        ? notice({
            tone: "warn",
            title: "Illustrative preview",
            text: "Strategy, risk, and market-data checks are treated as passing only for this design preview. No live authorization exists and this prototype cannot send an order.",
          })
        : "") +
      '<div class="dialog__section"><div class="dialog__facts">' +
      '<div class="kv"><dt class="kv__k">' + (reviewing ? "Bound account" : "Account to bind") + '</dt><dd class="kv__v mono">' + (selectedAccount() ? maskHTML(selectedAccount().mask) + " · " + esc(selectedAccount().server) : "None") + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">MT5 readback</dt><dd class="kv__v">' + (accountStatus() === "match" ? badge("Matches", "ok", { plain: true, icon: "check" }) : badge(accountStatusInfo().title, "warn", { plain: true })) + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Plan</dt><dd class="kv__v">' + esc(STRATEGY.name) + " · v" + esc(STRATEGY.version) + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Instrument</dt><dd class="kv__v mono">EURUSD.a · M1</dd></div>' +
      '<div class="kv"><dt class="kv__k">Risk per trade</dt><dd class="kv__v">0.50% · 4 max positions</dd></div>' +
      '<div class="kv"><dt class="kv__k">Daily loss</dt><dd class="kv__v">2.0%</dd></div>' +
      "</div></div>" +
      '<ul class="checklist">' +
      ["Account identity verified by MT5 readback", "Trading mode confirmed for this account", "Strategy admitted for live execution", "Risk limits validated", "Market data fresh for every mapped symbol", "No unresolved LIVE recovery item"].map(function (t) {
        return '<li class="checklist__item checklist__item--pass"><span class="checklist__mark">' + icon("check", "", 12) + "</span><div><div class=\"checklist__title\">" + t + "</div></div></li>";
      }).join("") +
      "</ul>" +
      (reviewing
        ? notice({
            tone: "warn",
            title: "Disarming stops new submissions only",
            text: "Existing broker orders and open positions are not cancelled or closed.",
          })
        : '<div class="dialog__section" style="margin-top:16px"><label class="check"><input type="checkbox" id="arm-ack">' +
          "<span>I have reviewed the bound account, plan, instrument, and limits.</span></label>" +
          '<div class="field" style="margin-top:12px"><label for="arm-phrase">Type <span class="mono">ARM LIVE</span> to confirm</label>' +
          '<input class="input input--mono" id="arm-phrase" autocomplete="off" spellcheck="false" placeholder="Type ARM LIVE"></div>' +
          '<p class="notice tone--danger" id="arm-error" hidden role="alert" style="margin-top:12px">Enter the phrase and confirm the review before arming.</p></div>'),
    foot: dialogFoot(
      btn("Cancel", { action: "close-dialog", variant: "secondary" }) +
        (reviewing
          ? btn("Disarm LIVE", { action: "open-disarm", variant: "danger-quiet", icon: "lock" })
          : btn("Arm LIVE", { action: "confirm-arm", variant: "danger", icon: "shield", attrs: "data-autofocus" })),
      reviewing ? "LIVE is armed in an illustrative preview state." : "Arming does not place an order by itself. It authorizes the reviewed plan."
    ),
    wide: true,
  });
}

function disarmConfirm() {
  return dialogFrame({
    title: "Disarm LIVE?",
    sub: "AXIOM stops submitting new orders for the bound account.",
    badge: badge("Consequential", "warn", { plain: true, icon: "lock" }),
    body:
      notice({
        tone: "warn",
        title: "Existing broker orders remain",
        text: "Disarming does not cancel pending orders, close positions, or change protection levels. Those actions are separate and are not offered here.",
      }),
    foot: dialogFoot(
      btn("Keep LIVE armed", { action: "close-dialog", variant: "secondary" }) +
        btn("Disarm LIVE", { action: "confirm-disarm", variant: "danger-quiet", icon: "lock", attrs: "data-autofocus" }),
      "The disarm action and its time are added to the audit record."
    ),
  });
}

/* --------------------------------------------------------------------------
   Symbol mapping
   -------------------------------------------------------------------------- */
function mapSymbol(dialog) {
  const s = state.symbols.find(function (x) { return x.broker === dialog.broker; });
  const options = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "EURGBP", "EURJPY", "GBPJPY", "XAUUSD", "XAGUSD"];
  return dialogFrame({
    title: "Map broker symbol",
    sub: "Choose the AXIOM symbol this broker symbol represents.",
    badge: badge("AXIOM mapping", "neutral", { plain: true, icon: "map" }),
    body:
      '<div class="dialog__section"><div class="dialog__facts">' +
      '<div class="kv"><dt class="kv__k">Broker symbol</dt><dd class="kv__v mono">' + esc(s ? s.broker : dialog.broker) + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Status</dt><dd class="kv__v">' + (s ? symbolStatusBadge(s.status) : "—") + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Spread</dt><dd class="kv__v mono">' + (s ? esc(s.spread) : "—") + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Last tick</dt><dd class="kv__v mono">' + (s ? esc(s.tick) : "—") + "</dd></div>" +
      "</div></div>" +
      '<div class="field"><label for="map-select">AXIOM symbol</label><select class="select" id="map-select">' +
      '<option value="">Choose a symbol</option>' +
      options.map(function (o) { return '<option value="' + o + '">' + o + "</option>"; }).join("") +
      "</select></div>" +
      '<p class="notice tone--danger" id="map-error" hidden role="alert">Choose an AXIOM symbol before saving.</p>' +
      notice({
        tone: "info",
        title: "Mapping is local to AXIOM",
        text: "This does not rename or change the symbol in MT5. A mapped symbol with no fresh ticks still stays stale or missing.",
      }),
    foot: dialogFoot(
      btn("Cancel", { action: "close-dialog", variant: "secondary" }) +
        btn("Save mapping", { action: "confirm-map", variant: "primary", icon: "check", attrs: "data-autofocus" })
    ),
  });
}

/* --------------------------------------------------------------------------
   Broker read and recovery records
   -------------------------------------------------------------------------- */
function readBrokerConfirm() {
  return dialogFrame({
    title: "Read broker state?",
    sub: "AXIOM reads records for the active MT5 account. This is read-only.",
    badge: badge("Read-only", "ok", { plain: true, icon: "shield" }),
    body:
      '<div class="dialog__section"><div class="dialog__facts">' +
      '<div class="kv"><dt class="kv__k">Account</dt><dd class="kv__v mono">' + (state.mt5 && state.mt5.available ? maskHTML(state.mt5.mask) + " · " + esc(state.mt5.server) : "Not read") + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Reads</dt><dd class="kv__v">Positions · pending orders · recent deals</dd></div>' +
      '<div class="kv"><dt class="kv__k">Sends an order</dt><dd class="kv__v">No</dd></div>' +
      '<div class="kv"><dt class="kv__k">Changes protection</dt><dd class="kv__v">No</dd></div>' +
      "</div></div>" +
      notice({
        tone: "info",
        title: "What this cannot do",
        text: "The read cannot settle a PAPER outcome, retry a close, or create broker evidence that does not exist. If no deal is found, the recovery item stays unresolved.",
      }),
    foot: dialogFoot(
      btn("Cancel", { action: "close-dialog", variant: "secondary" }) +
        btn("Read broker state", { action: "confirm-read-broker", variant: "primary", icon: "refresh", attrs: "data-autofocus" }),
      "The read and its result are added to the audit record."
    ),
  });
}

function readResult() {
  return dialogFrame({
    title: "Broker state read",
    sub: "The broker returned positions, pending orders, and recent deals.",
    badge: badge("Read complete", "ok", { icon: "check" }),
    body:
      '<div class="dialog__section"><div class="dialog__facts">' +
      '<div class="kv"><dt class="kv__k">Open positions</dt><dd class="kv__v">0</dd></div>' +
      '<div class="kv"><dt class="kv__k">Pending orders</dt><dd class="kv__v">2</dd></div>' +
      '<div class="kv"><dt class="kv__k">Deals for the unresolved close</dt><dd class="kv__v">None found</dd></div>' +
      '<div class="kv"><dt class="kv__k">Read at</dt><dd class="kv__v mono">' + clockNow() + "</dd></div>" +
      "</div></div>" +
      notice({
        tone: "warn",
        title: "The unresolved PAPER close stays unresolved",
        text: "There is no broker record for a PAPER close, and this read did not create one. AXIOM keeps the item in recovery and does not mark it settled.",
      }),
    foot: dialogFoot(btn("Close", { action: "close-dialog", variant: "primary", attrs: "data-autofocus" })),
  });
}

function paperJournal() {
  return dialogFrame({
    title: "PAPER close journal",
    sub: "Local PAPER record for EURUSD.a. No MT5 reconciliation applies.",
    badge: badge("PAPER only", "paper", { plain: true }),
    body:
      '<div class="table-wrap"><table class="table"><caption class="sr-only">PAPER close journal</caption><thead><tr><th scope="col">Time</th><th scope="col">Event</th><th scope="col">Evidence</th></tr></thead><tbody>' +
      '<tr><td class="mono table__time">13:57:41</td><td>Close request accepted by the PAPER engine</td><td class="muted">Request id pp-8841</td></tr>' +
      '<tr><td class="mono table__time">13:58:02</td><td>No fill event recorded</td><td class="muted">PAPER journal</td></tr>' +
      '<tr><td class="mono table__time">14:02:15</td><td>Recovery scan · still unresolved</td><td class="muted">AXIOM recovery</td></tr>' +
      "</tbody></table></div>" +
      notice({
        tone: "info",
        title: "Why there is no reconcile button",
        text: "A PAPER close has no broker side. Reading MT5 cannot settle it, and AXIOM does not offer a reconciliation action that would only pretend to check.",
      }),
    foot: dialogFoot(btn("Close", { action: "close-dialog", variant: "primary", attrs: "data-autofocus" })),
    wide: true,
  });
}

function runRecord() {
  return dialogFrame({
    title: "Saved PAPER run record",
    sub: "Run ax-paper-20261121-2204 · stopped and saved",
    badge: badge("Saved state", "neutral", { plain: true, icon: "database" }),
    body:
      '<div class="dialog__section"><div class="dialog__facts">' +
      '<div class="kv"><dt class="kv__k">Mode</dt><dd class="kv__v">' + modeBadge("PAPER") + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Account attribution</dt><dd class="kv__v mono">35••••659</dd></div>' +
      '<div class="kv"><dt class="kv__k">Started</dt><dd class="kv__v mono">21 Nov 21:31:07</dd></div>' +
      '<div class="kv"><dt class="kv__k">Stopped</dt><dd class="kv__v mono">21 Nov 22:04:31</dd></div>' +
      '<div class="kv"><dt class="kv__k">Open positions</dt><dd class="kv__v">0</dd></div>' +
      '<div class="kv"><dt class="kv__k">Recovery state</dt><dd class="kv__v">Saved · readable</dd></div>' +
      "</div></div>" +
      notice({
        tone: "info",
        title: "Reading this record changes nothing",
        text: "It does not reopen the run, send an order, or alter the account binding.",
      }),
    foot: dialogFoot(btn("Close", { action: "close-dialog", variant: "primary", attrs: "data-autofocus" })),
  });
}

/* --------------------------------------------------------------------------
   Evidence and readback records
   -------------------------------------------------------------------------- */
function evidenceDialog() {
  return dialogFrame({
    title: "Strategy evidence package",
    sub: "ax-ev-20261118-0912 · reviewed 18 Nov 2026",
    badge: badge("3 of 5 checks pass", "warn", { plain: true }),
    body:
      '<ul class="checklist">' +
      STRATEGY.checks
        .map(function (c) {
          const pass = c.result === "Pass";
          return '<li class="checklist__item checklist__item--' + (pass ? "pass" : "fail") + '">' +
            '<span class="checklist__mark">' + icon(pass ? "check" : "x", "", 12) + "</span>" +
            '<div><div class="checklist__title">' + esc(c.title) + " " + badge(c.result, pass ? "ok" : "danger", { plain: true }) + "</div>" +
            '<div class="checklist__text">' + esc(c.detail) + "</div></div></li>";
        })
        .join("") +
      "</ul>" +
      notice({
        tone: "info",
        title: "Evidence is not an account check",
        text: "This package says nothing about whether MT5 and AXIOM agree on an account. Account verification is separate and always required.",
      }),
    foot: dialogFoot(btn("Close", { action: "close-dialog", variant: "primary", attrs: "data-autofocus" })),
    wide: true,
  });
}

function riskEvidence() {
  return dialogFrame({
    title: "Risk validation detail",
    sub: "Read values come from MT5; declared limits come from AXIOM's risk profile.",
    badge: badge("2 checks need attention", "warn", { plain: true }),
    body:
      '<div class="table-wrap"><table class="table"><caption class="sr-only">Risk validation detail</caption><thead><tr><th scope="col">Check</th><th scope="col">Result</th><th scope="col">Source</th></tr></thead><tbody>' +
      RISK_CHECKS.map(function (c) {
        return "<tr" + (c.result === "Warn" ? ' class="is-flagged"' : "") + "><td><strong>" + esc(c.check) + "</strong><div class=\"table__time\">" + esc(c.detail) + "</div></td><td>" +
          resultBadge(c.result) + '</td><td><span class="source-chip">' + icon("database", "", 12) + esc(c.source) + "</span></td></tr>";
      }).join("") +
      "</tbody></table></div>",
    foot: dialogFoot(btn("Close", { action: "close-dialog", variant: "primary", attrs: "data-autofocus" })),
    wide: true,
  });
}

function readbackDialog() {
  return dialogFrame({
    title: "MT5 readback record",
    sub: "The terminal is the source of truth for the active account.",
    badge: state.lastSwitch && state.lastSwitch.outcome === "failed"
      ? badge("Last attempt failed", "danger", { plain: true })
      : badge("Read-only record", "neutral", { plain: true, icon: "fileText" }),
    body:
      readbackTable(state.mt5) +
      notice({
        tone: "info",
        title: "Masking and retention",
        text: "Only a masked login is shown. Full account identifiers, tickets, passwords, and tokens are never written to the audit record or shown here.",
      }) +
      (state.lastSwitch && state.lastSwitch.outcome === "failed"
        ? notice({
            tone: "warn",
            title: "The failed attempt is still recorded",
            text: "A later successful read updates Active in MT5, but it does not rewrite the earlier failure. The audit trail keeps both facts.",
          })
        : ""),
    foot: dialogFoot(btn("Close", { action: "close-dialog", variant: "primary", attrs: "data-autofocus" })),
  });
}

function symbolReview(dialog) {
  const s = state.symbols.find(function (x) { return x.broker === dialog.broker; });
  return dialogFrame({
    title: "Symbol not returned by MT5",
    sub: "AXIOM will not substitute a similar broker symbol.",
    badge: badge("Missing", "danger", { plain: true, icon: "xCircle" }),
    body:
      '<div class="dialog__section"><div class="dialog__facts">' +
      '<div class="kv"><dt class="kv__k">Broker symbol</dt><dd class="kv__v mono">' + esc(s ? s.broker : dialog.broker) + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">AXIOM symbol</dt><dd class="kv__v mono">' + (s && s.axiom ? esc(s.axiom) : "None") + "</dd></div>" +
      '<div class="kv"><dt class="kv__k">Last tick</dt><dd class="kv__v">No data returned</dd></div>' +
      '<div class="kv"><dt class="kv__k">Mapping</dt><dd class="kv__v">' + (s && s.axiom ? "Mapped" : "Unmapped") + "</dd></div>" +
      "</div></div>" +
      notice({
        tone: "warn",
        title: "What to check",
        text: "Confirm in MetaTrader 5 that the account's Market Watch includes this symbol. AXIOM does not add symbols to MT5, and it does not borrow a price from another symbol.",
      }),
    foot: dialogFoot(btn("Close", { action: "close-dialog", variant: "primary", attrs: "data-autofocus" })),
  });
}

/* --------------------------------------------------------------------------
   Prototype drawer
   -------------------------------------------------------------------------- */
function drawerMarkup() {
  const info = accountStatusInfo();
  const live = liveStateInfo();
  const accountOptions = Object.keys(SCENARIOS)
    .map(function (key) {
      return '<label class="proto-option"><input type="radio" name="proto-scenario" data-proto="scenario" value="' + key + '"' +
        (state.scenario === key ? " checked" : "") + "><span><strong>" + esc(SCENARIOS[key].label) + "</strong>" +
        "<span>" + esc(SCENARIOS[key].hint) + "</span></span></label>";
    })
    .join("");
  const outcomes = [
    { value: "success", label: "Verified success", hint: "MT5 reads back the requested identity." },
    { value: "failed", label: "Login rejected", hint: "The request fails; no usable readback." },
    { value: "ambiguous", label: "Readback inconsistent", hint: "Two reads disagree; result stays unknown." },
  ]
    .map(function (o) {
      return '<label class="proto-option"><input type="radio" name="proto-outcome" data-proto="outcome" value="' + o.value + '"' +
        (state.switchOutcome === o.value ? " checked" : "") + "><span><strong>" + o.label + "</strong><span>" + o.hint + "</span></span></label>";
    })
    .join("");
  const livePresets = [
    { value: "auto", label: "Follow the actual state", hint: "No override." },
    { value: "blocked", label: "LIVE blocked", hint: "Account mismatch." },
    { value: "unconfirmed", label: "Mode unconfirmed", hint: "Accounts match; confirmation required." },
    { value: "disarmed", label: "Disarmed, all checks pass", hint: "Illustrative; LIVE can be reviewed." },
    { value: "ready", label: "Armed and ready", hint: "Illustrative; no order can be sent." },
  ]
    .map(function (o) {
      return '<label class="proto-option"><input type="radio" name="proto-live" data-proto="live" value="' + o.value + '"' +
        (state.livePreset === o.value ? " checked" : "") + "><span><strong>" + o.label + "</strong><span>" + o.hint + "</span></span></label>";
    })
    .join("");

  return (
    '<div class="scrim scrim--drawer" id="drawer-scrim">' +
    '<aside class="drawer" role="dialog" aria-modal="true" aria-labelledby="drawer-title" tabindex="-1">' +
    '<div class="drawer__head">' +
    '<div style="flex:1 1 auto"><div style="margin-bottom:5px">' + badge("Prototype", "warn", { plain: true, icon: "flask" }) + "</div>" +
    '<h2 id="drawer-title">Preview states</h2>' +
    '<p class="drawer__sub">Inspect the account and connection states without a terminal.</p></div>' +
    '<button type="button" class="btn btn--secondary btn--sm" data-action="close-drawer">' + icon("x", "", 14) + "<span>Close</span></button>" +
    "</div>" +
    '<div class="drawer__body">' +
    '<div class="proto-intro"><strong>Simulated MT5 responses.</strong> No terminal is connected in this prototype, no password is handled, and no order can be sent. State changes reset the walkthrough.</div>' +
    '<div class="proto-summary"><span class="proto-summary__label">Current state</span>' +
    '<span class="proto-summary__value">' + esc(info.title) + " · MT5 " + (state.connection === "disconnected" ? "disconnected" : "connected") + "</span>" +
    '<span class="muted" style="font-size:11px">' + esc(live.label) + " · " + esc(state.tradingMode) + " mode</span></div>" +
    '<fieldset class="proto-group"><legend>Account & connection</legend>' +
    '<p class="proto-group__hint">Each option sets a coherent account readback and AXIOM selection.</p>' +
    accountOptions + "</fieldset>" +
    '<fieldset class="proto-group"><legend>Switch readback result</legend>' +
    '<p class="proto-group__hint">Used the next time you request a switch in Account & terminal.</p>' +
    outcomes + "</fieldset>" +
    '<fieldset class="proto-group"><legend>LIVE indicator</legend>' +
    '<p class="proto-group__hint">Disarmed and ready are illustrative full states. Selecting one also sets the account to verified match.</p>' +
    livePresets + "</fieldset>" +
    '<fieldset class="proto-group"><legend>Loading state</legend>' +
    '<p class="proto-group__hint">Shows the blocking read state used by “Read MT5 again”.</p>' +
    btn("Show reading state", { action: "show-loading", icon: "refresh", sm: true }) + "</fieldset>" +
    '<div class="drawer__foot" style="padding:16px 0 0;border-top:1px solid var(--line);background:transparent;display:flex;gap:8px;flex-wrap:wrap">' +
    btn("Restart walkthrough", { action: "restart-walkthrough", variant: "primary", sm: true, icon: "refresh" }) +
    btn("Reset", { action: "reset-proto", sm: true }) +
    "</div></div></aside></div>"
  );
}
