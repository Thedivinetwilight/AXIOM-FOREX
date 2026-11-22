/* ==========================================================================
   AXIOM Forex workstation — shared UI helpers and persistent shell
   ========================================================================== */

"use strict";

/* --------------------------------------------------------------------------
   Primitives
   -------------------------------------------------------------------------- */
function badge(text, tone, opts) {
  const o = opts || {};
  const classes = [
    "badge",
    "tone--" + (tone || "neutral"),
    o.plain ? "badge--plain" : "",
    o.lg ? "badge--lg" : "",
    o.outline ? "badge--outline" : "",
    o.cls || "",
  ]
    .filter(Boolean)
    .join(" ");
  return (
    '<span class="' + classes + '">' +
    (o.dot ? '<span class="dot"></span>' : "") +
    (o.icon ? icon(o.icon, "", 12) : "") +
    esc(text) +
    "</span>"
  );
}

function modeBadge(mode, opts) {
  const tone = mode === "PAPER" ? "paper" : mode === "LIVE" ? "live" : mode === "REAL" ? "live" : "neutral";
  return badge(mode, tone, Object.assign({ plain: true }, opts || {}));
}

function sourceChip(text, iconName) {
  return '<span class="source-chip">' + icon(iconName || "database", "", 13) + esc(text) + "</span>";
}

function btn(label, opts) {
  const o = opts || {};
  const attrs = [];
  if (o.action) attrs.push('data-action="' + o.action + '"');
  if (o.value) attrs.push('data-value="' + esc(o.value) + '"');
  if (o.blockedReason) {
    attrs.push('aria-disabled="true"');
    attrs.push('data-blocked="' + esc(o.blockedReason) + '"');
  }
  if (o.id) attrs.push('id="' + o.id + '"');
  if (o.attrs) attrs.push(o.attrs);
  const cls = [
    "btn",
    "btn--" + (o.variant || "secondary"),
    o.sm ? "btn--sm" : "",
    o.lg ? "btn--lg" : "",
    o.block ? "btn--block" : "",
    o.cls || "",
  ]
    .filter(Boolean)
    .join(" ");
  return (
    '<button type="button" class="' + cls + '" ' + attrs.join(" ") + ">" +
    (o.icon ? icon(o.icon, "", o.sm ? 14 : 16) : "") +
    "<span>" + esc(label) + "</span></button>"
  );
}

function linkBtn(label, action, opts) {
  const o = opts || {};
  return (
    '<button type="button" class="link ' + (o.cls || "") + '" data-action="' + action + '"' +
    (o.value ? ' data-value="' + esc(o.value) + '"' : "") +
    (o.attrs ? " " + o.attrs : "") + ">" +
    esc(label) + (o.arrow === false ? "" : icon("chevronRight", "", 13)) + "</button>"
  );
}

function hrefLink(label, href, opts) {
  const o = opts || {};
  return (
    '<a class="link ' + (o.cls || "") + '" href="' + href + '">' + esc(label) +
    (o.arrow === false ? "" : icon("chevronRight", "", 13)) + "</a>"
  );
}

function kv(k, v) {
  return '<div class="kv"><dt class="kv__k">' + esc(k) + '</dt><dd class="kv__v">' + v + "</dd></div>";
}

function pageHead(o) {
  return (
    '<div class="page-head">' +
    '<div class="page-head__copy">' +
    (o.eyebrow ? '<p class="eyebrow">' + esc(o.eyebrow) + "</p>" : "") +
    "<h1>" + esc(o.title) + "</h1>" +
    (o.lede ? '<p class="page-head__lede">' + o.lede + "</p>" : "") +
    (o.meta ? '<div class="page-head__meta">' + o.meta + "</div>" : "") +
    "</div>" +
    (o.actions ? '<div class="page-actions">' + o.actions + "</div>" : "") +
    "</div>"
  );
}

function notice(o) {
  const tone = o.tone || "info";
  const iconName = o.icon || (tone === "ok" ? "checkCircle" : tone === "warn" ? "alertTriangle" : tone === "danger" ? "alertOctagon" : "info");
  return (
    '<div class="notice tone--' + tone + (o.flat ? " notice--flat" : "") + '" role="' + (o.role || "note") + '">' +
    '<span class="notice__icon">' + icon(iconName, "", 17) + "</span>" +
    '<div class="notice__body">' +
    (o.title ? '<div class="notice__title">' + o.title + "</div>" : "") +
    (o.text ? '<div class="notice__text">' + o.text + "</div>" : "") +
    (o.actions ? '<div class="notice__actions">' + o.actions + "</div>" : "") +
    "</div>" +
    (o.dismiss
      ? '<button type="button" class="icon-btn" data-action="dismiss-notice" aria-label="Dismiss message">' +
        icon("x", "", 15) + "</button>"
      : "") +
    "</div>"
  );
}

function emptyState(o) {
  return (
    '<div class="empty">' +
    '<span class="empty__icon">' + icon(o.icon || "info", "", 18) + "</span>" +
    '<p class="empty__title">' + esc(o.title) + "</p>" +
    (o.text ? '<p class="empty__text">' + o.text + "</p>" : "") +
    (o.actions ? '<div class="empty__actions">' + o.actions + "</div>" : "") +
    "</div>"
  );
}

function blockedReason(text) {
  return '<p class="blocked-reason">' + icon("lock", "", 13) + esc(text) + "</p>";
}

function meter(value, max, tone, label) {
  const pct = max ? Math.round((value / max) * 100) : 0;
  return (
    '<div class="meter tone--' + (tone || "ok") + '">' +
    '<div class="meter__track" role="img" aria-label="' + esc(label || value + " of " + max) + '">' +
    '<div class="meter__fill" style="width:' + pct + '%"></div></div>' +
    '<span class="meter__value">' + esc(label || value + " / " + max) + "</span></div>"
  );
}

function footerNote() {
  return (
    '<div class="footer-note">' +
    icon("flask", "", 14) +
    "<span><strong>Design prototype.</strong> Account and market values are illustrative; no MT5 terminal is connected and no order can be sent.</span>" +
    "<span aria-hidden=\"true\">·</span><span>Times shown in local time.</span>" +
    "</div>"
  );
}

function actionGroup(button, reason) {
  return '<div class="action-group">' + button + (reason ? blockedReason(reason) : "") + "</div>";
}

/* --------------------------------------------------------------------------
   Persistent shell
   -------------------------------------------------------------------------- */
const NAV_ITEMS = [
  { id: "overview", label: "Overview", icon: "grid" },
  { id: "account", label: "Account & terminal", icon: "terminal" },
  { id: "market", label: "Market data", icon: "chart" },
  { id: "strategy", label: "Strategy", icon: "layers" },
  { id: "risk", label: "Risk", icon: "shield" },
  { id: "orders", label: "Orders & positions", icon: "list" },
  { id: "live", label: "Live controls", icon: "sliders" },
  { id: "activity", label: "Activity & recovery", icon: "clock" },
  { id: "settings", label: "Settings", icon: "settings" },
];

function sidebarHTML() {
  const live = liveStateInfo();
  const current = state.route;
  const nav = NAV_ITEMS.map(function (item) {
    const active = item.id === current;
    const count = item.id === "activity" ? 1 : 0;
    return (
      '<a class="nav-item' + (active ? " is-active" : "") + '" href="#/' + item.id + '"' +
      (active ? ' aria-current="page"' : "") + ">" +
      icon(item.icon, "nav-icon", 17) +
      "<span>" + esc(item.label) + "</span>" +
      (count ? '<span class="nav-item__badge" aria-label="1 unresolved item">' + count + "</span>" : "") +
      "</a>"
    );
  }).join("");

  const readFailed = !state.mt5 || !state.mt5.available;
  const connectionText = state.loading
    ? "Reading MT5…"
    : state.connection === "disconnected"
      ? "Disconnected"
      : readFailed
        ? "Connected · read failed"
        : "MT5 connected";
  const dotTone = state.loading ? "warn" : state.connection === "disconnected" ? "neutral" : readFailed ? "warn" : "ok";
  const identity = state.mt5 && state.mt5.available ? maskHTML(state.mt5.mask) : "No identity read";

  return (
    '<aside class="sidebar' + (state.menuOpen ? " is-open" : "") + '" id="sidebar" aria-label="Workstation navigation">' +
    '<div class="sidebar__brand-row">' +
    '<a class="sidebar__brand" href="#/overview">' +
    '<span class="brand-mark">' +
    '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M12 2 21 7v10l-9 5-9-5V7l9-5Z"/><path d="m3 7 9 5 9-5"/><path d="M12 12v10"/>' +
    "</svg></span>" +
    '<span class="brand-text"><span class="brand-name">AXIOM</span><span class="brand-sub">Forex workstation</span></span>' +
    "</a>" +
    '<button type="button" class="icon-btn sidebar__close" data-action="close-menu" aria-label="Close navigation">' +
    icon("x", "", 18) + "</button>" +
    "</div>" +
    '<div class="sidebar__context" aria-label="Workspace context">' +
    '<div class="context-row"><span class="context-key">Workspace</span><span class="context-val">Local</span></div>' +
    '<div class="context-row"><span class="context-key">Data</span><span class="context-val">Illustrative</span></div>' +
    "</div>" +
    '<nav class="nav" aria-label="Workstation">' +
    '<p class="nav-label">Workspace</p>' +
    nav +
    "</nav>" +
    '<div class="sidebar__foot">' +
    '<div class="side-status">' +
    '<div class="side-status__line"><span class="dot tone--' + dotTone + '"></span><strong>' + esc(connectionText) + "</strong></div>" +
    '<div class="side-status__line"><span class="side-status__mask">' + identity + "</span>" +
    (state.mt5 && state.mt5.available ? " · " + esc(state.mt5.mode) : "") + "</div>" +
    '<div class="side-status__modes">' +
    modeBadge(state.tradingMode) +
    '<span class="badge tone--' + live.tone + ' badge--plain">LIVE ' + esc(live.label) + "</span>" +
    "</div>" +
    "</div>" +
    '<p class="side-note"><span class="badge">Prototype</span> Illustrative data. No terminal connected; no order can be sent.</p>' +
    "</div>" +
    "</aside>" +
    (state.menuOpen ? '<div class="sidebar-scrim" data-action="close-menu" aria-hidden="true"></div>' : "")
  );
}

function podText(value) {
  return String(value == null ? "" : value).replace(/<[^>]*>/g, " ");
}

function pod(o) {
  return (
    '<a class="pod ' + (o.kind ? "pod--" + o.kind + " " : "") + (o.cls || "") + '" href="' + o.href + '" aria-label="' + esc(o.aria) + '">' +
    '<span class="pod__label" title="' + esc(o.label) + '">' + esc(o.label) + "</span>" +
    '<span class="pod__row"><span class="pod__value" title="' + esc(podText(o.value).trim()) + '">' + o.value + "</span></span>" +
    '<span class="pod__sub" title="' + esc(podText(o.sub).trim()) + '">' + o.sub + "</span>" +
    "</a>"
  );
}

function connectionChip() {
  const status = accountStatus();
  let value, tone, title;
  if (state.loading) {
    value = "Reading…";
    tone = "warn";
    title = "Overall connection: reading the active account from MT5";
  } else if (state.connection === "disconnected") {
    value = "Offline";
    tone = "neutral";
    title = "Overall connection: no MT5 terminal session";
  } else if (!state.mt5 || !state.mt5.available) {
    value = "Read failed";
    tone = "warn";
    title = "Overall connection: terminal connected but the account read failed";
  } else if (!selectedAccount()) {
    value = "No selection";
    tone = "warn";
    title = "Overall connection: MT5 read succeeded, but no AXIOM account is selected";
  } else if (status === "match") {
    value = "Verified";
    tone = "ok";
    title = "Overall connection: MT5 readback and AXIOM selection agree";
  } else {
    value = "Mismatch";
    tone = "warn";
    title = "Overall connection: the MT5 account does not match the AXIOM selection";
  }
  return (
    '<div class="conn-chip tone--' + tone + '" title="' + esc(title) + '">' +
    '<span class="conn-chip__label">Connection</span>' +
    '<span class="conn-chip__value"><span class="dot tone--' + tone + '"></span>' + esc(value) + "</span></div>"
  );
}

function topbarHTML() {
  const status = accountStatus();
  const info = accountStatusInfo();
  const live = liveStateInfo();
  const loading = !!state.loading;

  let connection;
  if (loading) {
    connection = pod({
      label: "MT5 terminal",
      href: "#/account",
      kind: "connection",
      value: '<span class="dot tone--warn"></span>Reading…',
      sub: "Reading the active account",
      aria: "MT5 terminal: reading the active account. Open account and terminal.",
    });
  } else if (state.connection === "disconnected") {
    connection = pod({
      label: "MT5 terminal",
      href: "#/account",
      kind: "connection",
      value: '<span class="dot tone--neutral"></span>Disconnected',
      sub: "No open terminal session",
      aria: "MT5 terminal: disconnected. Open account and terminal.",
    });
  } else if (!state.mt5 || !state.mt5.available) {
    connection = pod({
      label: "MT5 terminal",
      href: "#/account",
      kind: "connection",
      value: '<span class="dot tone--warn"></span>Connected · read failed',
      sub: "Last attempt " + esc(state.readFailedAt),
      aria: "MT5 terminal: connected but the account read failed. Open account and terminal.",
    });
  } else {
    connection = pod({
      label: "MT5 terminal",
      href: "#/account",
      kind: "connection",
      value: '<span class="dot tone--ok"></span>Connected',
      sub: "Verified " + esc(state.lastReadAt),
      aria: "MT5 terminal: connected, account verified at " + state.lastReadAt + ". Open account and terminal.",
    });
  }

  let accountValue;
  let accountSub;
  if (!state.mt5 || !state.mt5.available) {
    accountValue = '<span class="status-unknown">Identity not read</span>';
    accountSub =
      status === "disconnected"
        ? "Connect to read the terminal"
        : "Read failed · AXIOM cannot compare";
  } else {
    accountValue = maskHTML(state.mt5.mask) + " " + modeBadge(state.mt5.mode, { cls: "badge--xs" });
    const diffKeys = mismatchRows().map(function (r) { return r.key; });
    const sel = selectedAccount();
    accountSub = !sel
      ? "no AXIOM selection · " + esc(state.mt5.server)
      : status === "match"
      ? "matches AXIOM · " + esc(state.mt5.server)
      : status === "mismatch" && diffKeys.indexOf("server") >= 0 && diffKeys.indexOf("login") < 0
      ? "AXIOM expects server " + esc(sel.server)
      : "AXIOM expects " + maskHTML(sel.mask);
  }
  const account = pod({
    label: "Active in MT5",
    href: "#/account",
    kind: "account",
    cls: status === "mismatch" ? "is-mismatch" : "",
    value: accountValue,
    sub: accountSub,
    aria:
      "Active in MT5: " +
      (state.mt5 && state.mt5.available ? state.mt5.mask + " on " + state.mt5.server + ", " + state.mt5.mode : "identity not read") +
      ". AXIOM account status: " +
      info.title +
      ". Open account and terminal.",
  });

  const mode = pod({
    label: "Trading mode",
    href: "#/live",
    kind: "mode",
    value: modeBadge(state.tradingMode),
    sub: state.tradingMode === "PAPER" ? "Simulated fills" : "Real orders",
    aria: "Trading mode: " + state.tradingMode + ". Open live controls.",
  });

  const livePod = pod({
    label: "LIVE controls",
    href: "#/live",
    kind: "live",
    cls: live.state === "blocked" ? "is-blocked" : "",
    value: badge("LIVE", "live", { plain: true }) + "<span>" + esc(live.label) + "</span>",
    sub: esc(live.reason),
    aria: "LIVE controls: " + live.label + ". " + live.reason + ". Open live controls.",
  });

  return (
    '<header class="topbar">' +
    '<button type="button" class="menu-btn" data-action="toggle-menu" aria-expanded="' + (state.menuOpen ? "true" : "false") + '" aria-controls="sidebar">' +
    icon("menu", "", 16) + "Menu</button>" +
    '<div class="pods" role="group" aria-label="Workstation status">' +
    connection + account + mode + livePod +
    "</div>" +
    '<div class="topbar-tools">' +
    connectionChip() +
    '<button type="button" class="proto-btn" data-action="open-drawer" aria-haspopup="dialog" aria-label="Prototype preview states">' +
    icon("flask", "", 14) + "<span>Prototype</span>" +
    (hasPreviewOverride() ? '<span class="proto-dot" aria-label="preview state changed"></span>' : "") +
    "</button>" +
    "</div>" +
    "</header>"
  );
}

function hasPreviewOverride() {
  return state.scenario !== "mismatch-login" || state.livePreset !== "auto" || state.switchOutcome !== "success";
}

function renderShell() {
  const sidebarHost = document.getElementById("sidebar-host");
  const topbarHost = document.getElementById("topbar-host");
  if (sidebarHost) sidebarHost.innerHTML = sidebarHTML();
  if (topbarHost) topbarHost.innerHTML = topbarHTML();
  syncSidebar();
}

function syncSidebar() {
  const sidebar = document.getElementById("sidebar");
  if (!sidebar) return;
  const mobile = window.matchMedia ? window.matchMedia("(max-width: 1080px)").matches : false;
  const hidden = mobile && !state.menuOpen;
  try {
    sidebar.inert = hidden;
  } catch (err) {
    /* older engines: aria-hidden below still removes it from the a11y tree */
  }
  sidebar.setAttribute("aria-hidden", hidden ? "true" : "false");
}

/* --------------------------------------------------------------------------
   Shared page pieces
   -------------------------------------------------------------------------- */
function hero(o) {
  const side = o.actions
    ? '<div class="hero__side">' + o.actions + (o.sideNote ? '<p class="hero__side-note">' + o.sideNote + "</p>" : "") + "</div>"
    : "";
  const facts = o.facts
    ? '<div class="hero__facts">' +
      o.facts
        .map(function (f) {
          return (
            '<div class="hero-fact">' +
            '<span class="hero-fact__label">' + esc(f.label) + "</span>" +
            '<span class="hero-fact__value">' + f.value + "</span>" +
            (f.meta ? '<span class="hero-fact__meta">' + f.meta + "</span>" : "") +
            "</div>"
          );
        })
        .join("") +
      "</div>"
    : "";
  return (
    '<section class="hero tone--' + o.tone + (o.compact ? " hero--compact" : "") + '" aria-labelledby="hero-title">' +
    '<div class="hero__main">' +
    '<div class="hero__icon">' + icon(o.icon || "info", "", 22) + "</div>" +
    '<div class="hero__copy">' +
    '<div class="hero__title-row">' +
    '<h2 class="hero__title" id="hero-title">' + esc(o.title) + "</h2>" +
    (o.badge ? o.badge : "") +
    "</div>" +
    '<p class="hero__text">' + o.text + "</p>" +
    facts +
    "</div></div>" +
    side +
    "</section>"
  );
}

function readbackTable(mt5) {
  if (!mt5 || !mt5.available) {
    return notice({
      tone: "warn",
      title: "No usable readback",
      text: "MT5 did not return a complete account identity. AXIOM is not showing a value it did not read.",
    });
  }
  return (
    '<div class="table-wrap"><table class="table"><caption class="sr-only">MT5 account readback</caption><tbody>' +
    '<tr><th scope="row">Login</th><td class="mono">' + maskHTML(mt5.mask) + "</td></tr>" +
    '<tr><th scope="row">Server</th><td class="mono">' + esc(mt5.server) + "</td></tr>" +
    '<tr><th scope="row">Account mode</th><td>' + modeBadge(mt5.mode) + "</td></tr>" +
    '<tr><th scope="row">Currency</th><td>' + esc(mt5.currency || "Not read") + "</td></tr>" +
    '<tr><th scope="row">Read at</th><td class="mono">' + esc(mt5.readAt) + "</td></tr>" +
    '<tr><th scope="row">Source</th><td>' + sourceChip("Read from MT5 terminal", "terminal") + "</td></tr>" +
    "</tbody></table></div>"
  );
}

function identityCard(o) {
  const active = o.kind === "active";
  const roleIcon = active ? "terminal" : "grid";
  const role = active ? "Active in MT5" : o.preview ? "Selected in AXIOM (preview)" : "Selected in AXIOM";
  const source = active
    ? o.account
      ? "Read from MT5 terminal"
      : "MT5 terminal · no usable read"
    : "AXIOM account selection";
  const toneClass = o.tone === "warn" ? " identity--warn" : o.tone === "ok" ? " identity--ok" : "";
  const login = o.account
    ? '<span class="identity__login">' + maskHTML(o.account.mask) + "</span>"
    : '<span class="identity__login identity__login--unknown">' + esc(o.unknown || "Identity not read") + "</span>";

  const rows = active
    ? '<div class="identity__rows">' +
      kv("Server", o.account ? '<span class="mono">' + esc(o.account.server) + "</span>" : '<span class="muted">Not read</span>') +
      kv("Account mode", o.account ? modeBadge(o.account.mode) : '<span class="muted">Not read</span>') +
      kv("Currency", o.account ? esc(o.account.currency) + ' <span class="muted">· read</span>' : '<span class="muted">Not read</span>') +
      kv("Last verified", o.account ? '<span class="mono">' + esc(o.account.readAt) + "</span>" : '<span class="muted">Not verified</span>') +
      (o.account ? "" : kv("Last read attempt", '<span class="mono">' + esc(state.readFailedAt) + ' · failed</span>')) +
      "</div>"
    : '<div class="identity__rows">' +
      kv("Server", o.account ? '<span class="mono">' + esc(o.account.server) + "</span>" : '<span class="muted">None selected</span>') +
      kv("Expected mode", o.account ? modeBadge(o.account.mode) + ' <span class="muted">· configured</span>' : '<span class="muted">—</span>') +
      kv("Currency", o.account ? esc(o.account.currency) + ' <span class="muted">· configured</span>' : '<span class="muted">—</span>') +
      kv("Last used", o.account ? esc(o.account.lastUsed) : '<span class="muted">—</span>') +
      "</div>";

  return (
    '<article class="identity' + (active ? " identity--active" : "") + (o.preview ? " identity--preview" : "") + toneClass + '">' +
    '<header class="identity__head">' +
    '<div><span class="identity__role">' + icon(roleIcon, "", 14) + esc(role) + "</span>" +
    (o.preview ? '<span class="badge tone--warn badge--plain" style="margin-left:6px">Preview</span>' : "") +
    "</div>" +
    '<span class="source-chip">' + icon(active ? "terminal" : "grid", "", 13) + esc(source) + "</span>" +
    "</header>" +
    '<div class="identity__body">' + login + rows + "</div>" +
    '<footer class="identity__foot"><span>' +
    (active
      ? o.account
        ? "Source: MT5 terminal · " + esc(o.account.readAt)
        : "Source: MT5 terminal · no usable read"
      : o.preview
      ? "Preview only — not saved. MT5 has not changed."
      : "Saved in AXIOM · MT5 has not changed.") +
    "</span>" +
    (o.footAction || "") +
    "</footer>" +
    "</article>"
  );
}

function statusBadgeFor(status) {
  if (status === "match") return badge("Verified", "ok", { icon: "check" });
  if (status === "mismatch") return badge("Action required", "warn", { icon: "alertTriangle" });
  if (status === "unverified") return badge("Unverified", "warn", { icon: "helpCircle" });
  if (status === "disconnected") return badge("Offline", "neutral", { icon: "plug" });
  if (status === "checking") return badge("Reading", "neutral", { icon: "refresh" });
  return badge("Unknown", "neutral");
}

function timelineHTML(events) {
  if (!events.length) {
    return emptyState({
      icon: "search",
      title: "No activity matches",
      text: "Clear the search or choose a different activity filter. Nothing has been hidden from the audit record.",
      actions: btn("Clear filters", { action: "clear-activity", sm: true }),
    });
  }
  const groups = [];
  events.forEach(function (e) {
    let group = groups.find(function (g) { return g.id === e.group; });
    if (!group) {
      group = { id: e.group, items: [] };
      groups.push(group);
    }
    group.items.push(e);
  });
  return (
    '<ol class="timeline">' +
    groups
      .map(function (g) {
        return (
          '<li style="list-style:none"><p class="timeline-date">' + esc(eventGroupLabel(g.id)) + "</p>" +
          g.items
            .map(function (e) {
              const iconName =
                e.section === "Account" ? "terminal" :
                e.section === "Orders" ? "list" :
                e.section === "Risk" ? "shield" :
                e.section === "Strategy" ? "layers" :
                e.section === "Market data" ? "chart" :
                e.section === "Settings" ? "settings" :
                e.section === "Live controls" ? "sliders" :
                "clock";
              return (
                '<div class="timeline-item">' +
                '<span class="timeline-dot tone--' + e.tone + '">' + icon(iconName, "", 9) + "</span>" +
                '<div class="timeline-head"><span class="timeline-title">' + esc(e.title) + "</span>" +
                '<time class="timeline-time">' + esc(e.time) + "</time>" +
                (e.tag ? badge(e.tag, e.tone, { plain: true }) : "") +
                "</div>" +
                '<p class="timeline-text">' + esc(e.detail) + "</p>" +
                '<div class="timeline-meta">' +
                '<span>' + icon("user", "", 11) + " " + esc(e.account || "—") + "</span>" +
                '<span>' + esc(e.section) + "</span>" +
                '<span>Source: ' + esc(e.source) + "</span>" +
                "</div></div>"
              );
            })
            .join("") +
          "</li>"
        );
      })
      .join("") +
    "</ol>"
  );
}

function recoveryCards() {
  return (
    '<div class="recovery-grid">' +
    '<article class="recovery-card tone--warn">' +
    '<div class="recovery-card__head"><h3 class="recovery-card__title">PAPER close · outcome unknown</h3>' +
    badge("Unresolved", "warn", { plain: true, icon: "helpCircle" }) + "</div>" +
    '<p class="recovery-card__text">A close request for <span class="mono">EURUSD.a</span> reached the PAPER engine, but no settled fill was recorded. AXIOM does not retry the close or mark it closed.</p>' +
    '<div class="recovery-card__meta"><span>Account <span class="mono">35••••659</span></span><span>Since 13:58:02</span><span>Scope PAPER</span></div>' +
    '<div class="recovery-card__actions">' +
    btn("Read PAPER journal", { action: "open-paper-journal", sm: true, icon: "fileText" }) +
    btn("Reconcile from MT5", { action: "reconcile-blocked", sm: true, blockedReason: "A PAPER close cannot be reconciled from MT5. No broker record exists for it." }) +
    "</div>" +
    '<p class="recovery-card__note">Reconcile from MT5 would read the broker order list only; it cannot send or close an order. It is unavailable here because this PAPER close left no broker record.</p>' +
    "</article>" +
    '<article class="recovery-card tone--neutral">' +
    '<div class="recovery-card__head"><h3 class="recovery-card__title">Saved PAPER run state</h3>' +
    badge("Saved", "neutral", { plain: true, icon: "database" }) + "</div>" +
    '<p class="recovery-card__text">Run <span class="mono">ax-paper-20261121-2204</span> stopped with 0 open positions. Its recovery state is saved and can be read without changing anything.</p>' +
    '<div class="recovery-card__meta"><span>Account <span class="mono">35••••659</span></span><span>Stopped 21 Nov 22:04</span><span>Scope PAPER</span></div>' +
    '<div class="recovery-card__actions">' +
    btn("View run record", { action: "open-run-record", sm: true, icon: "fileText" }) +
    "</div></article>" +
    "</div>"
  );
}

function sourceBadge(kind) {
  if (kind === "session") return '<span class="source-badge source-badge--session">' + icon("clock", "", 11) + "Session only</span>";
  if (kind === "read") return '<span class="source-badge source-badge--read">' + icon("terminal", "", 11) + "Read from MT5</span>";
  return '<span class="source-badge">' + icon("lock", "", 11) + "Saved</span>";
}

/* Break long Windows paths at directory separators, never in the middle of a file name. */
function pathHTML(p) {
  return esc(p).replace(/\\/g, "\\<wbr>");
}
