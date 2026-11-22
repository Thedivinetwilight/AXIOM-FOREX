/* ==========================================================================
   AXIOM Forex workstation — page renderers
   ========================================================================== */

"use strict";

const ROUTE_META = {
  overview: { title: "Overview" },
  account: { title: "Account & terminal" },
  market: { title: "Market data" },
  strategy: { title: "Strategy" },
  risk: { title: "Risk" },
  orders: { title: "Orders & positions" },
  live: { title: "Live controls" },
  activity: { title: "Activity & recovery" },
  settings: { title: "Settings" },
};

function renderPage() {
  const view = document.getElementById("view");
  if (!view) return;
  view.setAttribute("aria-busy", state.loading ? "true" : "false");
  if (state.loading) {
    view.innerHTML = loadingPage();
    return;
  }
  const renderers = {
    overview: overviewPage,
    account: accountPage,
    market: marketPage,
    strategy: strategyPage,
    risk: riskPage,
    orders: ordersPage,
    live: livePage,
    activity: activityPage,
    settings: settingsPage,
  };
  const render = renderers[state.route] || overviewPage;
  view.innerHTML = render();
}

function pageNotice() {
  if (!state.notice) return "";
  return '<div style="margin-bottom:16px">' + notice(Object.assign({ dismiss: true }, state.notice)) + "</div>";
}

function loadingPage() {
  const title = (ROUTE_META[state.route] || ROUTE_META.overview).title;
  return (
    '<div class="page">' +
    pageHead({ title: title, lede: "Reading the MT5 terminal. This is a read only; no account is being changed." }) +
    '<div class="card"><div class="loading-state">' +
    '<span class="spinner" aria-hidden="true"></span>' +
    "<h2>" + esc(state.loading.message) + "</h2>" +
    "<p>" + esc(state.loading.detail || "") + "</p>" +
    "</div></div>" +
    '<div class="stat-grid" style="margin-top:16px" aria-hidden="true">' +
    '<div class="skeleton skeleton--card"></div><div class="skeleton skeleton--card"></div><div class="skeleton skeleton--card"></div>' +
    "</div>" +
    "</div>"
  );
}

/* --------------------------------------------------------------------------
   Overview
   -------------------------------------------------------------------------- */
function statCard(o) {
  return (
    '<article class="stat-card tone--' + o.tone + '">' +
    '<div class="stat-card__head">' +
    '<h2 class="stat-card__title">' + icon(o.icon, "stat-card__icon", 16) + esc(o.title) + "</h2>" +
    (o.badge || "") +
    "</div>" +
    '<p class="stat-card__text">' + o.text + "</p>" +
    '<div class="stat-card__foot"><span class="stat-card__meta">' + (o.meta || "") + "</span>" + (o.action || "") + "</div>" +
    "</article>"
  );
}

function overviewCondition() {
  const st = accountStatus();
  const info = accountStatusInfo();
  const live = liveStateInfo();
  const failing = failingChecks();
  const blockerLabels = failing.map(function (f) { return (f.blocked || f.label).toLowerCase(); });
  const blockerText = blockerLabels.length
    ? blockerLabels.slice(0, 4).join(", ") +
      (blockerLabels.length > 4 ? ", and " + (blockerLabels.length - 4) + " more" : "")
    : "none";
  const checkCount = failing.length + (failing.length === 1 ? " check" : " checks");

  if (state.livePreset === "ready") {
    return {
      tone: "danger",
      icon: "alertOctagon",
      title: "LIVE controls are armed (illustrative)",
      text: "This preview shows the armed state. It is illustrative only: no live authorization exists and this prototype cannot send an order.",
      badge: badge("Preview", "warn", { icon: "flask" }) + badge("Armed", "live", { plain: true }),
      facts: [
        { label: "Account", value: "Accounts match", meta: "MT5 readback" },
        { label: "MT5 terminal", value: "Connected", meta: state.lastReadAt },
        { label: "Trading mode", value: state.tradingMode, meta: "Confirmed " + state.modeConfirmedAt },
        { label: "LIVE", value: "Armed and ready", meta: "Illustrative" },
      ],
      primary: { label: "Open LIVE controls", href: "#/live" },
      secondary: { label: "Reset preview state", action: "set-live-auto" },
    };
  }
  if (state.livePreset === "disarmed") {
    return {
      tone: "neutral",
      icon: "checkCircle",
      title: "LIVE is ready to arm",
      text: "Every required check passes in this illustrative state. LIVE stays disarmed until the plan is reviewed and explicitly armed.",
      badge: badge("Preview", "warn", { icon: "flask" }) + badge("Not armed", "neutral", { plain: true }),
      facts: [
        { label: "Account", value: "Accounts match", meta: "MT5 readback" },
        { label: "MT5 terminal", value: "Connected", meta: state.lastReadAt },
        { label: "Trading mode", value: state.tradingMode, meta: "Confirmed" },
        { label: "LIVE", value: "Not armed", meta: "Illustrative" },
      ],
      primary: { label: "Review LIVE controls", href: "#/live" },
      secondary: { label: "Reset preview state", action: "set-live-auto" },
    };
  }
  if (!state.modeConfirmed && st === "match") {
    return {
      tone: "warn",
      icon: "helpCircle",
      title: "Accounts match — confirm trading mode",
      text: "The account identity is verified. A fresh PAPER or LIVE confirmation is required before LIVE controls can be armed.",
      badge: badge("Action required", "warn", { icon: "alertTriangle" }),
      facts: [
        { label: "Account", value: "Accounts match", meta: "Verified" },
        { label: "MT5 terminal", value: "Connected", meta: state.lastReadAt },
        { label: "Trading mode", value: "Unconfirmed", meta: "Account changed" },
        { label: "LIVE", value: "Blocked", meta: "Mode confirmation" },
      ],
      primary: { label: "Confirm trading mode", action: "open-mode-prompt" },
      secondary: { label: "Open LIVE controls", href: "#/live" },
    };
  }
  if (st === "disconnected") {
    return {
      tone: "neutral",
      icon: "plug",
      title: "MT5 is disconnected",
      text: "AXIOM has no terminal session, so it cannot read the active account. LIVE controls and account-bound checks stay blocked.",
      badge: badge("Offline", "neutral", { icon: "plug" }),
      facts: [
        { label: "Account", value: "Not read", meta: "No terminal session" },
        { label: "MT5 terminal", value: "Disconnected", meta: "—" },
        { label: "Trading mode", value: state.tradingMode, meta: "No live authorization" },
        { label: "LIVE", value: "Blocked", meta: "Terminal disconnected" },
      ],
      primary: { label: "Connect & verify", action: "open-connect" },
      secondary: { label: "Open Account & terminal", href: "#/account" },
    };
  }
  if (st === "unverified") {
    return {
      tone: "warn",
      icon: "helpCircle",
      title: "Account could not be verified",
      text: info.sentence + " Until a verified readback exists, LIVE controls stay blocked.",
      badge: badge("Unverified", "warn", { icon: "helpCircle" }),
      facts: [
        { label: "Account", value: "Unverified", meta: "No usable readback" },
        { label: "MT5 terminal", value: "Connected", meta: "Read failed " + state.readFailedAt },
        { label: "Trading mode", value: state.tradingMode, meta: "No live authorization" },
        { label: "LIVE", value: "Blocked", meta: "Account unverified" },
      ],
      primary: { label: "Read MT5 again", action: "read-mt5" },
      secondary: { label: "Open Account & terminal", href: "#/account" },
    };
  }
  if (st === "mismatch") {
    return {
      tone: "warn",
      icon: "alertTriangle",
      title: "LIVE trading is blocked",
      text:
        "The MT5 account does not match AXIOM's selection. LIVE is blocked by " +
        checkCount + ": " + blockerText + ".",
      badge: badge("Action required", "warn", { icon: "alertTriangle" }),
      facts: [
        { label: "Account", value: "Mismatch", meta: info.differing },
        { label: "MT5 terminal", value: "Connected", meta: "Verified " + state.lastReadAt },
        { label: "Trading mode", value: state.tradingMode, meta: "Simulated fills" },
        { label: "LIVE", value: "Blocked", meta: info.title },
      ],
      primary: { label: "Review account mismatch", href: "#/account" },
      secondary: { label: "Open LIVE controls", href: "#/live" },
    };
  }
  if (!failing.length) {
    return {
      tone: "neutral",
      icon: "checkCircle",
      title: "Accounts match; LIVE is not armed",
      text: "Every readiness check passes. LIVE stays disarmed until the reviewed plan is explicitly armed.",
      badge: badge("Not armed", "neutral", { plain: true, icon: "lock" }),
      facts: [
        { label: "Account", value: "Accounts match", meta: "Verified" },
        { label: "MT5 terminal", value: "Connected", meta: "Verified " + state.lastReadAt },
        { label: "Trading mode", value: state.tradingMode, meta: "Confirmed" },
        { label: "LIVE", value: "Not armed", meta: "Review required" },
      ],
      primary: { label: "Open LIVE controls", href: "#/live" },
      secondary: { label: "Open Account & terminal", href: "#/account" },
    };
  }
  return {
    tone: "warn",
    icon: "alertTriangle",
    title: "LIVE trading is blocked",
    text:
      "The account is verified, but LIVE is blocked by " + checkCount + ": " + blockerText + ".",
    badge: badge("Action required", "warn", { icon: "alertTriangle" }),
    facts: [
      { label: "Account", value: "Accounts match", meta: "Verified" },
      { label: "MT5 terminal", value: "Connected", meta: "Verified " + state.lastReadAt },
      { label: "Trading mode", value: state.tradingMode, meta: "Confirmed" },
      { label: "LIVE", value: live.label, meta: live.reason },
    ],
    primary: { label: "Open LIVE controls", href: "#/live" },
    secondary: { label: "Open Account & terminal", href: "#/account" },
  };
}

function overviewPage() {
  const cond = overviewCondition();
  const info = accountStatusInfo();
  const live = liveStateInfo();
  const counts = marketCounts();
  const failing = failingChecks();
  const sideActions =
    (cond.primary.href
      ? '<a class="btn btn--primary" href="' + cond.primary.href + '">' + esc(cond.primary.label) + "</a>"
      : btn(cond.primary.label, { variant: "primary", action: cond.primary.action })) +
    (cond.secondary.href
      ? '<a class="btn btn--secondary" href="' + cond.secondary.href + '">' + esc(cond.secondary.label) + "</a>"
      : btn(cond.secondary.label, { variant: "secondary", action: cond.secondary.action }));

  const heroHTML = hero({
    tone: cond.tone,
    icon: cond.icon,
    title: cond.title,
    text: cond.text,
    badge: cond.badge,
    facts: cond.facts,
    actions: sideActions,
    sideNote: "The status bar carries these five facts on every page.",
    compact: true,
  });

  const accountCard = statCard({
    title: "Account identity",
    icon: "terminal",
    tone: info.status === "match" ? "ok" : info.status === "disconnected" ? "neutral" : "warn",
    badge: statusBadgeFor(info.status),
    text: info.sentence,
    meta: info.status === "disconnected" ? "No readback" : (state.mt5 && state.mt5.available ? "Checked " : "Attempted ") + (state.mt5 && state.mt5.available ? state.mt5.readAt : state.readFailedAt),
    action: hrefLink("Review account", "#/account"),
  });
  const connectionCard = statCard({
    title: "MT5 connection",
    icon: "plug",
    tone: state.connection === "disconnected" ? "neutral" : !state.mt5 || !state.mt5.available ? "warn" : "ok",
    badge:
      state.connection === "disconnected"
        ? badge("Disconnected", "neutral", { icon: "plug" })
        : !state.mt5 || !state.mt5.available
        ? badge("Read failed", "warn", { icon: "alertTriangle" })
        : badge("Connected", "ok", { icon: "check" }),
    text:
      state.connection === "disconnected"
        ? "No terminal session. AXIOM cannot read the active account or verify a switch."
        : !state.mt5 || !state.mt5.available
        ? "The terminal answered, but the account read did not return a usable identity."
        : "Terminal answered and the account was read at " + state.lastReadAt + ". This does not imply the identities match.",
    meta: "Source: MT5 terminal",
    action: hrefLink("Connection details", "#/account"),
  });
  const modeCard = statCard({
    title: "Mode & LIVE",
    icon: "sliders",
    tone: state.tradingMode === "LIVE" ? "danger" : "neutral",
    badge: modeBadge(state.tradingMode) + " " + badge("LIVE " + live.label, live.tone, { plain: true }),
    text:
      state.tradingMode === "PAPER"
        ? "PAPER is active and uses simulated fills. LIVE is " + live.label.toLowerCase() + " — " + live.reason.toLowerCase() + "."
        : "LIVE mode is selected, but it is " + live.label.toLowerCase() + ": " + live.reason.toLowerCase() + ".",
    meta: state.modeConfirmed ? "Mode confirmed " + state.modeConfirmedAt : "Mode unconfirmed",
    action: hrefLink("Open live controls", "#/live"),
  });
  const marketCard = statCard({
    title: "Market data",
    icon: "chart",
    tone: counts.stale || counts.missing || counts.unmapped ? "warn" : "ok",
    badge: counts.stale || counts.missing || counts.unmapped ? badge((counts.stale + counts.missing + counts.unmapped) + " need attention", "warn", { icon: "alertTriangle" }) : badge("Fresh", "ok"),
    text:
      counts.mapped + " of " + counts.total + " symbols are mapped · " + counts.stale + "&nbsp;stale · " +
      counts.missing + "&nbsp;missing · " + counts.unmapped + "&nbsp;unmapped.",
    meta: "Last read " + state.symbolLastRefresh,
    action: hrefLink("Review market data", "#/market"),
  });
  const strategyCard = statCard({
    title: "Strategy",
    icon: "layers",
    tone: "warn",
    badge: badge("Not admitted", "warn", { icon: "ban" }),
    text: "Evidence for " + STRATEGY.name + ": " + STRATEGY.evidence + ". Strategy status is separate from the account.",
    meta: "Reviewed 18 Nov",
    action: hrefLink("Review strategy", "#/strategy"),
  });
  const riskCard = statCard({
    title: "Risk",
    icon: "shield",
    tone: "warn",
    badge: badge("Needs verification", "warn", { icon: "alertTriangle" }),
    text: "Account currency is read from the active MT5 account. Leverage and minimum stop distance are not verified, so sizing stays blocked.",
    meta: "2 checks need attention",
    action: hrefLink("Review risk", "#/risk"),
  });
  const ordersRead = state.mt5 && state.mt5.available;
  const ordersCard = statCard({
    title: "Orders & positions",
    icon: "list",
    tone: "warn",
    badge: badge("1 unresolved", "warn", { icon: "helpCircle" }),
    text:
      (ordersRead ? "" : "Last saved view, not a live read. ") +
      "0 open positions, 2 pending orders, and 1 PAPER close with an unknown outcome. No unresolved order is treated as settled.",
    meta: ordersRead ? "Account " + state.mt5.mask + " · read " + state.lastReadAt : "No current broker read",
    action: hrefLink("Open orders", "#/orders"),
  });
  const recoveryCard = statCard({
    title: "Recovery",
    icon: "clock",
    tone: "warn",
    badge: badge("1 unresolved", "warn", { icon: "helpCircle" }),
    text: "A PAPER close for EURUSD.a has no settled fill. The saved PAPER run state is readable and unchanged.",
    meta: "Scope: PAPER",
    action: hrefLink("Open recovery", "#/activity"),
  });

  const recent = state.events.slice(0, 4);
  const activityCard =
    '<article class="stat-card stat-card--full tone--neutral">' +
    '<div class="stat-card__head"><h2 class="stat-card__title">' + icon("clock", "stat-card__icon", 16) + "Recent activity</h2>" +
    hrefLink("View all activity", "#/activity") + "</div>" +
    '<ul class="mini-timeline">' +
    recent
      .map(function (e) {
        return (
          "<li><time>" + esc(e.time) + "</time>" +
          icon(
            e.section === "Account" ? "terminal" : e.section === "Orders" ? "list" : e.section === "Market data" ? "chart" : "clock",
            "",
            13
          ) +
          "<span>" + esc(e.title) + " — " + esc(e.detail) + "</span>" +
          '<span class="mini-tag">' + esc(e.section) + "</span></li>"
        );
      })
      .join("") +
    "</ul>" +
    '<div class="overview-facts">' +
    '<span class="source-chip">' + icon("database", "", 12) + "Audit entries are append-only</span>" +
    '<span class="source-chip">' + icon("lock", "", 12) + "Full account identifiers are never shown</span>" +
    '<span class="source-chip">' + icon("clock", "", 12) + "1 unresolved recovery item</span>" +
    "</div>" +
    "</article>";

  return (
    '<div class="page">' +
    pageHead({
      title: "Overview",
      lede: "What AXIOM knows about the terminal account, the workspace, and what is safe to do next.",
      meta:
        '<span class="source-chip">' + icon("terminal", "", 13) + "MT5 read " + esc(state.lastReadAt) + "</span>" +
        '<span class="source-chip">' + icon("grid", "", 13) + "AXIOM selection " + maskHTML((selectedAccount() || {}).mask || "none") + "</span>" +
        '<span class="source-chip">' + icon("calendar", "", 13) + TODAY_LABEL + "</span>",
      actions:
        '<a class="btn btn--secondary" href="#/account">Account & terminal</a>' +
        btn("Read MT5 again", { variant: "primary", action: "read-mt5", icon: "refresh" }),
    }) +
    pageNotice() +
    '<div class="overview-intro">' + heroHTML + "</div>" +
    '<section class="stat-grid overview-grid" aria-label="Workstation readiness">' +
    accountCard + connectionCard + modeCard + marketCard + strategyCard + riskCard + ordersCard + recoveryCard +
    activityCard +
    "</section>" +
    '<div class="footer-note">' + icon("info", "", 14) +
    "<span>" + failing.length + " readiness checks are unresolved. The dashboard does not show a ready state while any required check is open.</span>" +
    "</div>" +
    footerNote() +
    "</div>"
  );
}

/* --------------------------------------------------------------------------
   Account & terminal
   -------------------------------------------------------------------------- */
function structuredErrorPanel() {
  const info = accountStatusInfo();
  if (info.status === "match" || info.status === "checking") return "";
  const sel = selectedAccount();
  const mt5 = state.mt5 && state.mt5.available ? state.mt5 : null;
  const expected = sel ? maskHTML(sel.mask) + " · " + esc(sel.server) : "No account selected";
  const active = mt5
    ? maskHTML(mt5.mask) + " · " + esc(mt5.server)
    : info.status === "disconnected"
    ? "Not available — no session"
    : "Not read — read failed";
  const last = mt5
    ? TODAY_LABEL + " · " + esc(mt5.readAt)
    : info.status === "disconnected"
    ? "No terminal session"
    : TODAY_LABEL + " · " + esc(state.readFailedAt) + " (failed)";
  let action = "";
  if (info.status === "mismatch") {
    action = linkBtn("Review identity details", "scroll-to", { value: "identity-section" });
  } else if (info.status === "disconnected") {
    action = linkBtn("Review terminal details", "scroll-to", { value: "terminal-facts" });
  } else if (!state.accounts.length) {
    action = '<a class="btn btn--primary btn--sm" href="#/settings">Review settings</a>';
  } else {
    action = linkBtn("View readback record", "open-readback");
  }

  return (
    '<section class="error-panel tone--' + (info.status === "disconnected" ? "neutral" : "warn") + '" aria-labelledby="error-panel-title">' +
    '<div class="error-panel__head">' +
    '<span class="error-panel__icon">' + icon(info.icon, "", 18) + "</span>" +
    "<div>" +
    '<h2 class="error-panel__title" id="error-panel-title">' + esc(info.title) +
    (info.code ? ' <span class="code">' + esc(info.code) + "</span>" : "") + "</h2>" +
    '<p class="error-panel__cause">' + esc(info.sentence) + "</p>" +
    "</div></div>" +
    '<div class="error-panel__grid">' +
    '<div class="kv"><dt class="kv__k">Expected in AXIOM</dt><dd class="kv__v mono">' + expected + "</dd></div>" +
    '<div class="kv"><dt class="kv__k">Active in MT5</dt><dd class="kv__v mono">' + active + "</dd></div>" +
    '<div class="kv"><dt class="kv__k">Differing field</dt><dd class="kv__v">' + esc(info.differing) + "</dd></div>" +
    '<div class="kv"><dt class="kv__k">Last verification</dt><dd class="kv__v mono">' + last + "</dd></div>" +
    "</div>" +
    '<div class="error-panel__foot"><p>Blocks LIVE orders, arming, and account-bound risk checks.</p>' + action + "</div>" +
    "</section>"
  );
}

function lastSwitchPanel() {
  const last = state.lastSwitch;
  if (!last) return "";
  if ((last.outcome === "failed" || last.outcome === "ambiguous") && last.resolvedByReadAt) {
    const known = state.mt5 && state.mt5.available;
    return (
      '<div class="account-success">' +
      notice({
        tone: "warn",
        icon: "helpCircle",
        title: "Earlier switch not verified — account read at " + esc(last.resolvedByReadAt),
        text:
          (last.outcome === "failed"
            ? "The switch attempt at " + esc(last.at) + " failed. "
            : "The switch result at " + esc(last.at) + " was unknown. ") +
          (known
            ? "A later read reported " + maskHTML(state.mt5.mask) + " on " + esc(state.mt5.server) + ". This read verified the active account; it does not change the earlier switch result stored in the audit record."
            : "A later read still did not return a usable identity.") +
          (state.modeConfirmed ? "" : " Confirm the trading mode again."),
        actions:
          btn("View readback", { action: "open-readback", sm: true, icon: "fileText" }) +
          (state.modeConfirmed ? "" : btn("Confirm trading mode", { action: "open-mode-prompt", variant: "primary", sm: true, icon: "check" })),
      }) +
      "</div>"
    );
  }
  if (last.outcome === "success") {
    const mt5 = state.mt5;
    return (
      '<div class="account-success">' +
      notice({
        tone: "ok",
        icon: "checkCircle",
        title: "Switch verified at " + esc(last.at),
        text:
          "MT5 readback confirms " + (mt5 ? maskHTML(mt5.mask) + " on " + esc(mt5.server) : "the requested account") +
          ". AXIOM updated <strong>Active in MT5</strong> from the readback. " +
          (state.modeConfirmed ? "Trading mode is confirmed." : "A fresh PAPER or LIVE confirmation is required because the account changed."),
        actions:
          (state.modeConfirmed ? "" : btn("Confirm trading mode", { action: "open-mode-prompt", variant: "primary", sm: true, icon: "check" })) +
          btn("View readback", { action: "open-readback", sm: true, icon: "fileText" }),
      }) +
      "</div>"
    );
  }
  if (last.outcome === "failed") {
    return (
      '<div class="account-success">' +
      notice({
        tone: "danger",
        icon: "alertOctagon",
        title: "Switch attempt not verified",
        text:
          "AXIOM asked MT5 to log in at " + esc(last.at) + " and the request failed. AXIOM cannot confirm which account MT5 is on now, and it does not assume the terminal stayed on the previous account. LIVE controls stay blocked.",
        actions:
          btn("Read MT5 again", { action: "read-mt5", variant: "primary", sm: true, icon: "refresh" }) +
          btn("Review readback record", { action: "open-readback", sm: true, icon: "fileText" }),
      }) +
      "</div>"
    );
  }
  return (
    '<div class="account-success">' +
    notice({
      tone: "warn",
      icon: "helpCircle",
      title: "Switch result unknown",
      text:
        "MT5 accepted the request at " + esc(last.at) + ", but two readbacks disagreed. AXIOM will not choose one, and LIVE controls stay blocked until a consistent read succeeds.",
      actions: btn("Read MT5 again", { action: "read-mt5", variant: "primary", sm: true, icon: "refresh" }),
    }) +
    "</div>"
  );
}

function comparisonCard() {
  const rows = compareRows(effectiveSelection());
  const diff = rows.filter(function (r) { return r.result === "differs"; });
  const unknown = rows.filter(function (r) { return r.result === "unknown"; });
  const preview = !!previewAccount();
  const selLabel = preview ? "Selected in AXIOM (preview)" : "Selected in AXIOM";
  const info = accountStatusInfo();
  const diffLabel = diff.length === 1 ? "1 field differs" : diff.length + " fields differ";
  const summarySuffix =
    info.status === "mismatch"
      ? " AXIOM will not treat the accounts as matched until a switch is read back and verified."
      : info.status === "unverified"
      ? selectedAccount()
        ? " No usable readback means no field can be confirmed."
        : " No account is selected, so there is nothing to compare."
      : info.status === "disconnected"
      ? " No terminal session is open, so no field can be compared."
      : "";
  return (
    '<article class="card" aria-labelledby="cmp-title">' +
    '<div class="cmp-card__intro">' +
    "<div>" +
    '<h2 class="card__title" id="cmp-title">Field comparison</h2>' +
    '<p class="card__sub">' +
      (unknown.length
        ? state.connection !== "connected" || !state.mt5 || !state.mt5.available
          ? "No usable MT5 identity was read. Unread fields stay unknown; AXIOM does not fill them in."
          : "No AXIOM account is selected, so there is nothing to compare. MT5 is not changed."
        : "Only fields that differ are highlighted. A match here is a comparison, not a verified readback.") +
      "</p>" +
    "</div>" +
    (unknown.length
      ? badge("Comparison unavailable", "warn", { icon: "helpCircle" })
      : diff.length
      ? badge(diffLabel, "warn", { icon: "alertTriangle" })
      : badge("All fields match", "ok", { icon: "check" })) +
    "</div>" +
    (preview
      ? '<div style="padding:0 20px 12px">' + notice({ tone: "warn", title: "Preview selection", text: "This table compares MT5 with the preview. AXIOM's saved selection is unchanged and MT5 has not been asked to switch." }) + "</div>"
      : "") +
    '<div class="table-wrap table-wrap--flush">' +
    '<table class="table cmp-table"><caption class="sr-only">Comparison of the MT5 account and the AXIOM selection</caption>' +
    "<thead><tr><th scope=\"col\">Field</th><th scope=\"col\">Active in MT5</th><th scope=\"col\">" + selLabel + "</th><th scope=\"col\" class=\"cmp-result\">Result</th></tr></thead><tbody>" +
    rows
      .map(function (r) {
        const result =
          r.result === "match"
            ? badge("Match", "ok", { icon: "check" })
            : r.result === "differs"
            ? badge("Differs", "warn", { icon: "alertTriangle" })
            : badge("Unknown", "neutral", { icon: "helpCircle" });
        return (
          '<tr class="' + (r.result === "differs" ? "differs" : "") + '">' +
          '<th scope="row" class="cmp-field">' + esc(r.label) + "</th>" +
          "<td>" + (r.mt5 ? (r.key === "login" ? '<span class="mono">' + maskHTML(r.mt5) + "</span>" : '<span class="mono">' + esc(r.mt5) + "</span>") : '<span class="muted">Not read</span>') + "</td>" +
          "<td>" + (r.sel ? (r.key === "login" ? '<span class="mono">' + maskHTML(r.sel) + "</span>" : '<span class="mono">' + esc(r.sel) + "</span>") : '<span class="muted">None selected</span>') + "</td>" +
          '<td class="cmp-result">' + result + "</td></tr>"
        );
      })
      .join("") +
    "</tbody></table></div>" +
    '<div class="cmp-explain">' + icon("info", "", 15) +
    "<span><strong>" + esc(info.title) + ".</strong> " + esc(info.sentence) +
    summarySuffix +
    "</span></div>" +
    "</article>"
  );
}

function accountOptions() {
  const q = state.selectorQuery.trim().toLowerCase();
  if (!state.accounts.length) {
    return emptyState({
      icon: "terminal",
      title: "No accounts are configured",
      text: "AXIOM does not discover accounts from MT5. Add an account in AXIOM settings, then return here to compare identities.",
      actions: '<a class="btn btn--secondary btn--sm" href="#/settings">Open settings</a>',
    });
  }
  const list = state.accounts.filter(function (a) {
    if (!q) return true;
    return (a.mask + " " + a.server + " " + a.label + " " + a.mode).toLowerCase().indexOf(q) >= 0;
  });
  if (!list.length) {
    return emptyState({
      icon: "search",
      title: "No configured account matches",
      text: "Clear the search to see all " + state.accounts.length + " configured accounts.",
      actions: btn("Clear search", { action: "clear-selector", sm: true }),
    });
  }
  const checkedId = state.previewId || state.selectedId;
  return (
    '<div class="account-list" role="radiogroup" aria-label="Configured AXIOM accounts">' +
    list
      .map(function (a) {
        const isSaved = a.id === state.selectedId;
        const isActive = state.mt5 && state.mt5.available && a.mask === state.mt5.mask && a.server === state.mt5.server;
        return (
          '<label class="account-option">' +
          '<input type="radio" name="account-choice" value="' + a.id + '" data-radio="account" data-focus-key="account-radio-' + a.id + '"' +
          (a.id === checkedId ? " checked" : "") + ">" +
          "<span>" +
          '<span class="account-option__title"><span class="account-option__login">' + maskHTML(a.mask) + "</span>" +
          '<span class="account-option__label">' + esc(a.label) + "</span></span>" +
          '<span class="account-option__meta">' + esc(a.server) + " · Last used " + esc(a.lastUsed) + "</span>" +
          "</span>" +
          '<span class="account-option__side">' +
          (isSaved ? badge("AXIOM", "paper", { plain: true }) : "") +
          (isActive ? badge("Active in MT5", "ok", { plain: true }) : "") +
          modeBadge(a.mode) +
          "</span></label>"
        );
      })
      .join("") +
    "</div>"
  );
}

function selectorSummary() {
  const preview = previewAccount();
  const account = preview || selectedAccount();
  if (!account) {
    return (
      '<div class="summary-panel">' +
      '<div class="summary-panel__head"><span class="summary-panel__title">AXIOM selection</span>' +
      badge("Empty", "neutral", { plain: true }) + "</div>" +
      '<p class="muted" style="font-size:12px">No account is selected. Choose a configured account to preview an identity, or add one in Settings.</p>' +
      '<a class="btn btn--secondary btn--sm" href="#/settings">Open settings</a>' +
      "</div>"
    );
  }
  return (
    '<div class="summary-panel' + (preview ? " summary-panel--preview" : "") + '">' +
    '<div class="summary-panel__head"><span class="summary-panel__title">' + (preview ? "AXIOM selection preview" : "Saved AXIOM selection") + "</span>" +
    (preview ? badge("Not saved", "warn", { plain: true }) : badge("Saved", "ok", { plain: true, icon: "check" })) + "</div>" +
    '<div><span class="identity__login" style="font-size:22px">' + maskHTML(account.mask) + "</span></div>" +
    '<div class="kv" style="grid-template-columns:80px 1fr"><dt class="kv__k">Server</dt><dd class="kv__v mono">' + esc(account.server) + "</dd>" +
    '<dt class="kv__k">Mode</dt><dd class="kv__v">' + modeBadge(account.mode) + "</dd></div>" +
    '<p class="muted" style="font-size:11px;line-height:1.5">' +
    (preview
      ? "Preview only. The saved selection is unchanged and MT5 has not been asked to switch."
      : "This is AXIOM's selection. It is not proof of what MT5 has active.") +
    "</p>" +
    (preview
      ? '<div class="selector-actions">' +
        btn("Keep as AXIOM selection only", { action: "save-selection", sm: true, blockedReason: canSaveSelectionPreview() ? "" : "This preview already matches the saved selection." }) +
        btn("Revert preview", { variant: "quiet", action: "revert-preview", sm: true }) +
        "</div>"
      : "") +
    '<p class="muted" style="font-size:11px;line-height:1.5;margin-top:12px">To change MT5, use <strong>Switch MT5 to this account</strong> in the account summary above. It always opens a confirmation.</p>' +
    "</div>"
  );
}

function terminalFactsCard() {
  return (
    '<article class="card" id="terminal-facts" aria-labelledby="terminal-facts-title">' +
    '<div class="card__head"><div><h2 class="card__title" id="terminal-facts-title">Terminal</h2>' +
    '<p class="card__sub">Read-only facts about the local MT5 session.</p></div>' +
    sourceChip("MT5 terminal", "terminal") + "</div>" +
    '<div class="card__body"><div class="terminal-facts">' +
    kv("Path", '<span class="mono path-text" title="C:\\Program Files\\MetaTrader 5\\terminal64.exe">' + pathHTML("C:\\Program Files\\MetaTrader 5\\terminal64.exe") + "</span>") +
    kv("Status", state.connection === "disconnected" ? badge("Disconnected", "neutral") : badge("Running · connected", "ok", { icon: "check" })) +
    kv("Build", '<span class="mono">4755</span>') +
    kv("Trade permission", state.connection === "connected" && state.mt5 && state.mt5.available ? badge("Allowed in terminal", "ok", { plain: true }) : badge("Not read", "neutral", { plain: true })) +
    kv("Python package", '<span class="mono">MetaTrader5 5.0.5120</span>') +
    kv("Last account read", state.mt5 && state.mt5.available ? '<span class="mono">' + esc(state.lastReadAt) + "</span>" : '<span class="muted">Not read</span>') +
    "</div>" +
    '<p class="muted" style="margin-top:12px;font-size:11px;line-height:1.5">AXIOM does not change terminal settings from this page. The terminal password is never handled here.</p>' +
    "</div></article>"
  );
}

function accountPage() {
  const info = accountStatusInfo();
  const canSwitch = canRequestSwitch();
  const preview = previewAccount();
  const selected = preview || selectedAccount();
  const active = state.mt5 && state.mt5.available ? state.mt5 : null;
  const live = liveStateInfo();

  const heroActions =
    btn("Switch MT5 to this account", {
      variant: "primary",
      action: "open-switch",
      icon: "refresh",
      blockedReason: canSwitch.ok ? "" : canSwitch.reason,
    }) +
    btn("Connect & verify", { action: "open-connect", icon: "plug" }) +
    (canSwitch.ok
      ? '<p class="hero__side-note">Switching asks MT5 to log in. AXIOM reports success only after reading the account back.</p>'
      : blockedReason(canSwitch.reason));

  const heroHTML = hero({
    tone: info.tone,
    icon: info.icon,
    title: info.title,
    text:
      info.sentence +
      (info.status === "match"
        ? " LIVE controls are still governed by strategy, risk, market-data, and mode checks."
        : " AXIOM will not allow LIVE orders, arming, or account-bound risk checks until this is resolved."),
    badge: statusBadgeFor(info.status) + (live.state === "blocked" ? badge("LIVE blocked", "live", { plain: true }) : ""),
    facts: [
      {
        label: "Active in MT5",
        value: active ? maskHTML(active.mask) : '<span class="muted">Not read</span>',
        meta: active ? esc(active.server) + " · " + esc(active.mode) : "No usable readback",
      },
      {
        label: "Selected in AXIOM",
        value: selected ? maskHTML(selected.mask) : '<span class="muted">None selected</span>',
        meta: selected ? esc(selected.server) + " · " + esc(selected.mode) : "No expected identity",
      },
      {
        label: "Last verified",
        value: active ? esc(active.readAt) : "Not verified",
        meta: active
          ? "Read from MT5 terminal"
          : info.status === "disconnected"
          ? "No terminal session"
          : "Last attempt " + esc(state.readFailedAt) + " · failed",
      },
    ],
    actions: heroActions,
  });

  const activeCard = identityCard({
    kind: "active",
    account: active,
    tone: active && info.status === "mismatch" ? "warn" : active && info.status === "match" ? "ok" : "",
    unknown: "Identity not read",
    footAction: linkBtn("View readback record", "open-readback"),
  });
  const selectedCard = identityCard({
    kind: "selected",
    account: selected,
    preview: !!preview,
    tone: preview ? "warn" : "",
    unknown: "None selected",
    footAction: preview
      ? linkBtn("Revert preview", "revert-preview")
      : linkBtn("Change selection", "scroll-to", { value: "account-selector" }),
  });

  return (
    '<div class="page">' +
    pageHead({
      title: "Account & terminal",
      lede: "Which account MT5 has active, which account AXIOM has selected, whether they agree, and how to reconcile them safely.",
      meta:
        '<span class="source-chip">' + icon("terminal", "", 13) + "MT5 read " + esc(state.lastReadAt) + "</span>" +
        '<span class="source-chip">' + icon("grid", "", 13) + "AXIOM account selection</span>" +
        '<span class="source-chip">' + icon("clock", "", 13) + "Times shown in local time</span>",
      actions:
        btn("Read MT5 again", { action: "read-mt5", icon: "refresh" }) +
        btn("Account settings", { action: "open-route", value: "settings", icon: "settings" }),
    }) +
    pageNotice() +
    '<div class="account-stack">' +
    heroHTML +
    lastSwitchPanel() +
    structuredErrorPanel() +
    '<section class="section" id="identity-section" aria-labelledby="identity-title">' +
    '<div class="section-head"><div><h2 class="section-title" id="identity-title">Identity comparison</h2>' +
    '<p class="section-sub">Both sides of the account check, with their own source and read time. Selecting an account does not change MT5.</p></div>' +
    '<span class="source-chip">' + icon("lock", "", 13) + "Full account identifiers are masked</span></div>" +
    '<div class="identity-grid">' + activeCard + selectedCard + "</div>" +
    '<div style="margin-top:16px">' + comparisonCard() + "</div>" +
    "</section>" +
    '<section class="section" id="account-selector" aria-labelledby="selector-title">' +
    '<div class="section-head"><div><h2 class="section-title" id="selector-title">Choose the AXIOM account</h2>' +
    '<p class="section-sub">Selecting a row updates the AXIOM preview only. It does not claim that MT5 has changed.</p></div>' +
    badge(state.accounts.length + " configured", "neutral", { plain: true }) + "</div>" +
    '<div class="selector-layout">' +
    '<article class="card selector-card" aria-labelledby="account-list-title">' +
    '<div class="card__head"><div><h2 class="card__title" id="account-list-title">Configured accounts</h2>' +
    '<p class="card__sub">Search by masked login, server, or label.</p></div>' +
    sourceChip("AXIOM account selection", "grid") + "</div>" +
    '<div class="selector-card__body">' +
    (state.accounts.length
      ? '<div class="selector-search"><div class="search">' + icon("search", "", 16) +
        '<input class="input" type="search" placeholder="Search accounts" aria-label="Search configured accounts" value="' + esc(state.selectorQuery) + '" data-filter="selector" data-focus-key="selector-search">' +
        "</div></div>"
      : "") +
    accountOptions() +
    '<div class="selector-foot"><span>' + state.accounts.length + " configured accounts</span>" +
    '<span>Selection preview is session-only</span></div>' +
    "</div></article>" +
    '<div class="stack">' + selectorSummary() + terminalFactsCard() + "</div>" +
    "</div></section>" +
    '<section class="section account-activity" aria-labelledby="account-activity-title">' +
    '<div class="section-head"><div><h2 class="section-title" id="account-activity-title">Recent account activity</h2>' +
    '<p class="section-sub">The last account, connection, and LIVE-control events. The full record is in Activity & recovery.</p></div>' +
    hrefLink("Open Activity & recovery", "#/activity") + "</div>" +
    '<article class="card"><div class="card__body">' +
    timelineHTML(
      state.events
        .filter(function (e) { return ["Account", "Live controls", "Settings"].indexOf(e.section) >= 0; })
        .slice(0, 5)
    ) +
    "</div></article></section>" +
    "</div>" +
    footerNote() +
    "</div>"
  );
}

/* --------------------------------------------------------------------------
   Market data
   -------------------------------------------------------------------------- */
function symbolStatusBadge(status) {
  if (status === "Live") return badge("Live", "ok", { plain: true, icon: "check" });
  if (status === "Stale") return badge("Stale", "warn", { plain: true, icon: "clockOff" });
  if (status === "Missing") return badge("Missing", "warn", { plain: true, icon: "alertTriangle" });
  return badge("Unmapped", "warn", { plain: true, icon: "map" });
}

function symbolAction(s) {
  if (s.status === "Unmapped") {
    return btn("Map symbol", { action: "open-map", value: s.broker, sm: true, icon: "map" });
  }
  if (s.status === "Missing") {
    return linkBtn("Review mapping", "review-symbol", { value: s.broker });
  }
  if (s.status === "Stale") {
    return linkBtn("Read tick again", "read-symbol", {
      value: s.broker,
      attrs: 'aria-label="Read the latest tick for ' + esc(s.broker) + ' from MT5 (read-only)" title="Reads the latest tick from MT5. Cannot send an order."',
    });
  }
  return '<span class="muted">—</span>';
}

function marketPage() {
  const counts = marketCounts();
  const rows = symbolsFiltered();
  const dataIssues = counts.stale + counts.missing;
  const attention = dataIssues + counts.unmapped;
  const table =
    rows.length === 0
      ? emptyState({
          icon: "search",
          title: "No symbols match",
          text: "Clear the search or choose a different status. AXIOM does not hide stale or missing symbols.",
          actions: btn("Clear filters", { action: "clear-symbols", sm: true }),
        })
      : '<div class="table-wrap"><table class="table"><caption class="sr-only">Broker symbols, AXIOM mapping, freshness, and source</caption>' +
        '<thead><tr><th scope="col">Broker symbol</th><th scope="col">AXIOM symbol</th><th scope="col">Status</th>' +
        '<th scope="col" class="num">Spread (pips)</th><th scope="col">Last tick</th><th scope="col">Source</th><th scope="col" class="cell-actions">Action</th></tr></thead><tbody>' +
        rows
          .map(function (s) {
            return (
              "<tr" + (s.status === "Missing" || s.status === "Stale" || s.status === "Unmapped" ? ' class="is-flagged"' : "") + ">" +
              '<td class="table__sym">' + esc(s.broker) + "</td>" +
              "<td>" + (s.axiom ? '<span class="mono">' + esc(s.axiom) + "</span>" : '<span class="muted">Not mapped</span>') + "</td>" +
              '<td><span class="table__status">' + symbolStatusBadge(s.status) + "</span></td>" +
              '<td class="num">' + esc(s.spread) + "</td>" +
              '<td class="table__time">' + esc(s.tick) + "</td>" +
              '<td><span class="source-chip">' + icon("terminal", "", 12) + "MT5 catalogue</span></td>" +
              '<td class="cell-actions">' + symbolAction(s) + "</td></tr>"
            );
          })
          .join("") +
        "</tbody></table></div>";

  return (
    '<div class="page">' +
    pageHead({
      title: "Market data",
      lede: "What the MT5 symbol catalogue returned, how each broker symbol maps into AXIOM, and which prices are too old to use.",
      meta:
        '<span class="source-chip">' + icon("terminal", "", 13) + "Catalogue read " + esc(state.symbolLastRefresh) + "</span>" +
        '<span class="source-chip">' + icon("database", "", 13) + "Source: MT5 symbol catalogue</span>",
      actions:
        '<a class="btn btn--secondary" href="#/settings">Symbol settings</a>' +
        btn("Refresh symbol list", { variant: "primary", action: "refresh-symbols", icon: "refresh" }),
    }) +
    pageNotice() +
    '<div class="metric-grid">' +
    '<div class="metric"><span class="metric__label">' + icon("database", "", 12) + "Feed source</span>" +
    '<div class="metric__value metric__value--sm">MT5 symbol catalogue</div>' +
    '<div class="metric__meta">Read-only. AXIOM does not request a second provider.</div></div>' +
    '<div class="metric"><span class="metric__label">' + icon("clock", "", 12) + "Last update</span>" +
    '<div class="metric__value mono" style="font-size:21px">' + esc(state.symbolLastRefresh) + "</div>" +
    '<div class="metric__meta">Broker time offset is applied to display as local time.</div></div>' +
    '<div class="metric"><span class="metric__label">' + icon("map", "", 12) + "Symbol coverage</span>" +
    '<div class="metric__value">' + counts.mapped + " / " + counts.total + "</div>" +
    meter(counts.mapped, counts.total, "ok", counts.mapped + " of " + counts.total + " mapped") +
    '<div class="metric__meta">' + counts.unmapped + " broker symbols still need a mapping.</div></div>" +
    '<div class="metric"><span class="metric__label">' + icon("alertTriangle", "", 12) + "Needs attention</span>" +
    '<div class="metric__value">' + attention + "</div>" +
    '<div class="metric__meta">' + counts.stale + "&nbsp;stale · " + counts.missing + "&nbsp;missing · " + counts.unmapped + "&nbsp;unmapped</div></div>" +
    "</div>" +
    (attention
      ? '<div class="market-note">' + notice({
          tone: "warn",
          title: dataIssues + " symbols have stale or missing data",
          text: "Fresh data is required before strategy evaluation. Missing symbols are not substituted with a similar broker symbol.",
          actions:
            btn("Show stale", { action: "set-symbol-filter", value: "stale", sm: true }) +
            btn("Show missing", { action: "set-symbol-filter", value: "missing", sm: true }) +
            btn("Show unmapped", { action: "set-symbol-filter", value: "unmapped", sm: true }),
        }) + "</div>"
      : "") +
    '<div class="market-table">' +
    '<div class="toolbar">' +
    '<div class="search">' + icon("search", "", 16) +
    '<input class="input" type="search" placeholder="Search broker or AXIOM symbol" aria-label="Search symbols" value="' + esc(state.symbolQuery) + '" data-filter="symbol-search" data-focus-key="symbol-search">' +
    "</div>" +
    '<label class="cluster" style="gap:6px"><span class="sr-only">Filter by symbol status</span>' +
    '<select class="select" style="width:auto" data-filter="symbol-status">' +
    ["all", "live", "stale", "missing", "unmapped"]
      .map(function (v) {
        return '<option value="' + v + '"' + (state.symbolFilter === v ? " selected" : "") + ">" + (v === "all" ? "All statuses" : v.charAt(0).toUpperCase() + v.slice(1)) + "</option>";
      })
      .join("") +
    "</select></label>" +
    '<div class="toolbar__end"><span class="muted" style="font-size:12px">' + rows.length + " of " + state.symbols.length + " symbols</span>" +
    btn("Clear", { action: "clear-symbols", sm: true, variant: "quiet" }) + "</div>" +
    "</div>" +
    table +
    '<div class="market-note">' + notice({
      tone: "neutral",
      title: "How to read this table",
      text: "Status is the last reported state from the MT5 symbol catalogue. “Stale” means the last tick is older than the 90-second limit; “missing” means the broker catalogue did not return the symbol. Mapping is stored in AXIOM and never renames a symbol in MT5.",
    }) + "</div>" +
    "</div>" +
    footerNote() +
    "</div>"
  );
}

/* --------------------------------------------------------------------------
   Strategy
   -------------------------------------------------------------------------- */
function strategyPage() {
  const blockers = STRATEGY.blockers;
  return (
    '<div class="page">' +
    pageHead({
      title: "Strategy",
      lede: "The selected strategy, its admission evidence, and what must be resolved before it can be considered for live execution.",
      meta:
        '<span class="source-chip">' + icon("layers", "", 13) + "Selected 18 Nov 2026</span>" +
        '<span class="source-chip">' + icon("fileText", "", 13) + "Evidence " + esc(STRATEGY.evidence) + "</span>",
      actions:
        '<a class="btn btn--secondary" href="#/activity">Strategy history</a>',
    }) +
    pageNotice() +
    hero({
      tone: "warn",
      icon: "layers",
      title: "Strategy not admitted",
      text: "The strategy has an intact evidence package, but it has no unused out-of-sample window and its trade count is below the admission floor. Admission is separate from the account identity.",
      badge: badge("Not admitted", "warn", { icon: "ban" }),
      facts: [
        { label: "Strategy", value: esc(STRATEGY.name), meta: "v" + esc(STRATEGY.version) },
        { label: "Evidence", value: "3 of 5 pass", meta: "Signed package" },
        { label: "Last review", value: "18 Nov 2026", meta: "Operator" },
        { label: "LIVE scope", value: "Not granted", meta: "No candidate admitted" },
      ],
      actions:
        btn("Review evidence", { variant: "primary", action: "open-evidence", icon: "fileText" }) +
        btn("Open Activity & recovery", { action: "open-route", value: "activity" }),
      sideNote: "Strategy status does not change when the account changes.",
    }) +
    '<div class="section strategy-grid">' +
    '<article class="card" aria-labelledby="checks-title">' +
    '<div class="card__head"><div><h2 class="card__title" id="checks-title">Admission checks</h2>' +
    '<p class="card__sub">Five checks decide whether the strategy can be considered for live execution.</p></div>' +
    badge("3 pass · 2 fail", "warn", { plain: true }) + "</div>" +
    '<div class="card__body"><ul class="evidence-list">' +
    STRATEGY.checks
      .map(function (c) {
        const pass = c.result === "Pass";
        return '<li class="evidence-item">' +
          '<span class="checklist__mark ' + (pass ? "checklist__item--pass" : "checklist__item--fail") + '">' + icon(pass ? "check" : "x", "", 12) + "</span>" +
          '<div class="evidence-item__text"><strong>' + esc(c.title) + "</strong><span>" + esc(c.detail) + "</span></div>" +
          badge(c.result, pass ? "ok" : "danger", { plain: true }) +
          "</li>";
      })
      .join("") +
    "</ul></div></article>" +
    '<div class="strategy-side">' +
    '<article class="card" aria-labelledby="blockers-title">' +
    '<div class="card__head"><div><h2 class="card__title" id="blockers-title">Readiness blockers</h2>' +
    '<p class="card__sub">These are evidence problems, not account problems.</p></div></div>' +
    '<div class="card__body"><div class="stack">' +
    blockers
      .map(function (b) {
        return '<div class="notice tone--warn">' + '<span class="notice__icon">' + icon("alertTriangle", "", 16) + "</span>" +
          '<div class="notice__body"><div class="notice__title">' + esc(b.title) + "</div>" +
          '<div class="notice__text">' + esc(b.detail) + "</div>" +
          '<div class="notice__actions">' + btn("Review evidence", { action: "open-evidence", sm: true }) + "</div></div></div>";
      })
      .join("") +
    "</div>" +
    btn("Run validation", {
      action: "validation-blocked",
      sm: true,
      blockedReason: "A fresh out-of-sample window is required before validation can run. AXIOM will not reuse the consumed window.",
    }) +
    blockedReason("A fresh out-of-sample window is required before validation can run. AXIOM will not reuse the consumed window.") +
    "</div></article>" +
    notice({
      tone: "info",
      title: "Strategy status is separate from account status",
      text: "Switching accounts does not admit or un-admit a strategy. A verified account is necessary, but never sufficient, for LIVE execution.",
    }) +
    "</div></div>" +
    '<section class="section" aria-labelledby="review-history-title">' +
    '<div class="section-head"><div><h2 class="section-title" id="review-history-title">Review history</h2>' +
    '<p class="section-sub">Each review is retained with its result and reason. A historical PAPER-only admission is not a live grant.</p></div>' +
    '<span class="source-chip">' + icon("clock", "", 13) + "3 recorded reviews</span></div>" +
    '<article class="card"><div class="table-wrap table-wrap--flush"><table class="table review-table"><caption class="sr-only">Strategy review history</caption>' +
    '<thead><tr><th scope="col">Date</th><th scope="col">Reviewer</th><th scope="col">Result</th><th scope="col">Reason</th></tr></thead><tbody>' +
    STRATEGY.history
      .map(function (h) {
        return "<tr><td>" + esc(h.date) + '</td><td>' + esc(h.reviewer) + "</td>" +
          "<td>" + badge(h.result, h.tone, { plain: true }) + "</td>" +
          '<td class="muted">' + esc(h.reason) + "</td></tr>";
      })
      .join("") +
    "</tbody></table></div></article></section>" +
    footerNote() +
    "</div>"
  );
}

/* --------------------------------------------------------------------------
   Risk
   -------------------------------------------------------------------------- */
function resultBadge(result) {
  if (result === "Pass") return badge("Pass", "ok", { plain: true, icon: "check" });
  if (result === "Warn") return badge("Needs attention", "warn", { plain: true, icon: "alertTriangle" });
  return badge("Fail", "danger", { plain: true, icon: "x" });
}

function riskPage() {
  const warns = RISK_CHECKS.filter(function (c) { return c.result !== "Pass"; });
  const selected = selectedAccount();
  const read = state.mt5 && state.mt5.available ? state.mt5 : null;
  const mismatch = accountStatus() === "mismatch" && selected && read;
  const context = mismatch
    ? "These values describe MT5 account " + esc(read.mask) + ", not the account selected in AXIOM (" + esc(selected.mask) + "). "
    : "";
  return (
    '<div class="page">' +
    pageHead({
      title: "Risk",
      lede: "Account currency, declared leverage, margin mode, limits, and the validation results that decide whether sizing is safe.",
      meta:
        '<span class="source-chip">' + icon("terminal", "", 13) + "Read from MT5 " + esc(state.lastReadAt) + "</span>" +
        (read ? '<span class="source-chip">' + icon("user", "", 13) + "Active MT5 " + esc(read.mask) + "</span>" : "") +
        '<span class="source-chip">' + icon("lock", "", 13) + "Declared limits saved in AXIOM</span>",
      actions:
        '<a class="btn btn--secondary" href="#/activity">Risk history</a>',
    }) +
    pageNotice() +
    hero({
      tone: "warn",
      icon: "shield",
      title: "Risk needs verification",
      text: context + "Two values are not verified: declared leverage and the minimum stop distance for GBPUSD.a. AXIOM keeps position sizing blocked rather than guessing either value.",
      badge: badge("2 checks need attention", "warn", { icon: "alertTriangle" }),
      facts: [
        { label: "Account currency", value: "USD", meta: "Read from MT5" },
        { label: "Declared leverage", value: "1:100", meta: "Not verified" },
        { label: "Margin mode", value: "Hedging", meta: "Read from MT5" },
        { label: "LIVE sizing", value: "Blocked", meta: "Awaiting validation" },
      ],
      actions:
        '<a class="btn btn--primary" href="#/account">Review account details</a>' +
        btn("Open risk evidence", { action: "open-risk-evidence", icon: "fileText" }),
      sideNote: "Read values come from the last successful MT5 read at " + state.lastReadAt + ".",
    }) +
    '<section class="section" aria-labelledby="limits-title">' +
    '<div class="section-head"><div><h2 class="section-title" id="limits-title">Account and limit values</h2>' +
    '<p class="section-sub">Every value names its source. A saved limit is not a terminal fact; a missing read is not guessed.</p></div>' +
    badge("1 unverified", "warn", { plain: true }) + "</div>" +
    '<div class="limits-grid">' +
    RISK_LIMITS.map(function (l) {
      return '<div class="limit tone--' + l.tone + '">' +
        '<div class="limit__label">' + esc(l.label) + "</div>" +
        '<div class="limit__value">' + esc(l.value) + "</div>" +
        '<div class="limit__source">' + badge(l.source, l.tone, { plain: true }) + "</div></div>";
    }).join("") +
    "</div></section>" +
    '<section class="section risk-table" aria-labelledby="validation-title">' +
    '<div class="section-head"><div><h2 class="section-title" id="validation-title">Validation results</h2>' +
    '<p class="section-sub">A failed or unverified check blocks position sizing for LIVE. PAPER remains available.</p></div>' +
    '<span class="source-chip">' + icon("clock", "", 13) + "Last validated 14:32:08</span></div>" +
    '<article class="card"><div class="table-wrap table-wrap--flush"><table class="table"><caption class="sr-only">Risk validation checks and sources</caption>' +
    '<thead><tr><th scope="col">Check</th><th scope="col">Result</th><th scope="col">Explanation</th><th scope="col">Source</th></tr></thead><tbody>' +
    RISK_CHECKS.map(function (c) {
      return "<tr" + (c.result === "Warn" ? ' class="is-flagged"' : "") + ">" +
        "<td><strong>" + esc(c.check) + "</strong></td>" +
        "<td>" + resultBadge(c.result) + "</td>" +
        '<td class="muted">' + esc(c.detail) + "</td>" +
        '<td><span class="source-chip">' + icon("database", "", 12) + esc(c.source) + "</span></td></tr>";
    }).join("") +
    "</tbody></table></div></article>" +
    (warns.length
      ? '<div class="risk-explainer">' + notice({
          tone: "warn",
          title: "What needs attention, in plain language",
          text: warns.map(function (w) { return w.check + ": " + w.detail; }).join(" "),
          actions: '<a class="link" href="#/account">Review the account readback' + icon("chevronRight", "", 13) + "</a>",
        }) + "</div>"
      : "") +
    '<div class="risk-explainer">' + notice({
      tone: "info",
      title: "No value is inferred",
      text: "Read values come from the last successful MT5 read. Saved limits come from AXIOM's risk profile. When a value is missing, AXIOM keeps the dependent check open instead of substituting a default.",
    }) + "</div>" +
    "</section>" +
    footerNote() +
    "</div>"
  );
}

/* --------------------------------------------------------------------------
   Orders & positions
   -------------------------------------------------------------------------- */
function orderTable(list, kind) {
  if (!list.length) {
    if (kind === "positions") {
      return emptyState({
        icon: "list",
        title: "No open positions",
        text: "No broker-confirmed positions are recorded for the active account. AXIOM does not infer a position from a pending order.",
        actions: btn("Read broker state", { action: "open-read-broker", sm: true, icon: "refresh" }),
      });
    }
    return emptyState({
      icon: "search",
      title: "No matching orders",
      text: "Clear the symbol search to see every order in this view. Unresolved outcomes are never hidden.",
      actions: btn("Clear search", { action: "clear-orders", sm: true }),
    });
  }
  return (
    '<div class="table-wrap"><table class="table"><caption class="sr-only">Orders with symbol, side, size, entry, stop, target, status, and account</caption>' +
    '<thead><tr><th scope="col">Symbol</th><th scope="col">Side</th><th scope="col" class="num">Size</th><th scope="col" class="num">Entry</th>' +
    '<th scope="col" class="num">Stop</th><th scope="col" class="num">Target</th><th scope="col">Status</th><th scope="col">Account</th><th scope="col">Updated</th></tr></thead><tbody>' +
    list.map(function (o) {
      const unknown = o.status === "Unknown outcome";
      return '<tr class="' + (unknown ? "is-blocked" : "") + '">' +
        '<td class="table__sym">' + esc(o.symbol) + "</td>" +
        "<td>" + esc(o.side) + "</td>" +
        '<td class="num mono">' + esc(o.size) + "</td>" +
        '<td class="num mono">' + esc(o.entry) + "</td>" +
        '<td class="num mono">' + esc(o.stop) + "</td>" +
        '<td class="num mono">' + esc(o.target) + "</td>" +
        "<td><span class=\"table__status\">" + badge(o.status, unknown ? "danger" : "info", { plain: true, icon: unknown ? "helpCircle" : "clock" }) + "</span>" +
        '<div class="table__time">' + esc(o.evidence) + "</div></td>" +
        '<td class="table__acct">' + maskHTML(o.account) + "</td>" +
        '<td class="table__time">' + esc(o.updated) + "</td></tr>";
    }).join("") +
    "</tbody></table></div>"
  );
}

function ordersAccountNotice() {
  const selected = selectedAccount();
  const read = state.mt5 && state.mt5.available ? state.mt5 : null;
  const link = '<a class="link" href="#/account">Open account &amp; terminal' + icon("chevronRight", "", 13) + "</a>";
  if (state.connection === "disconnected") {
    return notice({
      tone: "warn",
      title: "MT5 is disconnected",
      text: "The rows below are the last saved broker view, not a live read. AXIOM cannot verify an order or position until the terminal answers again.",
      actions: link,
    });
  }
  if (!read) {
    return notice({
      tone: "warn",
      title: "The MT5 account read failed",
      text: "These rows are the last saved broker view, not a verified read of the active account. Live orders are blocked.",
      actions: link,
    });
  }
  if (!selected) {
    return notice({
      tone: "warn",
      title: "No AXIOM account is selected",
      text: "These rows belong to the MT5 account " + esc(read.mask) + " (" + esc(read.server) + "). With no AXIOM selection, new live orders are blocked.",
      actions: link,
    });
  }
  if (accountStatus() === "mismatch") {
    return notice({
      tone: "warn",
      title: "Orders belong to the active MT5 account",
      text: "These rows come from MT5 account " + esc(read.mask) + " (" + esc(read.server) + "), not the account selected in AXIOM (" + esc(selected.mask) + "). The table is read-only; new live orders stay blocked until the identities match.",
      actions: link,
    });
  }
  return "";
}

function ordersPage() {
  const tab = state.orderTab;
  const list = tab === "positions" ? POSITIONS : tab === "unresolved" ? UNRESOLVED_ORDERS : PENDING_ORDERS;
  const filtered = ordersFiltered(list);
  return (
    '<div class="page">' +
    pageHead({
      title: "Orders & positions",
      lede: "A dense operational record of what MT5 and the PAPER engine report. An unknown outcome is shown as unknown, never as settled.",
      meta:
        '<span class="source-chip">' + icon("terminal", "", 13) + "Broker status read " + esc(state.lastReadAt) + "</span>" +
        '<span class="source-chip">' + icon("list", "", 13) + "Source: MT5 order list and PAPER journal</span>",
      actions:
        btn("Read broker state", { variant: "primary", action: "open-read-broker", icon: "refresh" }),
    }) +
    pageNotice() +
    (ordersAccountNotice() ? '<div class="order-banner">' + ordersAccountNotice() + "</div>" : "") +
    '<div class="order-banner">' + notice({
      tone: "warn",
      title: "1 PAPER close outcome is unknown",
      text: "The EURUSD.a close has no settled fill. It is not counted as closed, it is not retried automatically, and it stays visible until evidence resolves it.",
      actions: '<a class="link" href="#/activity">Open recovery' + icon("chevronRight", "", 13) + "</a>",
    }) + "</div>" +
    '<div class="orders-summary" aria-label="Order counts">' +
    '<span class="orders-summary__item"><strong>0</strong> open positions</span><span class="orders-summary__sep" aria-hidden="true"></span>' +
    '<span class="orders-summary__item"><strong>2</strong> pending orders</span><span class="orders-summary__sep" aria-hidden="true"></span>' +
    '<span class="orders-summary__item"><strong>1</strong> unresolved outcome</span><span class="orders-summary__sep" aria-hidden="true"></span>' +
    '<span class="orders-summary__item">' + icon("terminal", "", 13) + " Account <span class=\"mono\">" + (state.mt5 && state.mt5.available ? esc(state.mt5.mask) : "Not read") + "</span></span>" +
    "</div>" +
    '<article class="card orders-card" aria-labelledby="orders-table-title">' +
    '<div class="orders-card__head"><h2 class="card__title" id="orders-table-title" style="position:absolute;left:-9999px">Orders and positions</h2>' +
    '<div class="tabs" role="tablist" aria-label="Order views">' +
    '<button class="tab" role="tab" aria-selected="' + (tab === "positions" ? "true" : "false") + '" data-action="set-order-tab" data-value="positions" data-focus-key="tab-positions">Open positions <span class="tab__count">0</span></button>' +
    '<button class="tab" role="tab" aria-selected="' + (tab === "pending" ? "true" : "false") + '" data-action="set-order-tab" data-value="pending" data-focus-key="tab-pending">Pending orders <span class="tab__count">2</span></button>' +
    '<button class="tab" role="tab" aria-selected="' + (tab === "unresolved" ? "true" : "false") + '" data-action="set-order-tab" data-value="unresolved" data-focus-key="tab-unresolved">Unresolved <span class="tab__count">1</span></button>' +
    "</div></div>" +
    '<div style="padding:12px 16px 0"><div class="toolbar" style="margin-bottom:0">' +
    '<div class="search">' + icon("search", "", 16) +
    '<input class="input input--sm" type="search" placeholder="Search symbol or side" aria-label="Search orders" value="' + esc(state.orderQuery) + '" data-filter="order-search" data-focus-key="order-search">' +
    "</div>" +
    '<div class="toolbar__end"><span class="muted" style="font-size:12px">' + filtered.length + " shown</span>" +
    btn("Clear", { action: "clear-orders", sm: true, variant: "quiet" }) + "</div></div></div>" +
    '<div class="orders-table-wrap" style="margin-top:12px">' +
    (tab === "unresolved" && filtered.length
      ? '<div style="padding:12px 16px 0">' + notice({ tone: "warn", title: "Unresolved orders are not settled", text: "AXIOM has no broker or engine evidence that this close completed. It offers no retry from this table." }) + "</div>"
      : "") +
    orderTable(filtered, tab) +
    "</div>" +
    '<div class="card__foot"><span>' + (tab === "positions" ? "Broker-confirmed positions only." : tab === "pending" ? "Pending orders are broker-confirmed at " + state.lastReadAt + "." : "Unknown outcomes stay visible until evidence resolves them.") + "</span>" +
    '<span class="source-chip">' + icon("lock", "", 12) + "Full tickets and account numbers are hidden</span></div>" +
    "</article>" +
    footerNote() +
    "</div>"
  );
}

/* --------------------------------------------------------------------------
   Live controls
   -------------------------------------------------------------------------- */
function modeCardPaper() {
  const running = state.paper.status === "running";
  return (
    '<article class="mode-card mode-card--paper" aria-labelledby="paper-title">' +
    '<div class="mode-card__head"><div><div class="mode-card__name" id="paper-title">' + modeBadge("PAPER") + " Paper</div>" +
    '<p class="mode-card__desc">Simulated fills in AXIOM. PAPER orders never reach MT5.</p></div>' +
    (running ? badge("Running", "ok", { plain: true, icon: "play" }) : badge("Stopped", "neutral", { plain: true, icon: "square" })) + "</div>" +
    '<div class="mode-card__body"><div class="mode-facts">' +
    '<div class="kv"><dt class="kv__k">Account binding</dt><dd class="kv__v mono">' + (state.mt5 && state.mt5.available ? maskHTML(state.mt5.mask) : "Not read") + "</dd></div>" +
    '<div class="kv"><dt class="kv__k">Fills</dt><dd class="kv__v">Local PAPER engine</dd></div>' +
    '<div class="kv"><dt class="kv__k">Data feed</dt><dd class="kv__v">MT5 symbols · read-only</dd></div>' +
    '<div class="kv"><dt class="kv__k">Started</dt><dd class="kv__v mono">' + (running ? esc(state.paper.startedAt) : "—") + "</dd></div>" +
    "</div>" +
    '<p class="muted" style="margin-top:10px;font-size:11px;line-height:1.5">Starting PAPER does not require a verified account, but it still uses the active account identity for attribution.</p>' +
    "</div>" +
    '<div class="mode-card__foot">' +
    (running
      ? btn("Stop PAPER session", { action: "open-stop-paper", icon: "square", variant: "secondary" })
      : btn("Start PAPER session", { action: "open-start-paper", icon: "play", variant: "primary" })) +
    "</div></article>"
  );
}

function modeCardLive() {
  const live = liveStateInfo();
  const canArm = live.state === "disarmed";
  const canDisarm = live.state === "ready";
  const blockReason =
    live.state === "blocked"
      ? live.detail + " Resolve the checks below before arming."
      : live.state === "unconfirmed"
      ? "Confirm PAPER or LIVE for this account first."
      : "";
  const selected = selectedAccount();
  const modeLine =
    state.modeConfirmed && state.tradingMode === "LIVE"
      ? modeBadge("LIVE") + " confirmed"
      : state.modeConfirmed && state.tradingMode === "PAPER"
      ? modeBadge("PAPER") + ' <span class="muted">· LIVE not confirmed</span>'
      : modeBadge(state.tradingMode) + " unconfirmed";
  return (
    '<article class="mode-card mode-card--live-card" aria-labelledby="live-title">' +
    '<div class="mode-card__head"><div><div class="mode-card__name" id="live-title">' + modeBadge("LIVE") + " Live</div>" +
    '<p class="mode-card__desc">Real orders through MT5. Arming is a separate, reviewed action.</p></div>' +
    badge(live.label, live.tone, { plain: true, icon: live.state === "ready" ? "alertOctagon" : live.state === "blocked" ? "ban" : live.state === "unconfirmed" ? "alertTriangle" : "lock" }) + "</div>" +
    '<div class="mode-card__body"><div class="mode-facts">' +
    '<div class="kv"><dt class="kv__k">Authorization</dt><dd class="kv__v">' +
    (live.state === "ready" ? badge("Armed", "live", { plain: true }) : live.state === "disarmed" ? badge("Not armed", "neutral", { plain: true }) : badge("Not authorized", "warn", { plain: true })) +
    "</dd></div>" +
    '<div class="kv"><dt class="kv__k">' + (live.state === "ready" ? "Bound account" : "Account to bind") + '</dt><dd class="kv__v mono">' + (selected ? maskHTML(selected.mask) : "None selected") + "</dd></div>" +
    '<div class="kv"><dt class="kv__k">MT5 account</dt><dd class="kv__v">' +
    (accountStatus() === "match" ? badge("Accounts match", "ok", { plain: true, icon: "check" }) : badge(accountStatusInfo().title, "warn", { plain: true })) + "</dd></div>" +
    '<div class="kv"><dt class="kv__k">Trading mode</dt><dd class="kv__v">' + modeLine + "</dd></div>" +
    "</div>" +
    '<p class="muted" style="margin-top:10px;font-size:11px;line-height:1.5">' +
    (live.state === "ready"
      ? "Illustrative armed state. Existing broker orders would remain in place if LIVE were disarmed."
      : "Arming does not place an order by itself. It authorizes the reviewed plan for the bound account.") +
    "</p>" +
    "</div>" +
    '<div class="mode-card__foot">' +
    (canDisarm
      ? btn("Disarm LIVE", { action: "open-disarm", icon: "lock", variant: "danger-quiet" }) +
        btn("Review scope", { action: "open-arm", icon: "fileText", variant: "secondary" })
      : btn("Review & arm", { action: "open-arm", icon: "shield", variant: "danger", blockedReason: canArm ? "" : blockReason })) +
    "</div>" +
    (canArm || !blockReason ? "" : blockedReason(blockReason)) +
    "</article>"
  );
}

function livePage() {
  const live = liveStateInfo();
  const selected = selectedAccount();
  const checks = readinessChecks();
  const failed = checks.filter(function (c) { return !c.pass; });
  return (
    '<div class="page">' +
    pageHead({
      title: "Live controls",
      lede: "PAPER and LIVE are separate. LIVE cannot be armed while an account, mode, strategy, risk, data, or recovery check is unresolved.",
      meta:
        '<span class="source-chip">' + icon("terminal", "", 13) + "Account read " + esc(state.lastReadAt) + "</span>" +
        '<span class="source-chip">' + icon("shield", "", 13) + "LIVE state: " + esc(live.label) + "</span>",
      actions:
        '<a class="btn btn--secondary" href="#/account">Account & terminal</a>' +
        btn("Open readiness details", { action: "scroll-to", value: "readiness", icon: "list" }),
    }) +
    pageNotice() +
    (!state.modeConfirmed
      ? '<div class="mode-prompt">' + notice({
          tone: "warn",
          title: "Trading mode needs confirmation",
          text: "The account identity changed or was re-read. AXIOM requires a fresh PAPER or LIVE confirmation before LIVE controls can be armed.",
          actions: btn("Confirm trading mode", { action: "open-mode-prompt", variant: "primary", sm: true, icon: "check" }),
        }) + "</div>"
      : "") +
    (state.livePreset === "disarmed" || state.livePreset === "ready"
      ? notice({
          tone: "warn",
          title: "Illustrative LIVE state",
          text: "This preview treats strategy, risk, and market-data checks as passing. No live authorization exists in this prototype and no order can be sent.",
          actions: btn("Reset to actual state", { action: "set-live-auto", sm: true }),
        })
      : "") +
    '<div class="live-layout" style="margin-top:16px">' +
    '<div class="mode-grid">' + modeCardPaper() + modeCardLive() + "</div>" +
    '<section class="section" id="readiness" aria-labelledby="readiness-title">' +
    '<div class="section-head"><div><h2 class="section-title" id="readiness-title">LIVE readiness</h2>' +
    '<p class="section-sub">Every check must pass before the arming review is offered. Each failed check names the page that can fix it.</p></div>' +
    (failed.length ? badge(failed.length + " blocked", "warn", { plain: true, icon: "ban" }) : badge("All checks pass", "ok", { plain: true, icon: "check" })) + "</div>" +
    '<article class="card"><div class="table-wrap table-wrap--flush"><table class="table readiness-table"><caption class="sr-only">LIVE readiness checks</caption>' +
    '<thead><tr><th scope="col">Check</th><th scope="col">Result</th><th scope="col">Detail</th><th scope="col" class="fix-cell">Where to fix</th></tr></thead><tbody>' +
    checks
      .map(function (c) {
        return '<tr' + (c.pass ? "" : ' class="is-flagged"') + ">" +
          "<td><strong>" + esc(c.label) + "</strong></td>" +
          "<td>" + (c.pass ? badge("Pass", "ok", { plain: true, icon: "check" }) : badge("Blocked", "warn", { plain: true, icon: "ban" })) + "</td>" +
          '<td class="muted">' + esc(c.detail) + "</td>" +
          '<td class="fix-cell">' + (c.pass ? '<span class="muted">—</span>' : '<a class="link" href="#/' + c.route + '">' + esc(c.fix) + "</a>") + "</td></tr>";
      })
      .join("") +
    "</tbody></table></div>" +
    '<div class="card__foot"><span>' + esc(live.detail) + "</span>" +
    (selected ? '<span class="mono">' + (live.state === "ready" ? "Bound: " : "Would bind: ") + maskHTML(selected.mask) + "</span>" : "") + "</div>" +
    "</article></section>" +
    '<article class="card live-explainer" aria-labelledby="arm-explainer-title">' +
    "<div><h3 id=\"arm-explainer-title\">Arm</h3><p>Authorizes the reviewed plan for the bound account. It does not send an order by itself, and it can be revoked.</p></div>" +
    "<div><h3>Start</h3><p>Begins evaluation in the installed product. This prototype does not offer Start: no live authorization exists and it cannot send an order.</p></div>" +
    "<div><h3>Stop / disarm</h3><p>Stops new submissions. Existing broker orders and positions are not cancelled or closed.</p></div>" +
    "</article>" +
    "</div>" +
    footerNote() +
    "</div>"
  );
}

/* --------------------------------------------------------------------------
   Activity & recovery
   -------------------------------------------------------------------------- */
function activityPage() {
  const events = activityFiltered();
  const filters = ["all", "Account", "Orders", "Risk", "Strategy", "Market data", "Live controls", "System"];
  const filterLabels = { all: "All", "Live controls": "Live" };
  return (
    '<div class="page">' +
    pageHead({
      title: "Activity & recovery",
      lede: "A chronological, searchable record of account reads, switch attempts, orders, protection changes, and saved run state — each attributed to an account.",
      meta:
        '<span class="source-chip">' + icon("database", "", 13) + "Append-only local audit record</span>" +
        '<span class="source-chip">' + icon("lock", "", 13) + "Masked identifiers only</span>",
      actions:
        '<a class="btn btn--secondary" href="#/settings">Local storage</a>' +
        btn("Read broker state", { variant: "primary", action: "open-read-broker", icon: "refresh" }),
    }) +
    pageNotice() +
    '<section class="section" aria-labelledby="recovery-title" style="margin-top:0">' +
    '<div class="section-head"><div><h2 class="section-title" id="recovery-title">Recovery & saved state</h2>' +
    '<p class="section-sub">Reconciliation is offered only where an evidence source exists. A read never sends an order or changes a stop.</p></div>' +
    badge("1 unresolved", "warn", { plain: true, icon: "helpCircle" }) + "</div>" +
    recoveryCards() +
    "</section>" +
    '<section class="section" aria-labelledby="activity-title">' +
    '<div class="section-head"><div><h2 class="section-title" id="activity-title">Audit timeline</h2>' +
    '<p class="section-sub">Search titles, details, accounts, and sources. Grouping follows the event date.</p></div>' +
    '<span class="source-chip">' + icon("clock", "", 13) + "Times shown in local time</span></div>" +
    '<div class="toolbar">' +
    '<div class="search activity-search">' + icon("search", "", 16) +
    '<input class="input" type="search" placeholder="Search activity" aria-label="Search activity" value="' + esc(state.activityQuery) + '" data-filter="activity-search" data-focus-key="activity-search">' +
    "</div>" +
    '<div class="filter-chips" role="group" aria-label="Filter activity by section">' +
    filters
      .map(function (f) {
        return '<button type="button" class="filter-chip" aria-pressed="' + (state.activityFilter === f ? "true" : "false") + '" data-action="filter-activity" data-value="' + f + '" data-focus-key="activity-filter-' + f + '">' +
          (filterLabels[f] || f) + "</button>";
      })
      .join("") +
    "</div>" +
    '<div class="toolbar__end"><span class="muted" style="font-size:12px">' + events.length + " events</span>" +
    btn("Clear", { action: "clear-activity", sm: true, variant: "quiet" }) + "</div>" +
    "</div>" +
    '<article class="card"><div class="activity-card__body">' +
    timelineHTML(events) +
    "</div></article></section>" +
    footerNote() +
    "</div>"
  );
}

/* --------------------------------------------------------------------------
   Settings
   -------------------------------------------------------------------------- */
function settingsRow(o) {
  return (
    '<div class="settings-row' + (o.wide ? " settings-row--wide" : "") + '">' +
    '<div><div class="settings-row__label">' + esc(o.label) + " " + (o.source || "") + "</div>" +
    '<p class="settings-row__help">' + o.help + "</p></div>" +
    '<div class="settings-row__control">' + o.control + "</div>" +
    "</div>"
  );
}

function settingsPage() {
  const counts = marketCounts();
  const selected = selectedAccount();
  const active = state.mt5 && state.mt5.available ? state.mt5 : null;
  return (
    '<div class="page settings-page">' +
    pageHead({
      title: "Settings",
      lede: "Saved configuration, read-only terminal facts, and the values that exist only for this session. Secrets are never shown here.",
      meta:
        '<span class="source-chip">' + icon("lock", "", 13) + "No password, token, or full account number is displayed</span>" +
        '<span class="source-chip">' + icon("clock", "", 13) + "Last saved " + esc(state.settingsSavedAt) + "</span>",
      actions:
        '<a class="btn btn--secondary" href="#/account">Account & terminal</a>' +
        btn("Open local storage", { action: "scroll-to", value: "storage", icon: "database" }),
    }) +
    pageNotice() +
    '<div class="settings-note">' + notice({
      tone: "info",
      title: "Saved settings and session state are different",
      text: "Saved settings are written to mt5_settings.local.json. Session values disappear when AXIOM closes and are labelled “Session only”. Neither contains a password.",
      actions: btn("Review storage", { action: "scroll-to", value: "storage", sm: true }),
    }) + "</div>" +
    '<div class="settings-grid">' +
    '<div>' +
    '<article class="card settings-card" aria-labelledby="terminal-settings-title">' +
    '<div class="settings-card__head"><div><h2 class="card__title" id="terminal-settings-title">Terminal</h2>' +
    '<p class="card__sub">How AXIOM launches and reads the local MT5 terminal.</p></div>' +
    badge("Saved", "neutral", { plain: true, icon: "lock" }) + "</div>" +
    '<div class="settings-card__body"><div class="settings-list">' +
    settingsRow({
      label: "Terminal path",
      wide: true,
      source: sourceBadge("saved"),
      help: "Full path to terminal64.exe. AXIOM reads the terminal; it does not install or update it.",
      control: '<input class="input input--mono" type="text" value="' + esc(state.settings.terminalPath) + '" data-setting="terminalPath" data-focus-key="terminalPath" aria-label="Terminal path" spellcheck="false">',
    }) +
    settingsRow({
      label: "Connect timeout",
      source: sourceBadge("saved"),
      help: "Seconds to wait for MT5 to start a session before reporting a connection failure.",
      control: '<div class="field__row"><input class="input" type="number" min="1" max="120" value="' + esc(state.settings.connectTimeout) + '" data-setting="connectTimeout" data-focus-key="connectTimeout" aria-label="Connect timeout in seconds" style="width:100px"><span class="muted">seconds</span></div>',
    }) +
    settingsRow({
      label: "Read timeout",
      source: sourceBadge("saved"),
      help: "Seconds to wait for an account or symbol read before leaving the value unverified.",
      control: '<div class="field__row"><input class="input" type="number" min="1" max="120" value="' + esc(state.settings.readTimeout) + '" data-setting="readTimeout" data-focus-key="readTimeout" aria-label="Read timeout in seconds" style="width:100px"><span class="muted">seconds</span></div>',
    }) +
    settingsRow({
      label: "Order-confirm timeout",
      source: sourceBadge("saved"),
      help: "Seconds to wait for a broker response before an order is recorded as unresolved.",
      control: '<div class="field__row"><input class="input" type="number" min="1" max="180" value="' + esc(state.settings.orderConfirmTimeout) + '" data-setting="orderConfirmTimeout" data-focus-key="orderConfirmTimeout" aria-label="Order confirmation timeout in seconds" style="width:100px"><span class="muted">seconds</span></div>',
    }) +
    "</div></div></article>" +
    '<article class="card settings-card" aria-labelledby="symbol-settings-title">' +
    '<div class="settings-card__head"><div><h2 class="card__title" id="symbol-settings-title">Symbols</h2>' +
    '<p class="card__sub">Broker suffix and mapping coverage. AXIOM never renames a symbol in MT5.</p></div>' +
    badge(counts.mapped + "/" + counts.total + " mapped", "neutral", { plain: true }) + "</div>" +
    '<div class="settings-card__body"><div class="settings-list">' +
    settingsRow({
      label: "Broker symbol suffix",
      source: sourceBadge("saved"),
      help: "Applied to canonical names such as EURUSD to match broker symbols such as EURUSD.a.",
      control: '<input class="input input--mono" type="text" value="' + esc(state.settings.symbolSuffix) + '" data-setting="symbolSuffix" data-focus-key="symbolSuffix" aria-label="Broker symbol suffix" spellcheck="false" style="width:120px">',
    }) +
    settingsRow({
      label: "Symbol mapping",
      source: sourceBadge("saved"),
      help: counts.mapped + " of " + counts.total + " broker symbols map to an AXIOM symbol. " + counts.unmapped + " remain unmapped.",
      control: '<a class="btn btn--secondary btn--sm" href="#/market">Open symbol mapping</a>',
    }) +
    "</div></div></article>" +
    '<article class="card settings-card" aria-labelledby="mode-settings-title">' +
    '<div class="settings-card__head"><div><h2 class="card__title" id="mode-settings-title">Mode preferences</h2>' +
    '<p class="card__sub">Defaults only. Changing a preference never arms LIVE or sends an order.</p></div>' +
    badge("Saved", "neutral", { plain: true, icon: "lock" }) + "</div>" +
    '<div class="settings-card__body"><div class="settings-list">' +
    settingsRow({
      label: "Default mode at startup",
      source: sourceBadge("saved"),
      help: "AXIOM opens in this mode. LIVE still requires a verified account, a fresh mode confirmation, all readiness checks, and an explicit arm review.",
      control: '<select class="select" data-setting="defaultMode" data-focus-key="defaultMode" aria-label="Default mode at startup"><option value="PAPER"' + (state.settings.defaultMode === "PAPER" ? " selected" : "") + '>PAPER</option><option value="LIVE"' + (state.settings.defaultMode === "LIVE" ? " selected" : "") + ">LIVE</option></select>",
    }) +
    settingsRow({
      label: "Expected account mode",
      source: sourceBadge("saved"),
      help: "The mode AXIOM expects from the selected account. Changing this does not change MT5.",
      control: '<select class="select" data-setting="expectedMode" data-focus-key="expectedMode" aria-label="Expected account mode"><option value="DEMO"' + (state.settings.expectedMode === "DEMO" ? " selected" : "") + '>DEMO</option><option value="REAL"' + (state.settings.expectedMode === "REAL" ? " selected" : "") + ">REAL</option></select>",
    }) +
    settingsRow({
      label: "Require review phrase before arming LIVE",
      source: sourceBadge("saved"),
      help: "The operator must type a confirmation phrase in the arm review. This is an additional safeguard, not a substitute for the readiness checks.",
      control: '<label class="check"><input type="checkbox" data-setting="armingPhrase"' + (state.settings.armingPhrase === "true" ? " checked" : "") + ' data-focus-key="armingPhrase"><span>Require the phrase “ARM LIVE”</span></label>',
    }) +
    "</div></div></article>" +
    "</div>" +
    '<div class="stack">' +
    '<article class="card" aria-labelledby="identity-settings-title">' +
    '<div class="card__head"><div><h2 class="card__title" id="identity-settings-title">Account identity</h2>' +
    '<p class="card__sub">AXIOM\'s expected account. This is an expectation, not a terminal fact.</p></div>' +
    sourceBadge("saved") + "</div>" +
    '<div class="card__body"><div class="terminal-facts">' +
    kv("Selected in AXIOM", selected ? '<span class="mono">' + maskHTML(selected.mask) + "</span>" : '<span class="muted">None selected</span>') +
    kv("Server", selected ? '<span class="mono">' + esc(selected.server) + "</span>" : '<span class="muted">—</span>') +
    kv("Expected mode", selected ? modeBadge(selected.mode) : '<span class="muted">—</span>') +
    kv("Last used", selected ? esc(selected.lastUsed) : '<span class="muted">—</span>') +
    kv("Active in MT5", active ? '<span class="mono">' + maskHTML(active.mask) + "</span> " + badge("Session only", "warn", { plain: true }) : badge("Not read", "neutral", { plain: true })) +
    "</div>" +
    '<p class="muted" style="margin-top:12px;font-size:11px;line-height:1.5">Changing the selection here or on the account page does not change MT5. Only an explicit <strong>Switch MT5 to this account</strong> request does.</p>' +
    '<div style="margin-top:12px"><a class="btn btn--secondary btn--sm" href="#/account">Open Account & terminal</a></div>' +
    "</div></article>" +
    '<article class="card" id="storage" aria-labelledby="storage-title">' +
    '<div class="card__head"><div><h2 class="card__title" id="storage-title">Local storage</h2>' +
    '<p class="card__sub">Where settings and the audit record live on this machine.</p></div>' +
    badge("Writable", "ok", { plain: true, icon: "check" }) + "</div>" +
    '<div class="card__body"><div class="stack-sm">' +
    '<div><div class="field__label">Settings file</div><code class="storage-path" title="' + esc(STORAGE_PATHS.settings) + '">' + pathHTML(STORAGE_PATHS.settings) + "</code></div>" +
    '<div><div class="field__label">Workstation state and audit</div><code class="storage-path" title="' + esc(STORAGE_PATHS.state) + '">' + pathHTML(STORAGE_PATHS.state) + "</code></div>" +
    '<div class="kv" style="grid-template-columns:120px 1fr"><dt class="kv__k">Last write</dt><dd class="kv__v mono">' + esc(state.settingsSavedAt) + '</dd><dt class="kv__k">Secrets</dt><dd class="kv__v">None stored here · OS credential vault</dd><dt class="kv__k">Audit record</dt><dd class="kv__v">Append-only · ' + state.events.length + " entries</dd></div>" +
    "</div></div></article>" +
    '<article class="card" aria-labelledby="session-title">' +
    '<div class="card__head"><div><h2 class="card__title" id="session-title">Session-only values</h2>' +
    '<p class="card__sub">These are not written to the settings file.</p></div>' +
    sourceBadge("session") + "</div>" +
    '<div class="card__body"><ul class="session-list">' +
    "<li><span>MT5 account readback</span><span class=\"val mono\">" + (active ? maskHTML(active.mask) + " · " + esc(active.readAt) : "None") + "</span></li>" +
    "<li><span>AXIOM selection preview</span><span class=\"val\">" + (previewAccount() ? maskHTML(previewAccount().mask) : "None") + "</span></li>" +
    "<li><span>Trading-mode confirmation</span><span class=\"val\">" + (state.modeConfirmed ? "Confirmed " + esc(state.modeConfirmedAt) : "Unconfirmed") + "</span></li>" +
    "<li><span>LIVE authorization</span><span class=\"val\">" + esc(liveStateInfo().label) + "</span></li>" +
    "<li><span>Prototype preview state</span><span class=\"val\">" + esc(SCENARIOS[state.scenario].label) + "</span></li>" +
    "</ul></div></article>" +
    "</div></div>" +
    '<section class="section" aria-labelledby="danger-title">' +
    '<div class="danger-zone">' +
    '<h2 class="danger-zone__title" id="danger-title">Reset local AXIOM state</h2>' +
    '<p class="danger-zone__text">In the workstation, this would remove the local state database and audit history. It would not change MT5, cancel broker orders, close positions, or delete saved account selections.</p>' +
    btn("Reset local state…", {
      variant: "danger-quiet",
      action: "reset-blocked",
      icon: "trash",
      blockedReason: "Not available in this design prototype. No local state is written or removed by this page.",
    }) +
    blockedReason("Not available in this design prototype. No local state is written or removed by this page.") +
    "</div></section>" +
    '<div class="save-bar" id="save-bar"' + (state.settingsDirty ? "" : " hidden") + ' role="status">' +
    icon("info", "", 16) +
    '<span class="save-bar__text"><strong>Unsaved changes.</strong> Saving writes mt5_settings.local.json. It does not change MT5.</span>' +
    '<span class="save-bar__actions">' +
    btn("Revert", { action: "revert-settings", variant: "quiet", sm: true }) +
    btn("Save changes", { action: "save-settings", variant: "primary", sm: true, icon: "check" }) +
    "</span></div>" +
    footerNote() +
    "</div>"
  );
}
