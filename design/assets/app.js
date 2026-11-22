/* ==========================================================================
   AXIOM Forex workstation — interaction controller
   --------------------------------------------------------------------------
   The prototype is deliberately strict about what an action can claim:
     - A switch request is not success. Only a successful readback is.
     - A failed or ambiguous attempt leaves the active identity unread.
     - Connect only verifies; it never requests a login.
     - Every consequential action is reviewed in a dialog and recorded.
   ========================================================================== */

"use strict";

let returnFocus = null;
let lastFocusedKey = null;

/* --------------------------------------------------------------------------
   Render and announce
   -------------------------------------------------------------------------- */
function renderAll() {
  renderShell();
  renderPage();
  renderOverlay();
  document.body.classList.toggle("overlay-open", !!state.dialog || state.drawerOpen);
  syncSidebar();
}

function announce(message) {
  const live = document.getElementById("live-region");
  if (live) live.textContent = message;
}

function clearProgressTimer() {
  if (state.progressTimer) {
    clearInterval(state.progressTimer);
    state.progressTimer = null;
  }
  if (state.finishTimer) {
    clearTimeout(state.finishTimer);
    state.finishTimer = null;
  }
  if (state.loadTimer) {
    clearTimeout(state.loadTimer);
    state.loadTimer = null;
  }
}

/* --------------------------------------------------------------------------
   Routing
   -------------------------------------------------------------------------- */
function routeFromHash() {
  const raw = (window.location.hash || "").replace(/^#\/?/, "");
  return ROUTE_META[raw] ? raw : "overview";
}

function navigate(route) {
  if (location.hash === "#/" + route) {
    state.route = route;
    renderAll();
    return;
  }
  location.hash = "#/" + route;
}

/* --------------------------------------------------------------------------
   Dialogs and the prototype drawer
   -------------------------------------------------------------------------- */
function isDialogBlocking() {
  return !!(state.dialog && state.dialog.type === "progress");
}

function focusDialog() {
  const dialog = document.getElementById("dialog");
  if (!dialog) return;
  const preferred = dialog.querySelector("[data-autofocus]");
  const focusable = dialog.querySelectorAll(
    'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
  );
  const target = preferred || focusable[0] || dialog;
  try {
    target.focus();
  } catch (err) {
    dialog.focus();
  }
}

function openDialog(type, data) {
  if (isDialogBlocking()) return;
  returnFocus = document.activeElement;
  state.drawerOpen = false;
  state.dialog = Object.assign({ type: type }, data || {});
  renderOverlay();
  document.body.classList.add("overlay-open");
  focusDialog();
}

function closeDialog(options) {
  if (isDialogBlocking()) {
    announce("The request is still in progress. Wait for the readback to finish.");
    return;
  }
  const restore = !(options && options.keepFocus);
  state.dialog = null;
  renderOverlay();
  document.body.classList.toggle("overlay-open", state.drawerOpen);
  if (restore) restoreFocus();
}

function restoreFocus() {
  const el = returnFocus;
  returnFocus = null;
  if (el && document.contains(el) && !el.closest("[inert]")) {
    try {
      el.focus();
      return;
    } catch (err) {
      /* fall through */
    }
  }
  const main = document.getElementById("main");
  if (main) main.focus();
}

function openDrawer() {
  if (isDialogBlocking()) return;
  returnFocus = document.activeElement;
  state.dialog = null;
  state.drawerOpen = true;
  renderOverlay();
  document.body.classList.add("overlay-open");
  const drawer = document.querySelector(".drawer");
  if (drawer) {
    const first = drawer.querySelector("button, input, select, a[href]");
    (first || drawer).focus();
  }
}

function closeDrawer() {
  if (!state.drawerOpen) return;
  state.drawerOpen = false;
  renderOverlay();
  document.body.classList.remove("overlay-open");
  restoreFocus();
}

function toggleMenu(force) {
  state.menuOpen = force === undefined ? !state.menuOpen : force;
  renderShell();
  const button = document.querySelector('[data-action="toggle-menu"]');
  if (button) button.focus();
}

/* --------------------------------------------------------------------------
   Loading
   -------------------------------------------------------------------------- */
function startReading(message, detail, done) {
  closeDialog({ keepFocus: true });
  state.loading = { message: message, detail: detail };
  renderShell();
  renderPage();
  announce(message + ". " + detail);
  state.loadTimer = setTimeout(function () {
    state.loadTimer = null;
    state.loading = null;
    done();
    renderAll();
  }, 1700);
}

/* --------------------------------------------------------------------------
   Account read
   -------------------------------------------------------------------------- */
function identityChanged(before, after) {
  if (!before || !before.available || !after || !after.available) return true;
  return before.mask !== after.mask || before.server !== after.server || before.mode !== after.mode;
}

function performTerminalRead() {
  const previous = state.mt5;
  let readback;
  if (state.recheckTarget) {
    readback = mt5From(state.recheckTarget.id, clockNow());
    state.recheckTarget = null;
  } else if (previous && previous.available) {
    readback = Object.assign({}, previous, { readAt: clockNow() });
  } else {
    /* A terminal read that failed before can succeed now. The prototype
       returns the account it was actually on, which may still differ from
       AXIOM's selection. It never returns the selected identity to pretend
       agreement. */
    readback = mt5From("a2", clockNow());
  }
  const changed = identityChanged(previous, readback);
  state.mt5 = readback;
  state.lastReadAt = readback.readAt;
  if (changed) state.modeConfirmed = false;
  if (state.lastSwitch && (state.lastSwitch.outcome === "failed" || state.lastSwitch.outcome === "ambiguous")) {
    state.modeConfirmed = false;
  }
  const diffs = mismatchRows();
  const outcome = !selectedAccount() ? "unverified" : diffs.length ? "mismatch" : "match";
  if (state.lastSwitch && (state.lastSwitch.outcome === "failed" || state.lastSwitch.outcome === "ambiguous")) {
    state.lastSwitch = Object.assign({}, state.lastSwitch, {
      resolvedByReadAt: clockNow(),
      resolvedOutcome: outcome,
      resolvedIdentity: { mask: readback.mask, server: readback.server, mode: readback.mode },
    });
  }
  return { outcome: outcome, readback: readback, changed: changed };
}

function finishRead() {
  if (state.connection === "disconnected") {
    state.notice = {
      tone: "warn",
      title: "Still disconnected",
      text: "AXIOM has no terminal session, so it cannot read an account identity. No identity was inferred. Open MetaTrader 5 and connect again.",
    };
    addEvent({
      section: "Account",
      tone: "warn",
      title: "MT5 read attempted while disconnected",
      detail: "No session was available. AXIOM reported no identity and did not infer one.",
      source: "AXIOM connection check",
    });
    announce("No terminal session. No account identity was read.");
    return;
  }
  const result = performTerminalRead();
  const readback = result.readback;
  const afterFailed = state.lastSwitch && state.lastSwitch.resolvedByReadAt;

  let noticeState;
  if (result.outcome === "match") {
    noticeState = {
      tone: "ok",
      title: "MT5 read completed",
      text:
        "MT5 reports " +
        maskHTML(readback.mask) +
        " on " +
        esc(readback.server) +
        ", which agrees with AXIOM's selection. This read verified the account; it did not change it." +
        (afterFailed ? " The earlier switch attempt remains recorded as not verified." : "") +
        (state.modeConfirmed ? "" : " A fresh trading-mode confirmation is required."),
    };
  } else if (result.outcome === "mismatch") {
    noticeState = {
      tone: "warn",
      title: "MT5 read completed",
      text:
        "MT5 reports " + maskHTML(readback.mask) + " on " + esc(readback.server) +
        ". AXIOM expects " + (selectedAccount() ? maskHTML(selectedAccount().mask) + " on " + esc(selectedAccount().server) : "no account") +
        ". The identities still differ; LIVE controls stay blocked.",
    };
  } else {
    noticeState = {
      tone: "warn",
      title: "Account still unverified",
      text: "The read did not produce a comparable identity. No value was guessed and LIVE controls stay blocked.",
    };
  }
  state.notice = noticeState;
  addEvent({
    section: "Account",
    tone: result.outcome === "match" ? "ok" : "warn",
    title: "MT5 account read",
    detail:
      "Read " + readback.mask + " on " + readback.server + " (" + readback.mode + "). " +
      (result.outcome === "match" ? "It matches AXIOM's selection." : "It differs from AXIOM's selection."),
    account: readback.mask,
    source: "MT5 terminal",
    tag: result.outcome === "match" ? "Verified" : "Mismatch",
  });
  announce(noticeState.title + ". " + noticeState.text);
}

function readMT5() {
  if (state.loading) return;
  if (state.connection === "disconnected") {
    finishRead();
    renderAll();
    return;
  }
  startReading(
    "Reading the active account from MT5",
    "Reading login, server, account mode, and currency. This does not change the account.",
    finishRead
  );
}

/* --------------------------------------------------------------------------
   Connect & verify (read-only)
   -------------------------------------------------------------------------- */
function startConnect() {
  closeDialog({ keepFocus: true });
  runProgress("connect", null, finishConnect);
}

function finishConnect() {
  advanceClock(2);
  if (state.connection === "disconnected") {
    addEvent({
      section: "Account",
      tone: "warn",
      title: "Connect attempt failed",
      detail: "No terminal session was available. AXIOM did not read an identity and changed nothing.",
      source: "AXIOM connection check",
    });
    state.dialog = { type: "connect-result", outcome: "disconnected" };
    renderAll();
    focusDialog();
    return;
  }
  const result = performTerminalRead();
  addEvent({
    section: "Account",
    tone: result.outcome === "match" ? "ok" : "warn",
    title: "Connect & verify read",
    detail:
      "Read " + result.readback.mask + " on " + result.readback.server + ". " +
      (result.outcome === "match" ? "The account matches AXIOM's selection." : "The account does not match AXIOM's selection.") +
      " Connecting did not change the terminal.",
    account: result.readback.mask,
    source: "MT5 terminal",
    tag: result.outcome === "match" ? "Verified" : "Mismatch",
  });
  state.dialog = { type: "connect-result", outcome: result.outcome };
  renderAll();
  focusDialog();
}

/* --------------------------------------------------------------------------
   Account switch (requested → attempted → read back → verified)
   -------------------------------------------------------------------------- */
function startSwitch() {
  const can = canRequestSwitch();
  if (!can.ok) {
    announce(can.reason);
    return;
  }
  const requested = effectiveSelection();
  const requestedCopy = {
    id: requested.id,
    mask: requested.mask,
    server: requested.server,
    mode: requested.mode,
    currency: requested.currency,
  };
  state.dialog = {
    type: "progress",
    kind: "switch",
    requested: requestedCopy,
  };
  renderAll();
  focusDialog();
  addEvent({
    section: "Account",
    tone: "neutral",
    title: "Account switch requested",
    detail:
      "MT5 was asked to log in to " + requestedCopy.mask + " on " + requestedCopy.server +
      ". No success is recorded until the account is read back and verified.",
    account: requestedCopy.mask,
    source: "AXIOM account switch",
    tag: "Requested",
  });
  runProgress("switch", requestedCopy, function () {
    finishSwitch(requestedCopy);
  });
}

function finishSwitch(requested) {
  advanceClock(2);
  clearProgressTimer();
  const at = clockNow();
  const wasSelectedId = state.selectedId;

  if (state.switchOutcome === "success") {
    state.mt5 = mt5From(requested.id, at);
    state.selectedId = requested.id;
    state.previewId = null;
    state.lastReadAt = at;
    state.modeConfirmed = false;
    state.armed = false;
    state.livePreset = "auto";
    state.demoChecks = false;
    state.recheckTarget = null;
    state.lastSwitch = {
      outcome: "success",
      at: at,
      requested: requested,
      readback: { mask: state.mt5.mask, server: state.mt5.server, mode: state.mt5.mode, currency: state.mt5.currency },
    };
    addEvent({
      section: "Account",
      tone: "ok",
      title: "Account switch verified",
      detail:
        "MT5 readback confirms " + requested.mask + " on " + requested.server +
        ". AXIOM updated Active in MT5 and its selection. A fresh trading-mode confirmation is required.",
      account: requested.mask,
      source: "MT5 terminal",
      tag: "Verified",
    });
    addEvent({
      section: "Live controls",
      tone: "warn",
      title: "LIVE arming blocked after account switch",
      detail: "The account changed. PAPER or LIVE must be confirmed again before LIVE controls can be armed.",
      account: requested.mask,
      source: "AXIOM guard",
      tag: "Blocked",
    });
    state.dialog = { type: "switch-result", outcome: "success" };
  } else if (state.switchOutcome === "failed") {
    const previous = state.mt5;
    state.mt5 = {
      accountId: null,
      mask: "",
      server: "",
      mode: "",
      currency: "",
      available: false,
      readAt: state.lastReadAt,
      source: "Last successful read — not current after a failed switch",
      reason: "The login request failed before a usable readback.",
      build: previous ? previous.build : "4755",
    };
    state.recheckTarget = requested;
    state.readFailedAt = at;
    state.lastSwitch = {
      outcome: "failed",
      at: at,
      requested: requested,
      readback: null,
      previousMask: previous && previous.available ? previous.mask : null,
    };
    addEvent({
      section: "Account",
      tone: "danger",
      title: "Account switch failed",
      detail:
        "MT5 rejected the login request for " + requested.mask + " on " + requested.server +
        ". No account was read back. AXIOM does not assume the previous account is still active.",
      account: "—",
      source: "AXIOM account switch",
      tag: "Not verified",
    });
    addEvent({
      section: "Live controls",
      tone: "danger",
      title: "LIVE controls blocked",
      detail: "The terminal account cannot be verified after the failed switch.",
      account: "—",
      source: "AXIOM guard",
      tag: "Blocked",
    });
    state.modeConfirmed = false;
    state.dialog = { type: "switch-result", outcome: "failed" };
  } else {
    const previous = state.mt5;
    const firstRead = previous && previous.available
      ? { mask: previous.mask, server: previous.server }
      : { mask: "35••••659", server: "ICMarketsSC-Demo" };
    state.mt5 = {
      accountId: null,
      mask: "",
      server: "",
      mode: "",
      currency: "",
      available: false,
      readAt: state.lastReadAt,
      source: "Readback inconsistent — not verified",
      reason: "Two readbacks returned different identities.",
      build: previous ? previous.build : "4755",
    };
    state.recheckTarget = requested;
    state.readFailedAt = at;
    state.lastSwitch = {
      outcome: "ambiguous",
      at: at,
      requested: requested,
      firstRead: firstRead,
      secondRead: { mask: requested.mask, server: requested.server },
      readback: null,
    };
    addEvent({
      section: "Account",
      tone: "warn",
      title: "Account switch result unknown",
      detail:
        "Two MT5 readbacks disagreed after requesting " + requested.mask + ". AXIOM reported no verified identity and kept LIVE blocked.",
      account: "—",
      source: "AXIOM account switch",
      tag: "Ambiguous",
    });
    state.modeConfirmed = false;
    state.dialog = { type: "switch-result", outcome: "ambiguous" };
  }

  renderAll();
  focusDialog();
  announce(
    state.lastSwitch.outcome === "success"
      ? "Switch verified by MT5 readback. Trading mode confirmation is required."
      : state.lastSwitch.outcome === "failed"
      ? "Switch was attempted and not verified. No account identity is reported."
      : "Switch result is unknown. Two readbacks disagreed; no account identity is verified."
  );
}

/* --------------------------------------------------------------------------
   Generic progress
   -------------------------------------------------------------------------- */
function runProgress(kind, requested, finish) {
  clearProgressTimer();
  state.dialog = { type: "progress", kind: kind, requested: requested || null };
  renderAll();
  focusDialog();
  const stages = kind === "switch" ? SWITCH_STAGES : kind === "connect" ? CONNECT_STAGES : READ_STAGES;
  announce("Stage 1 of " + stages.length + ": " + stages[0].title + ".");
  let stage = 0;
  state.progressTimer = setInterval(function () {
    stage += 1;
    advanceClock(1);
    if (stage >= stages.length) {
      clearProgressTimer();
      const all = document.querySelectorAll("[data-stage]");
      all.forEach(function (el) {
        el.classList.remove("is-active");
        el.classList.add("is-done");
        const mark = el.querySelector(".stage__mark");
        if (mark) mark.innerHTML = icon("check", "", 12);
      });
      const live = document.getElementById("progress-live");
      if (live) live.textContent = "Readback complete. Comparing the identity.";
      state.finishTimer = setTimeout(function () {
        state.finishTimer = null;
        finish();
      }, 520);
      return;
    }
    updateProgress(stage, stages);
  }, 820);
}

function updateProgress(stage, stages) {
  document.querySelectorAll("[data-stage]").forEach(function (el) {
    const i = Number(el.dataset.stage);
    el.classList.toggle("is-done", i < stage);
    el.classList.toggle("is-active", i === stage);
    const mark = el.querySelector(".stage__mark");
    if (!mark) return;
    if (i < stage) mark.innerHTML = icon("check", "", 12);
    else if (i === stage) mark.innerHTML = '<span class="spinner spinner--sm" aria-hidden="true"></span>';
    else mark.textContent = String(i + 1);
  });
  const live = document.getElementById("progress-live");
  if (live && stages[stage]) {
    live.textContent = "Stage " + (stage + 1) + " of " + stages.length + ": " + stages[stage].title + ".";
  }
}

/* --------------------------------------------------------------------------
   Trading-mode confirmation
   -------------------------------------------------------------------------- */
function openModeDialog() {
  openDialog("mode-confirm");
}

function confirmMode() {
  const checked = document.querySelector('input[name="confirm-mode"]:checked');
  const mode = checked ? checked.value : "PAPER";
  const ack = document.getElementById("mode-live-ack");
  const error = document.getElementById("mode-error");
  if (mode === "LIVE" && (!ack || !ack.checked)) {
    if (error) {
      error.hidden = false;
      error.textContent = "Confirm the LIVE acknowledgement before continuing. Confirming LIVE can allow real orders once LIVE is armed.";
    }
    if (ack) ack.focus();
    announce("The LIVE acknowledgement is required.");
    return;
  }
  closeDialog({ keepFocus: true });
  state.tradingMode = mode;
  state.modeConfirmed = true;
  state.modeConfirmedAt = clockNow();
  state.armed = false;
  state.livePreset = "auto";
  state.demoChecks = false;
  addEvent({
    section: "Live controls",
    tone: mode === "LIVE" ? "warn" : "neutral",
    title: "Trading mode confirmed",
    detail:
      mode + " confirmed for " + (selectedAccount() ? selectedAccount().mask + " on " + selectedAccount().server : "the current selection") +
      ". This did not arm LIVE and did not send an order.",
    account: state.mt5 && state.mt5.available ? state.mt5.mask : "—",
    source: "AXIOM mode confirmation",
    tag: mode,
  });
  state.notice = {
    tone: mode === "LIVE" ? "warn" : "ok",
    title: mode === "PAPER" ? "PAPER confirmed" : "LIVE mode confirmed",
    text:
      mode === "PAPER"
        ? "PAPER uses simulated fills and never reaches MT5. LIVE controls remain blocked until every readiness check passes."
        : "LIVE mode is selected, but LIVE is not armed. LIVE controls remain blocked by strategy, risk, and market-data checks; no order was sent.",
  };
  announce(state.notice.title + ". " + state.notice.text);
  renderAll();
}

/* --------------------------------------------------------------------------
   PAPER start / stop
   -------------------------------------------------------------------------- */
function confirmPaper(intent) {
  closeDialog({ keepFocus: true });
  if (intent === "start") {
    state.paper = { status: "running", startedAt: clockNow() };
    addEvent({
      section: "System",
      tone: "neutral",
      title: "PAPER session started",
      detail: "Simulated fills only. No MT5 order was sent and the account was not changed.",
      source: "PAPER runner",
      tag: "PAPER",
    });
    state.notice = {
      tone: "ok",
      title: "PAPER session started",
      text: "AXIOM is running in PAPER mode with simulated fills. MT5 has not received an order.",
    };
  } else {
    state.paper = { status: "stopped", startedAt: null };
    addEvent({
      section: "System",
      tone: "neutral",
      title: "PAPER session stopped",
      detail: "The unresolved PAPER close was not settled by stopping. It remains in recovery.",
      source: "PAPER runner",
      tag: "PAPER",
    });
    state.notice = {
      tone: "info",
      title: "PAPER session stopped",
      text: "No position was closed and the unresolved PAPER close remains unresolved. Broker state was not touched.",
    };
  }
  announce(state.notice.title + ". " + state.notice.text);
  renderAll();
}

/* --------------------------------------------------------------------------
   LIVE arm / disarm (reviewed, illustrative)
   -------------------------------------------------------------------------- */
function confirmArm() {
  const ack = document.getElementById("arm-ack");
  const phrase = document.getElementById("arm-phrase");
  const error = document.getElementById("arm-error");
  const typed = phrase ? phrase.value.trim() : "";
  const phraseRequired = state.settings.armingPhrase === "true";
  if (!ack || !ack.checked || (phraseRequired && typed !== "ARM LIVE")) {
    if (error) {
      error.hidden = false;
      error.textContent = !ack || !ack.checked
        ? "Confirm the review acknowledgement before arming."
        : "Type ARM LIVE exactly to confirm the review.";
    }
    if (!ack || !ack.checked) ack && ack.focus();
    else phrase && phrase.focus();
    announce("The LIVE arm review is incomplete.");
    return;
  }
  closeDialog({ keepFocus: true });
  state.armed = true;
  state.demoChecks = true;
  state.livePreset = "ready";
  state.tradingMode = "LIVE";
  addEvent({
    section: "Live controls",
    tone: "danger",
    title: "LIVE armed (illustrative)",
    detail:
      "The reviewed plan was armed for " + (selectedAccount() ? selectedAccount().mask : "the selected account") +
      " in an illustrative prototype state. No live authorization exists and no order was sent.",
    account: selectedAccount() ? selectedAccount().mask : "—",
    source: "AXIOM LIVE review",
    tag: "Armed",
  });
  state.notice = {
    tone: "warn",
    title: "LIVE armed in an illustrative preview",
    text: "This is a design state, not a live authorization. No order can be sent from this prototype. Existing broker orders would remain if LIVE were disarmed.",
  };
  announce("LIVE armed in an illustrative preview. No order was sent.");
  renderAll();
}

function confirmDisarm() {
  closeDialog({ keepFocus: true });
  state.armed = false;
  state.livePreset = "disarmed";
  state.demoChecks = true;
  addEvent({
    section: "Live controls",
    tone: "neutral",
    title: "LIVE disarmed",
    detail: "AXIOM stopped new submissions. Existing broker orders and positions were not changed.",
    account: selectedAccount() ? selectedAccount().mask : "—",
    source: "AXIOM LIVE review",
    tag: "Disarmed",
  });
  state.notice = {
    tone: "info",
    title: "LIVE disarmed",
    text: "New submissions are stopped. Existing broker orders, positions, and protection levels were not changed.",
  };
  announce("LIVE disarmed. Existing broker orders were not changed.");
  renderAll();
}

/* --------------------------------------------------------------------------
   Symbol actions
   -------------------------------------------------------------------------- */
function confirmMapping() {
  const select = document.getElementById("map-select");
  const error = document.getElementById("map-error");
  const broker = state.dialog ? state.dialog.broker : null;
  if (!select || !select.value) {
    if (error) error.hidden = false;
    if (select) select.focus();
    announce("Choose an AXIOM symbol before saving.");
    return;
  }
  const symbol = state.symbols.find(function (s) { return s.broker === broker; });
  if (!symbol) return;
  const mappedTo = select.value;
  const previousStatus = symbol.status;
  symbol.axiom = mappedTo;
  symbol.status = "Live";
  closeDialog({ keepFocus: true });
  advanceClock(1);
  addEvent({
    section: "Market data",
    tone: "neutral",
    title: "Symbol mapping saved",
    detail:
      broker + " mapped to " + mappedTo + " in AXIOM. MT5 was not changed. Previous status: " + previousStatus + ".",
    source: "AXIOM symbol settings",
    tag: "Mapped",
  });
  state.notice = {
    tone: "ok",
    title: "Mapping saved",
    text: broker + " now maps to " + mappedTo + ". This changes AXIOM's mapping only; the broker symbol in MT5 is unchanged.",
  };
  announce(state.notice.title + ". " + state.notice.text);
  renderAll();
}

function readSymbol(broker) {
  const symbol = state.symbols.find(function (s) { return s.broker === broker; });
  if (!symbol) return;
  advanceClock(1);
  symbol.status = "Live";
  symbol.tick = clockNow();
  addEvent({
    section: "Market data",
    tone: "ok",
    title: "Symbol re-read",
    detail: broker + " returned a fresh tick at " + symbol.tick + ". The rest of the catalogue is unchanged.",
    source: "MT5 symbol catalogue",
  });
  state.notice = {
    tone: "ok",
    title: broker + " is fresh",
    text: "The last tick is now " + symbol.tick + ". Freshness applies to this symbol only.",
  };
  announce(state.notice.title + ".");
  renderAll();
}

function refreshSymbols() {
  if (state.loading) return;
  startReading(
    "Refreshing the MT5 symbol list",
    "Reading broker names, spread, and last tick. Existing mappings are preserved.",
    function () {
      state.symbolLastRefresh = clockNow();
      addEvent({
        section: "Market data",
        tone: "warn",
        title: "Symbol catalogue refreshed",
        detail: "12 broker symbols read: 6 live, 2 stale, 2 missing, 2 unmapped. No mapping was changed.",
        source: "MT5 symbol catalogue",
      });
      state.notice = {
        tone: "warn",
        title: "Symbol list refreshed",
        text: "12 symbols read. Two are stale and two are missing; mapping is unchanged. Fresh data is still required before strategy evaluation.",
      };
      announce(state.notice.title + ". " + state.notice.text);
    }
  );
}

/* --------------------------------------------------------------------------
   Broker read / recovery
   -------------------------------------------------------------------------- */
function startBrokerRead() {
  closeDialog({ keepFocus: true });
  runProgress("read", null, function () {
    addEvent({
      section: "Orders",
      tone: "warn",
      title: "Broker state read (read-only)",
      detail:
        "Read 0 positions, 2 pending orders, and recent deals for 35••••659. No deal was found for the unresolved EURUSD.a close. No order, close, or stop was sent.",
      source: "MT5 terminal",
      tag: "Read-only",
    });
    state.dialog = { type: "read-result" };
    renderAll();
    focusDialog();
    announce("Broker state read. The unresolved PAPER close remains unresolved.");
  });
}

/* --------------------------------------------------------------------------
   Settings
   -------------------------------------------------------------------------- */
function syncSettingsDirty() {
  state.settingsDirty = JSON.stringify(state.settings) !== JSON.stringify(state.settingsSaved);
  const bar = document.getElementById("save-bar");
  if (bar) bar.hidden = !state.settingsDirty;
}

function saveSettings() {
  if (!String(state.settings.terminalPath || "").trim()) {
    state.notice = {
      tone: "danger",
      title: "Terminal path is required",
      text: "AXIOM cannot save an empty terminal path. Nothing was written.",
    };
    announce(state.notice.title);
    renderAll();
    const input = document.querySelector('[data-setting="terminalPath"]');
    if (input) input.focus();
    return;
  }
  advanceClock(2);
  state.settingsSaved = Object.assign({}, state.settings);
  state.settingsDirty = false;
  state.settingsSavedAt = clockNow();
  addEvent({
    section: "Settings",
    tone: "neutral",
    title: "Settings saved",
    detail:
      "Terminal path, symbol suffix, timeouts, and mode preferences saved to mt5_settings.local.json. MT5 was not changed and no secret was written.",
    source: "AXIOM settings",
  });
  state.notice = {
    tone: "ok",
    title: "Settings saved",
    text: "Saved to mt5_settings.local.json at " + state.settingsSavedAt + ". MT5 was not changed. No password or token was written.",
  };
  announce(state.notice.title + ". " + state.notice.text);
  renderAll();
}

/* --------------------------------------------------------------------------
   Selection preview
   -------------------------------------------------------------------------- */
function selectAccount(id) {
  state.previewId = id === state.selectedId ? null : id;
  state.notice = null;
  renderAll();
  const radio = document.querySelector('[data-focus-key="account-radio-' + id + '"]');
  if (radio) radio.focus();
  announce(
    state.previewId
      ? "Previewing " + (previewAccount() ? previewAccount().mask : "the account") + ". AXIOM's saved selection and MT5 are unchanged."
      : "Preview cleared. The saved AXIOM selection is unchanged."
  );
}

function saveSelection() {
  if (!canSaveSelectionPreview()) return;
  const account = previewAccount();
  state.selectedId = account.id;
  state.previewId = null;
  state.modeConfirmed = false;
  advanceClock(1);
  const status = accountStatus();
  addEvent({
    section: "Account",
    tone: "neutral",
    title: "AXIOM selection saved",
    detail:
      "AXIOM's selected account changed to " + account.mask + " on " + account.server +
      ". MT5 was not changed and no switch was requested.",
    account: account.mask,
    source: "AXIOM account selection",
    tag: "Saved",
  });
  state.notice = {
    tone: status === "match" ? "ok" : "warn",
    title: status === "match" ? "Selection matches the active MT5 account" : "AXIOM selection saved",
    text:
      status === "match"
        ? "AXIOM now expects " + account.mask + " on " + account.server + ", which matches the active MT5 readback. MT5 was not changed. Confirm the trading mode again."
        : "AXIOM now expects " + account.mask + " on " + account.server + ". MT5 still reports " +
          (state.mt5 && state.mt5.available ? state.mt5.mask + " on " + state.mt5.server : "no readable identity") +
          "; the identities differ. MT5 was not changed.",
  };
  announce(state.notice.title + ". " + state.notice.text);
  renderAll();
}

/* --------------------------------------------------------------------------
   Click actions
   -------------------------------------------------------------------------- */
function handleAction(action, el) {
  switch (action) {
    case "toggle-menu":
      toggleMenu();
      break;
    case "close-menu":
      toggleMenu(false);
      break;
    case "open-drawer":
      openDrawer();
      break;
    case "close-drawer":
      closeDrawer();
      break;
    case "close-dialog":
      closeDialog();
      break;
    case "dismiss-notice":
      state.notice = null;
      renderPage();
      break;
    case "open-switch":
      openDialog("switch-confirm");
      break;
    case "confirm-switch":
      startSwitch();
      break;
    case "open-connect":
      openDialog("connect-confirm");
      break;
    case "confirm-connect":
      startConnect();
      break;
    case "read-mt5":
      readMT5();
      break;
    case "read-from-dialog":
      closeDialog({ keepFocus: true });
      readMT5();
      break;
    case "open-mode-prompt":
      openModeDialog();
      break;
    case "confirm-mode":
      confirmMode();
      break;
    case "confirm-mode-from-result":
      closeDialog({ keepFocus: true });
      navigate("live");
      setTimeout(openModeDialog, 40);
      break;
    case "open-start-paper":
      openDialog("paper-confirm", { intent: "start" });
      break;
    case "open-stop-paper":
      openDialog("paper-confirm", { intent: "stop" });
      break;
    case "confirm-start-paper":
      confirmPaper("start");
      break;
    case "confirm-stop-paper":
      confirmPaper("stop");
      break;
    case "open-arm":
      if (liveStateInfo().state !== "disarmed" && liveStateInfo().state !== "ready") {
        announce(liveStateInfo().detail);
      } else {
        openDialog("arm-confirm");
      }
      break;
    case "confirm-arm":
      confirmArm();
      break;
    case "open-disarm":
      openDialog("disarm-confirm");
      break;
    case "confirm-disarm":
      confirmDisarm();
      break;
    case "open-map":
      openDialog("map-symbol", { broker: el.dataset.value });
      break;
    case "confirm-map":
      confirmMapping();
      break;
    case "review-symbol":
      openDialog("symbol-review", { broker: el.dataset.value });
      break;
    case "read-symbol":
      readSymbol(el.dataset.value);
      break;
    case "refresh-symbols":
      refreshSymbols();
      break;
    case "set-symbol-filter":
      state.symbolFilter = el.dataset.value;
      renderPage();
      focusPageKey("symbol-search");
      break;
    case "clear-symbols":
      state.symbolQuery = "";
      state.symbolFilter = "all";
      renderPage();
      announce("Symbol filters cleared.");
      break;
    case "open-read-broker":
      if (!state.mt5 || !state.mt5.available) {
        state.notice = {
          tone: "warn",
          title: "No readable account",
          text: "AXIOM has no verified MT5 account to scope a broker read. Read the account first; nothing was sent.",
        };
        renderAll();
        announce(state.notice.title + ". " + state.notice.text);
      } else {
        openDialog("read-broker-confirm");
      }
      break;
    case "confirm-read-broker":
      startBrokerRead();
      break;
    case "open-paper-journal":
      openDialog("paper-journal");
      break;
    case "open-run-record":
      openDialog("run-record");
      break;
    case "open-evidence":
      openDialog("evidence");
      break;
    case "open-risk-evidence":
      openDialog("risk-evidence");
      break;
    case "open-readback":
      openDialog("readback");
      break;
    case "set-order-tab":
      state.orderTab = el.dataset.value;
      renderPage();
      focusPageKey("tab-" + state.orderTab);
      break;
    case "clear-orders":
      state.orderQuery = "";
      renderPage();
      announce("Order search cleared.");
      break;
    case "filter-activity":
      state.activityFilter = el.dataset.value;
      renderPage();
      focusPageKey("activity-filter-" + state.activityFilter);
      break;
    case "clear-activity":
      state.activityQuery = "";
      state.activityFilter = "all";
      renderPage();
      announce("Activity filters cleared.");
      break;
    case "clear-selector":
      state.selectorQuery = "";
      renderPage();
      focusPageKey("selector-search");
      break;
    case "select-account":
      selectAccount(el.dataset.value);
      break;
    case "save-selection":
      saveSelection();
      break;
    case "revert-preview":
      state.previewId = null;
      state.notice = null;
      renderAll();
      announce("Selection preview cleared. AXIOM's saved selection is unchanged.");
      break;
    case "scroll-to":
      scrollToSection(el.dataset.value);
      break;
    case "open-route":
      navigate(el.dataset.value);
      break;
    case "return-overview":
      closeDialog({ keepFocus: true });
      navigate("overview");
      break;
    case "return-account":
      closeDialog({ keepFocus: true });
      navigate("account");
      break;
    case "return-account-scroll":
      closeDialog({ keepFocus: true });
      navigate("account");
      setTimeout(function () { scrollToSection("identity-section"); }, 80);
      break;
    case "review-account-after-switch":
      closeDialog({ keepFocus: true });
      navigate("account");
      setTimeout(function () { scrollToSection("identity-section"); }, 80);
      break;
    case "save-settings":
      saveSettings();
      break;
    case "revert-settings":
      state.settings = Object.assign({}, state.settingsSaved);
      state.settingsDirty = false;
      state.notice = {
        tone: "info",
        title: "Unsaved changes reverted",
        text: "The form shows the last saved values. Nothing on disk was changed.",
      };
      renderAll();
      announce(state.notice.title + ".");
      break;
    case "set-live-auto":
      state.livePreset = "auto";
      state.demoChecks = false;
      state.armed = false;
      state.notice = {
        tone: "info",
        title: "Preview state cleared",
        text: "LIVE now follows the actual account and readiness state. Strategy, risk, and market-data checks are unresolved again.",
      };
      renderAll();
      announce(state.notice.title + ".");
      break;
    case "show-loading":
      closeDrawer();
      readMT5();
      break;
    case "restart-walkthrough":
      clearProgressTimer();
      applyScenario("mismatch-login", { silent: true });
      state.dialog = null;
      state.drawerOpen = false;
      state.notice = {
        tone: "info",
        title: "Walkthrough restarted",
        text: "The prototype is back at the account mismatch state. Start with the status summary, compare identities, then request a switch.",
      };
      try {
        history.replaceState(null, "", "#/account");
      } catch (err) {
        window.location.hash = "#/account";
      }
      state.route = "account";
      renderAll();
      window.scrollTo(0, 0);
      announce(state.notice.title + ". " + state.notice.text);
      break;
    case "reset-proto":
      clearProgressTimer();
      applyScenario("mismatch-login", { silent: true });
      state.dialog = null;
      state.drawerOpen = false;
      state.notice = {
        tone: "info",
        title: "Prototype reset",
        text: "Account, connection, readback, and LIVE preview states are back to their defaults.",
      };
      try {
        history.replaceState(null, "", "#/overview");
      } catch (err) {
        window.location.hash = "#/overview";
      }
      state.route = "overview";
      renderAll();
      window.scrollTo(0, 0);
      announce(state.notice.title + ".");
      break;
    case "reconcile-blocked":
      announce("A PAPER close cannot be reconciled from MT5. No broker record exists for it.");
      break;
    case "reset-blocked":
      announce("Reset is not available in this design prototype.");
      break;
    case "validation-blocked":
      announce("A fresh out-of-sample window is required before validation can run.");
      break;
    default:
      break;
  }
}

function focusPageKey(key) {
  if (!key) return;
  const el = document.querySelector('[data-focus-key="' + key + '"]');
  if (el) {
    el.focus();
    if (typeof el.setSelectionRange === "function" && typeof el.value === "string") {
      try {
        el.setSelectionRange(el.value.length, el.value.length);
      } catch (err) {
        /* number inputs do not support selection ranges */
      }
    }
  }
}

function scrollToSection(id) {
  const el = document.getElementById(id);
  if (!el) return;
  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  el.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
  el.setAttribute("tabindex", "-1");
  el.focus({ preventScroll: true });
}

/* --------------------------------------------------------------------------
   Change / input handlers
   -------------------------------------------------------------------------- */
function handleChange(event) {
  const target = event.target;

  if (target.matches("[data-proto]")) {
    const kind = target.dataset.proto;
    if (kind === "scenario") {
      applyScenario(target.value);
      renderAll();
    } else if (kind === "outcome") {
      state.switchOutcome = target.value;
      announce("Next switch result set to " + target.value + ".");
    } else if (kind === "live") {
      applyLivePreset(target.value);
      renderAll();
    }
    renderOverlay();
    const again = document.querySelector('[data-proto="' + kind + '"][value="' + target.value + '"]');
    if (again) again.focus();
    return;
  }

  if (target.matches("[data-radio='account']")) {
    selectAccount(target.value);
    return;
  }

  if (target.matches("[data-filter='symbol-status']")) {
    state.symbolFilter = target.value;
    renderPage();
    focusPageKey("symbol-search");
    return;
  }

  if (target.id === "provide-password") {
    const field = document.getElementById("password-field");
    const path = document.getElementById("password-path");
    if (field) field.hidden = !target.checked;
    if (path) path.hidden = target.checked;
    if (target.checked) {
      const input = document.getElementById("switch-password");
      if (input) input.focus();
    }
    return;
  }

  if (target.matches("[data-setting]")) {
    const key = target.dataset.setting;
    state.settings[key] = target.type === "checkbox" ? (target.checked ? "true" : "false") : target.value;
    syncSettingsDirty();
    return;
  }
}

function handleInput(event) {
  const target = event.target;

  if (target.matches("[data-setting]")) {
    const key = target.dataset.setting;
    state.settings[key] = target.type === "checkbox" ? (target.checked ? "true" : "false") : target.value;
    syncSettingsDirty();
    return;
  }

  const filter = target.dataset.filter;
  if (!filter) return;
  if (filter === "selector") {
    state.selectorQuery = target.value;
    lastFocusedKey = target.dataset.focusKey;
    renderPage();
    focusPageKey(lastFocusedKey);
  } else if (filter === "symbol-search") {
    state.symbolQuery = target.value;
    lastFocusedKey = target.dataset.focusKey;
    renderPage();
    focusPageKey(lastFocusedKey);
  } else if (filter === "order-search") {
    state.orderQuery = target.value;
    lastFocusedKey = target.dataset.focusKey;
    renderPage();
    focusPageKey(lastFocusedKey);
  } else if (filter === "activity-search") {
    state.activityQuery = target.value;
    lastFocusedKey = target.dataset.focusKey;
    renderPage();
    focusPageKey(lastFocusedKey);
  }
}

/* --------------------------------------------------------------------------
   Keyboard behaviour
   -------------------------------------------------------------------------- */
function trapFocus(event, container) {
  const focusable = Array.prototype.slice.call(
    container.querySelectorAll(
      'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
    )
  );
  if (!focusable.length) {
    event.preventDefault();
    container.focus();
    return;
  }
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && (document.activeElement === first || document.activeElement === container)) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

function handleKeydown(event) {
  const tab = event.target.closest ? event.target.closest('[role="tab"]') : null;
  if (tab && ["ArrowLeft", "ArrowRight", "Home", "End"].indexOf(event.key) >= 0) {
    const list = tab.closest('[role="tablist"]');
    const tabs = list ? Array.prototype.slice.call(list.querySelectorAll('[role="tab"]')) : [];
    if (tabs.length) {
      const index = tabs.indexOf(tab);
      const next =
        event.key === "Home"
          ? 0
          : event.key === "End"
          ? tabs.length - 1
          : event.key === "ArrowLeft"
          ? (index - 1 + tabs.length) % tabs.length
          : (index + 1) % tabs.length;
      event.preventDefault();
      tabs[next].focus();
      tabs[next].click();
      return;
    }
  }

  if (event.key === "Escape") {
    if (state.dialog) {
      if (isDialogBlocking()) {
        announce("The request is still in progress. Wait for the readback to finish.");
        event.preventDefault();
      } else {
        closeDialog();
        event.preventDefault();
      }
      return;
    }
    if (state.drawerOpen) {
      closeDrawer();
      event.preventDefault();
      return;
    }
    if (state.menuOpen) {
      toggleMenu(false);
      event.preventDefault();
    }
    return;
  }

  if (event.key === "Tab") {
    const dialog = document.getElementById("dialog");
    if (dialog) {
      trapFocus(event, dialog);
      return;
    }
    const drawer = document.querySelector(".drawer");
    if (drawer) {
      trapFocus(event, drawer);
    }
    return;
  }

  if (event.key === "?" && !state.dialog && !state.drawerOpen) {
    const tag = (event.target.tagName || "").toLowerCase();
    if (["input", "textarea", "select"].indexOf(tag) < 0 && !event.target.isContentEditable) {
      event.preventDefault();
      openDrawer();
    }
  }
}

/* --------------------------------------------------------------------------
   Wiring
   -------------------------------------------------------------------------- */
function init() {
  state.route = routeFromHash();
  if (!window.location.hash) {
    try {
      history.replaceState(null, "", "#/overview");
    } catch (err) {
      window.location.hash = "#/overview";
    }
  }

  document.addEventListener("click", function (event) {
    const actionEl = event.target.closest("[data-action]");
    if (!actionEl) {
      if (event.target.id === "dialog-scrim" && state.dialog && !isDialogBlocking()) {
        closeDialog();
      } else if (event.target.id === "drawer-scrim") {
        closeDrawer();
      }
      return;
    }
    if (actionEl.getAttribute("aria-disabled") === "true") {
      event.preventDefault();
      const reason = actionEl.dataset.blocked || "This action is unavailable.";
      announce(reason);
      const group = actionEl.closest(".mode-card, .summary-panel, .action-group, .dialog, .card");
      const hint = group ? group.querySelector(".blocked-reason") : null;
      if (hint) hint.scrollIntoView({ block: "nearest" });
      return;
    }
    if (actionEl.tagName === "A") return;
    event.preventDefault();
    handleAction(actionEl.dataset.action, actionEl);
  });

  document.addEventListener("change", handleChange);
  document.addEventListener("input", handleInput);
  document.addEventListener("keydown", handleKeydown);

  document.addEventListener("click", function (event) {
    const toggle = event.target.closest('[data-action="toggle-password"]');
    if (!toggle) return;
    const wrapper = toggle.closest(".field__row");
    const input = wrapper ? wrapper.querySelector("input") : null;
    if (!input) return;
    const showing = input.type === "text";
    input.type = showing ? "password" : "text";
    toggle.setAttribute("aria-pressed", showing ? "false" : "true");
    toggle.textContent = showing ? "Show" : "Hide";
    input.focus();
  });

  window.addEventListener("hashchange", function () {
    clearProgressTimer();
    state.loading = null;
    if (state.dialog && !isDialogBlocking()) state.dialog = null;
    if (!isDialogBlocking()) state.drawerOpen = false;
    state.route = routeFromHash();
    state.notice = null;
    state.menuOpen = false;
    renderAll();
    window.scrollTo(0, 0);
    announce((ROUTE_META[state.route] || ROUTE_META.overview).title + " page.");
  });

  window.addEventListener("resize", syncSidebar);

  renderAll();
}

init();
