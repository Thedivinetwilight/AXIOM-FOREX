/* ==========================================================================
   AXIOM Forex workstation — data, state machine and domain derivations
   --------------------------------------------------------------------------
   This is a DESIGN PROTOTYPE.  Every account here is represented only by a
   masked login; no full account number, password, token, or broker credential
   exists anywhere in these files.  Market values are illustrative and are
   labelled as such in the interface.

   The account rules are the point of the prototype:
     - AXIOM selection is what AXIOM expects. It is never "the current account".
     - MT5 active is only ever a readback. It is not inferred from a request.
     - A switch is requested, attempted, read back, and then verified or not.
     - A failed or ambiguous readback never implies the terminal stayed put.
   ========================================================================== */

"use strict";

/* --------------------------------------------------------------------------
   Icons: 24×24, 1.7 stroke, round caps, always paired with a text label.
   -------------------------------------------------------------------------- */
const ICONS = {
  grid: '<rect x="3" y="3" width="7" height="7" rx="1.4"/><rect x="14" y="3" width="7" height="7" rx="1.4"/><rect x="3" y="14" width="7" height="7" rx="1.4"/><rect x="14" y="14" width="7" height="7" rx="1.4"/>',
  terminal: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3"/><path d="M13 15h4"/>',
  chart: '<path d="M4 19V5"/><path d="M4 19h16"/><path d="m7 15 3-4 3 2 4-6"/>',
  layers: '<path d="m12 3 9 5-9 5-9-5 9-5Z"/><path d="m3 12 9 5 9-5"/><path d="m3 16 9 5 9-5"/>',
  shield: '<path d="M12 3 5 6v6c0 4.5 3 7.5 7 9 4-1.5 7-4.5 7-9V6l-7-3Z"/><path d="m9 12 2 2 4-4"/>',
  list: '<path d="M8 6h13"/><path d="M8 12h13"/><path d="M8 18h13"/><path d="M3 6h.01"/><path d="M3 12h.01"/><path d="M3 18h.01"/>',
  sliders: '<path d="M4 6h10"/><path d="M18 6h2"/><circle cx="16" cy="6" r="2"/><path d="M4 12h4"/><path d="M12 12h8"/><circle cx="10" cy="12" r="2"/><path d="M4 18h10"/><path d="M18 18h2"/><circle cx="16" cy="18" r="2"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9 7 7M17 17l2.1 2.1M19.1 4.9 17 7M7 17l-2.1 2.1"/>',
  alertTriangle: '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  alertOctagon: '<path d="m7.9 2.5 8.2 0 5.4 5.4v8.2l-5.4 5.4H7.9l-5.4-5.4V7.9Z"/><path d="M12 7v6"/><path d="M12 16h.01"/>',
  checkCircle: '<circle cx="12" cy="12" r="9"/><path d="m8.5 12.4 2.2 2.2 4.8-5"/>',
  xCircle: '<circle cx="12" cy="12" r="9"/><path d="m9 9 6 6"/><path d="m15 9-6 6"/>',
  helpCircle: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.6 2.6 0 1 1 4.3 2c-.9.7-1.8 1.3-1.8 2.5"/><path d="M12 17h.01"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5"/><path d="M12 8h.01"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.6-3.6"/>',
  x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  menu: '<path d="M4 6h16"/><path d="M4 12h16"/><path d="M4 18h16"/>',
  refresh: '<path d="M20 11a8 8 0 0 0-14.6-4L3 10"/><path d="M3 4v6h6"/><path d="M4 13a8 8 0 0 0 14.6 4L21 14"/><path d="M21 20v-6h-6"/>',
  plug: '<path d="M9 3v5"/><path d="M15 3v5"/><path d="M6 8h12v3a6 6 0 0 1-12 0Z"/><path d="M12 17v4"/>',
  lock: '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
  key: '<circle cx="8" cy="15" r="4"/><path d="m11 12 8-8"/><path d="m15 8 3 3"/>',
  ban: '<circle cx="12" cy="12" r="9"/><path d="m6 6 12 12"/>',
  arrowRight: '<path d="M4 12h16"/><path d="m14 6 6 6-6 6"/>',
  arrowUpRight: '<path d="M7 17 17 7"/><path d="M8 7h9v9"/>',
  chevronRight: '<path d="m9 6 6 6-6 6"/>',
  chevronDown: '<path d="m6 9 6 6 6-6"/>',
  user: '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.6-6 8-6s8 2 8 6"/>',
  server: '<rect x="3" y="4" width="18" height="6" rx="2"/><rect x="3" y="14" width="18" height="6" rx="2"/><path d="M7 7h.01"/><path d="M7 17h.01"/>',
  database: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v6c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 11v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/>',
  eye: '<path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6S2 12 2 12Z"/><circle cx="12" cy="12" r="2.5"/>',
  eyeOff: '<path d="m3 3 18 18"/><path d="M10.6 6.2A10.3 10.3 0 0 1 12 6c6.5 0 10 6 10 6a17 17 0 0 1-3.1 3.7"/><path d="M6.3 6.4A17 17 0 0 0 2 12s3.5 6 10 6a10 10 0 0 0 4.1-.9"/>',
  play: '<path d="m8 5 11 7-11 7V5Z"/>',
  square: '<rect x="6" y="6" width="12" height="12" rx="1"/>',
  fileText: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/><path d="M14 3v5h5"/><path d="M9 13h6"/><path d="M9 17h6"/>',
  flask: '<path d="M9 3h6"/><path d="M10 3v6l-5.2 9A2 2 0 0 0 6.5 21h11a2 2 0 0 0 1.7-3L14 9V3"/><path d="M8 15h8"/>',
  trash: '<path d="M4 7h16"/><path d="M9 7V4h6v3"/><path d="M6 7l1 13h10l1-13"/><path d="M10 11v5"/><path d="M14 11v5"/>',
  map: '<path d="m9 4-6 3v13l6-3 6 3 6-3V4l-6 3-6-3Z"/><path d="M9 4v13"/><path d="M15 7v13"/>',
  link: '<path d="M10 13a5 5 0 0 0 7 0l2-2a5 5 0 0 0-7-7l-1 1"/><path d="M14 11a5 5 0 0 0-7 0l-2 2a5 5 0 0 0 7 7l1-1"/>',
  calendar: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M8 3v4"/><path d="M16 3v4"/><path d="M3 11h18"/>',
  check: '<path d="m5 12 4 4L19 6"/>',
  minus: '<path d="M5 12h14"/>',
  more: '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
  download: '<path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M4 21h16"/>',
  target: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.4"/>',
  wifi: '<path d="M2 8.8a15 15 0 0 1 20 0"/><path d="M5.5 12.3a10 10 0 0 1 13 0"/><path d="M9 15.8a5 5 0 0 1 6 0"/><path d="M12 19h.01"/>',
  pin: '<path d="M12 21s7-5.3 7-11a7 7 0 1 0-14 0c0 5.7 7 11 7 11Z"/><circle cx="12" cy="10" r="2.5"/>',
  clockOff: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5"/><path d="m4 4 16 16"/>',
};

function icon(name, cls, size) {
  const paths = ICONS[name] || ICONS.info;
  const classes = cls ? "icon " + cls : "icon";
  return (
    '<svg class="' + classes + '" width="' + (size || 18) + '" height="' + (size || 18) +
    '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">' +
    paths + "</svg>"
  );
}

/* --------------------------------------------------------------------------
   Small formatting helpers
   -------------------------------------------------------------------------- */
function esc(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function maskHTML(mask) {
  if (!mask) return '<span class="mask-dots">••••••</span>';
  return esc(mask).replace(/••••/g, '<span class="mask-dots">••••</span>');
}

function byId(list, id) {
  return list.find(function (item) { return item.id === id; }) || null;
}

function pad2(n) {
  return n < 10 ? "0" + n : String(n);
}

/* A deterministic in-session clock keeps the prototype narrative coherent:
   14:32:08 is the read the page opens with, and every action moves it on. */
let SIM_SECONDS = 14 * 3600 + 32 * 60 + 8;

function advanceClock(seconds) {
  SIM_SECONDS += Math.max(1, seconds || 1);
}
function clockNow() {
  const h = Math.floor(SIM_SECONDS / 3600) % 24;
  const m = Math.floor(SIM_SECONDS / 60) % 60;
  const s = SIM_SECONDS % 60;
  return pad2(h) + ":" + pad2(m) + ":" + pad2(s);
}
function clockISO() {
  return "2026-11-22T" + clockNow() + "Z";
}

const TODAY_LABEL = "22 Nov 2026";
const YESTERDAY_LABEL = "21 Nov 2026";

/* --------------------------------------------------------------------------
   Configured accounts
   --------------------------------------------------------------------------
   Masked-only on purpose: the interface never needs the full login to ask MT5
   to switch, and the prototype should not carry identifiers it cannot show.
   -------------------------------------------------------------------------- */
const ACCOUNTS = [
  { id: "a1", mask: "35••••118", server: "ICMarketsSC-Demo", mode: "DEMO", currency: "USD", label: "IC Markets · Demo 01", lastUsed: "12 Nov" },
  { id: "a2", mask: "35••••659", server: "ICMarketsSC-Demo", mode: "DEMO", currency: "USD", label: "IC Markets · Demo 02", lastUsed: "19 Nov" },
  { id: "a3", mask: "62••••043", server: "Pepperstone-Demo04", mode: "DEMO", currency: "USD", label: "Pepperstone · Demo 04", lastUsed: "3 Nov" },
  { id: "a4", mask: "88••••257", server: "ICMarketsSC-Live12", mode: "REAL", currency: "USD", label: "IC Markets · Live 12", lastUsed: "Never" },
  { id: "a5", mask: "35••••659", server: "ICMarketsSC-Demo03", mode: "DEMO", currency: "USD", label: "IC Markets · Demo 03", lastUsed: "4 Nov" },
];

/* --------------------------------------------------------------------------
   Market data (illustrative)
   -------------------------------------------------------------------------- */
const SYMBOLS_SEED = [
  { broker: "EURUSD.a", axiom: "EURUSD", status: "Live", spread: "0.6", tick: "14:31:58" },
  { broker: "GBPUSD.a", axiom: "GBPUSD", status: "Stale", spread: "1.1", tick: "11:58:02" },
  { broker: "USDJPY.a", axiom: "USDJPY", status: "Live", spread: "0.7", tick: "14:31:57" },
  { broker: "AUDUSD.a", axiom: "AUDUSD", status: "Live", spread: "0.9", tick: "14:31:55" },
  { broker: "USDCAD.a", axiom: "USDCAD", status: "Live", spread: "1.0", tick: "14:31:54" },
  { broker: "USDCHF.a", axiom: "USDCHF", status: "Live", spread: "1.2", tick: "14:31:52" },
  { broker: "NZDUSD.a", axiom: "NZDUSD", status: "Missing", spread: "—", tick: "—" },
  { broker: "EURGBP.a", axiom: "EURGBP", status: "Missing", spread: "—", tick: "—" },
  { broker: "EURJPY.a", axiom: "EURJPY", status: "Live", spread: "0.8", tick: "14:31:51" },
  { broker: "GBPJPY.a", axiom: "GBPJPY", status: "Stale", spread: "1.4", tick: "12:04:19" },
  { broker: "XAUUSD.a", axiom: "", status: "Unmapped", spread: "18.0", tick: "14:31:50" },
  { broker: "XAGUSD.a", axiom: "", status: "Unmapped", spread: "22.0", tick: "14:31:48" },
];

/* --------------------------------------------------------------------------
   Orders and positions (illustrative; PAPER close is deliberately unknown)
   -------------------------------------------------------------------------- */
const PENDING_ORDERS = [
  { id: "o1", symbol: "EURUSD.a", side: "Buy limit", size: "0.20", entry: "1.08420", stop: "1.08180", target: "1.08920", status: "Pending", tone: "info", account: "35••••659", updated: "14:12:33", evidence: "Broker order list · 14:32:08" },
  { id: "o2", symbol: "GBPUSD.a", side: "Sell limit", size: "0.10", entry: "1.26850", stop: "1.27100", target: "1.26350", status: "Pending", tone: "info", account: "35••••659", updated: "13:47:10", evidence: "Broker order list · 14:32:08" },
];

const UNRESOLVED_ORDERS = [
  { id: "u1", symbol: "EURUSD.a", side: "Sell (close)", size: "0.10", entry: "1.08310", stop: "—", target: "—", status: "Unknown outcome", tone: "danger", account: "35••••659", updated: "13:58:02", evidence: "PAPER close request · no settled fill" },
];

const POSITIONS = [];

/* --------------------------------------------------------------------------
   Strategy, risk, settings (illustrative)
   -------------------------------------------------------------------------- */
const STRATEGY = {
  name: "London open breakout v3",
  version: "3.2.1",
  selected: "18 Nov 2026",
  state: "Not admitted",
  evidence: "3 of 5 checks pass",
  checks: [
    { title: "Evidence package signed", result: "Pass", detail: "Package ax-ev-20261118-0912 is intact and matches the reviewed version." },
    { title: "Validation window consumed", result: "Pass", detail: "The chronological validation window closed on 17 Nov 2026." },
    { title: "Fresh out-of-sample window available", result: "Fail", detail: "The only test window was used on 18 Nov. No unused window remains." },
    { title: "Minimum trade count reached", result: "Fail", detail: "112 qualifying trades; 300 required for admission." },
    { title: "Cost assumptions reviewed", result: "Pass", detail: "Spread, commission, and swap assumptions were reviewed with the evidence package." },
  ],
  blockers: [
    { title: "No unused out-of-sample window", detail: "The last test window was consumed by the 18 Nov review. AXIOM will not reuse it.", fix: "Create a fresh evaluation window before requesting admission." },
    { title: "Trade count below the admission floor", detail: "112 of 300 required trades. The shortfall is evidence quality, not an account problem.", fix: "Review the evidence package with the operator." },
  ],
  history: [
    { date: "18 Nov 2026", reviewer: "Operator", result: "Not admitted", tone: "warn", reason: "2 of 5 evidence checks unresolved." },
    { date: "12 Nov 2026", reviewer: "Operator", result: "Not admitted", tone: "warn", reason: "Out-of-sample window not yet reviewed." },
    { date: "4 Nov 2026", reviewer: "Operator", result: "PAPER only", tone: "ok", reason: "Admission limited to PAPER; live scope never granted." },
  ],
};

const RISK_LIMITS = [
  { label: "Account currency", value: "USD", source: "Read from MT5 · 14:32:08", tone: "ok" },
  { label: "Declared leverage", value: "1:100", source: "Saved in AXIOM · not verified", tone: "warn" },
  { label: "Margin mode", value: "Hedging", source: "Read from MT5 · 14:32:08", tone: "ok" },
  { label: "Risk per trade", value: "0.50%", source: "Saved in AXIOM", tone: "neutral" },
  { label: "Daily loss limit", value: "2.0%", source: "Saved in AXIOM", tone: "neutral" },
  { label: "Max open positions", value: "4", source: "Saved in AXIOM", tone: "neutral" },
];

const RISK_CHECKS = [
  { check: "Limits are internally consistent", result: "Pass", detail: "0.50% risk × 4 positions equals the 2.0% daily loss limit.", source: "AXIOM risk profile" },
  { check: "Account currency is available", result: "Pass", detail: "USD read from MT5 at 14:32:08.", source: "MT5 terminal" },
  { check: "Leverage re-read for this account", result: "Warn", detail: "The 1:100 value is declared in AXIOM settings. Leverage was not re-read after the account change, so position sizing stays blocked.", source: "AXIOM settings · MT5 read" },
  { check: "Margin mode supports four independent positions", result: "Pass", detail: "Hedging account; four positions can be held independently.", source: "MT5 terminal" },
  { check: "Minimum stop distance available for every symbol", result: "Warn", detail: "GBPUSD.a minimum stop distance was not returned by the MT5 symbol catalogue, so position sizing stays blocked.", source: "MT5 symbol catalogue" },
];

const SETTINGS_SEED = {
  terminalPath: "C:\\Program Files\\MetaTrader 5\\terminal64.exe",
  symbolSuffix: ".a",
  connectTimeout: "12",
  readTimeout: "8",
  orderConfirmTimeout: "20",
  defaultMode: "PAPER",
  expectedMode: "DEMO",
  armingPhrase: "true",
};

const STORAGE_PATHS = {
  settings: "C:\\Users\\operator\\AppData\\Roaming\\AXIOM\\mt5_settings.local.json",
  state: "C:\\Users\\operator\\AppData\\Local\\AXIOM\\workstation.db",
};

/* --------------------------------------------------------------------------
   Audit seed. Times are fixed so the story reads the same on every review.
   -------------------------------------------------------------------------- */
const BASE_EVENTS = [
  { id: "e01", group: "today", time: "14:32:08", section: "Account", tone: "warn", title: "MT5 account read", detail: "Read login, server, account mode, and currency from the terminal. AXIOM selection is 35••••118; MT5 reports 35••••659.", account: "35••••659", source: "MT5 terminal", tag: "Mismatch" },
  { id: "e02", group: "today", time: "14:31:52", section: "Market data", tone: "warn", title: "Symbol catalogue refreshed", detail: "12 broker symbols read: 6 live, 2 stale, 2 missing, 2 unmapped.", account: "35••••659", source: "MT5 symbol catalogue" },
  { id: "e03", group: "today", time: "13:58:02", section: "Orders", tone: "warn", title: "PAPER close requested", detail: "Close request for EURUSD.a sent to the PAPER engine. No settled fill was recorded; the outcome stays unknown.", account: "35••••659", source: "PAPER engine", tag: "Unresolved" },
  { id: "e04", group: "today", time: "12:10:44", section: "Live controls", tone: "danger", title: "LIVE arming refused", detail: "Arm request rejected before review: account identity does not match (mt5_account_mismatch).", account: "35••••659", source: "AXIOM guard", tag: "Blocked" },
  { id: "e05", group: "today", time: "11:58:02", section: "Market data", tone: "warn", title: "Quotes marked stale", detail: "GBPUSD.a and GBPJPY.a exceeded the 90-second freshness limit.", account: "35••••659", source: "Quote monitor" },
  { id: "e06", group: "today", time: "09:02:10", section: "System", tone: "neutral", title: "Workstation started", detail: "Local session opened in PAPER mode. No LIVE authorization present.", account: "—", source: "AXIOM workstation" },
  { id: "e07", group: "yesterday", time: "22:04:31", section: "System", tone: "neutral", title: "PAPER run saved", detail: "Run ax-paper-20261121-2204 stopped with 0 open positions. Recovery state saved; no live order was involved.", account: "35••••659", source: "PAPER runner", tag: "Saved run" },
  { id: "e08", group: "yesterday", time: "21:47:09", section: "Orders", tone: "neutral", title: "Protection change recorded", detail: "Stop on the pending GBPUSD.a order moved to 1.27100. Recorded locally; no new order was sent.", account: "35••••659", source: "AXIOM order journal" },
  { id: "e09", group: "yesterday", time: "18:12:55", section: "Risk", tone: "neutral", title: "Risk limits reviewed", detail: "Declared limits unchanged: 0.50% per trade, 2.0% daily loss, 4 open positions.", account: "35••••659", source: "AXIOM risk profile" },
  { id: "e10", group: "nov18", time: "16:20:03", section: "Strategy", tone: "warn", title: "Strategy review completed", detail: "London open breakout v3 was not admitted: 2 of 5 evidence checks unresolved. This did not change the account.", account: "—", source: "Strategy review" },
  { id: "e11", group: "nov18", time: "10:05:18", section: "Account", tone: "neutral", title: "AXIOM account selection saved", detail: "Selection set to 35••••118 on ICMarketsSC-Demo. MT5 was not changed.", account: "35••••118", source: "AXIOM settings", tag: "Saved" },
  { id: "e12", group: "nov12", time: "09:41:27", section: "Settings", tone: "neutral", title: "MT5 settings saved", detail: "Terminal path and connect timeout saved. No secret is stored in the settings file.", account: "—", source: "AXIOM settings" },
];

/* --------------------------------------------------------------------------
   State
   -------------------------------------------------------------------------- */
const state = {
  route: "overview",
  scenario: "mismatch-login",
  connection: "connected",
  accounts: ACCOUNTS.slice(),
  mt5: mt5From("a2", "14:32:08"),
  selectedId: "a1",
  previewId: null,
  modeConfirmed: true,
  modeConfirmedAt: "14:20:04",
  tradingMode: "PAPER",
  armed: false,
  livePreset: "auto",
  demoChecks: false,
  paper: { status: "stopped", startedAt: null },
  lastSwitch: null,
  recheckTarget: null,
  switchOutcome: "success",
  lastReadAt: "14:32:08",
  readFailedAt: "13:58:44",
  symbolLastRefresh: "14:31:58",
  events: BASE_EVENTS.map(function (e) { return Object.assign({}, e); }),
  notice: null,
  dialog: null,
  drawerOpen: false,
  loading: null,
  selectorQuery: "",
  symbolQuery: "",
  symbolFilter: "all",
  orderTab: "pending",
  orderQuery: "",
  activityQuery: "",
  activityFilter: "all",
  symbols: SYMBOLS_SEED.map(function (s) { return Object.assign({}, s); }),
  settings: Object.assign({}, SETTINGS_SEED),
  settingsSaved: Object.assign({}, SETTINGS_SEED),
  settingsDirty: false,
  settingsSavedAt: "14:26:11",
  checkingStage: 0,
  progressTimer: null,
  seq: 0,
};

function mt5From(accountId, readAt) {
  const account = byId(ACCOUNTS, accountId);
  if (!account) return null;
  return {
    accountId: account.id,
    mask: account.mask,
    server: account.server,
    mode: account.mode,
    currency: account.currency,
    leverage: "1:100",
    margin: "Hedging",
    available: true,
    readAt: readAt || clockNow(),
    source: "Read from MT5 terminal",
    build: "4755",
    tradeAllowed: true,
  };
}

/* --------------------------------------------------------------------------
   Scenarios — each one is a coherent account + connection state
   -------------------------------------------------------------------------- */
const SCENARIOS = {
  "mismatch-login": {
    label: "Account mismatch — login differs",
    hint: "MT5 is on 35••••659; AXIOM expects 35••••118.",
  },
  "mismatch-server": {
    label: "Server mismatch — server differs",
    hint: "Same login, different broker server.",
  },
  match: {
    label: "Accounts match — verified",
    hint: "MT5 readback and AXIOM selection agree.",
  },
  unverified: {
    label: "Unable to verify — read failed",
    hint: "The terminal did not return a usable identity.",
  },
  disconnected: {
    label: "Disconnected — no terminal session",
    hint: "No readback is possible until AXIOM connects.",
  },
  empty: {
    label: "No configured accounts",
    hint: "AXIOM has no selected identity to compare.",
  },
};

function applyScenario(name, options) {
  const silent = options && options.silent;
  clearProgressTimer();
  state.scenario = name;
  state.previewId = null;
  state.lastSwitch = null;
  state.recheckTarget = null;
  state.notice = null;
  state.selectorQuery = "";
  state.armed = false;
  state.livePreset = "auto";
  state.demoChecks = false;
  state.paper = { status: "stopped", startedAt: null };
  state.loading = null;
  state.tradingMode = "PAPER";
  state.modeConfirmedAt = "14:20:04";
  state.readFailedAt = "13:58:44";
  state.symbols = SYMBOLS_SEED.map(function (s) { return Object.assign({}, s); });
  state.events = BASE_EVENTS.map(function (e) { return Object.assign({}, e); });

  if (name === "mismatch-login") {
    state.connection = "connected";
    state.accounts = ACCOUNTS.slice();
    state.mt5 = mt5From("a2", "14:32:08");
    state.selectedId = "a1";
    state.modeConfirmed = true;
    state.lastReadAt = "14:32:08";
  } else if (name === "mismatch-server") {
    state.connection = "connected";
    state.accounts = ACCOUNTS.slice();
    state.mt5 = mt5From("a2", "14:32:08");
    state.selectedId = "a5";
    state.modeConfirmed = true;
    state.lastReadAt = "14:32:08";
  } else if (name === "match") {
    state.connection = "connected";
    state.accounts = ACCOUNTS.slice();
    state.mt5 = mt5From("a2", "14:32:08");
    state.selectedId = "a2";
    state.modeConfirmed = true;
    state.lastReadAt = "14:32:08";
  } else if (name === "unverified") {
    state.connection = "connected";
    state.accounts = ACCOUNTS.slice();
    state.mt5 = {
      accountId: null, mask: "", server: "", mode: "", currency: "",
      leverage: "", margin: "", available: false, readAt: "13:58:44",
      source: "MT5 readback unavailable", build: "4755", tradeAllowed: true,
      reason: "The terminal returned an incomplete account record.",
    };
    state.selectedId = "a1";
    state.modeConfirmed = true;
    state.readFailedAt = "13:58:44";
  } else if (name === "disconnected") {
    state.connection = "disconnected";
    state.accounts = ACCOUNTS.slice();
    state.mt5 = null;
    state.selectedId = "a1";
    state.modeConfirmed = false;
  } else if (name === "empty") {
    state.connection = "connected";
    state.accounts = [];
    state.mt5 = mt5From("a2", "14:32:08");
    state.selectedId = null;
    state.modeConfirmed = true;
    state.lastReadAt = "14:32:08";
  }
  syncScenarioEvents();
  if (!silent) announce("Preview state applied: " + SCENARIOS[name].label + ".");
}


/* Keep the audit excerpt coherent with the scenario that is being previewed.
   The events remain an audit record: this rewrites only the scenario seed, never
   the events produced by an operator action in this session. */
function syncScenarioEvents() {
  const info = accountStatusInfo();
  const active = state.mt5 && state.mt5.available ? state.mt5 : null;
  const sel = selectedAccount();
  const find = function (id) {
    return state.events.find(function (e) { return e.id === id; }) || null;
  };

  const read = find("e01");
  if (read) {
    read.time = active ? active.readAt : state.readFailedAt;
    read.account = active ? active.mask : "—";
    if (state.connection === "disconnected") {
      read.detail = "No terminal session was open. No account identity was read; AXIOM selection is " + (sel ? sel.mask : "empty") + ".";
      read.tag = "Offline";
      read.tone = "neutral";
    } else if (!active) {
      read.detail = "Account read failed: the terminal returned an incomplete record. AXIOM selection is " + (sel ? sel.mask : "empty") + ".";
      read.tag = "Unverified";
      read.tone = "warn";
    } else if (!sel) {
      read.detail = "Read login, server, account mode, and currency from the terminal. MT5 reports " + active.mask + "; no AXIOM account is selected.";
      read.tag = "Selection missing";
      read.tone = "warn";
    } else {
      read.detail = "Read login, server, account mode, and currency from the terminal. AXIOM selection is " + sel.mask + "; MT5 reports " + active.mask + ".";
      read.tag = info.status === "match" ? "Match" : info.status === "mismatch" ? "Mismatch" : "Unverified";
      read.tone = info.status === "match" ? "ok" : "warn";
    }
  }

  const selection = find("e11");
  if (selection) {
    if (sel) {
      selection.title = "AXIOM account selection saved";
      selection.detail = "Selection set to " + sel.mask + " on " + sel.server + ". MT5 was not changed.";
      selection.account = sel.mask;
      selection.tag = "Saved";
    } else {
      selection.title = "AXIOM account selection cleared";
      selection.detail = "No account is selected in AXIOM. MT5 was not changed.";
      selection.account = "—";
      selection.tag = "Saved";
    }
  }

  const refused = find("e04");
  if (refused) {
    refused.account = active ? active.mask : "—";
    if (info.status === "mismatch") {
      refused.detail = "Arm request rejected before review: account identity does not match (" + (info.code || "mt5_account_mismatch") + ").";
    } else if (info.status === "unverified") {
      refused.detail = sel
        ? "Arm request rejected before review: the MT5 account identity is not verified."
        : "Arm request rejected before review: no AXIOM account is selected.";
    } else if (info.status === "disconnected") {
      refused.detail = "Arm request rejected before review: no readable MT5 terminal session.";
    } else {
      refused.detail = "Arm request rejected before review: strategy is not admitted for live execution.";
    }
  }
}

function applyLivePreset(preset) {
  state.livePreset = preset;
  state.demoChecks = false;
  if (preset === "auto") {
    announce("LIVE indicator follows the account and readiness state.");
    return;
  }
  if (preset === "blocked") {
    applyScenario("mismatch-login", { silent: true });
    state.livePreset = "blocked";
    announce("Preview state applied: LIVE blocked by account mismatch.");
    return;
  }
  applyScenario("match", { silent: true });
  if (preset === "unconfirmed") {
    state.modeConfirmed = false;
    state.livePreset = "unconfirmed";
    announce("Preview state applied: accounts match, trading mode unconfirmed.");
    return;
  }
  state.demoChecks = true;
  state.modeConfirmed = true;
  state.tradingMode = "LIVE";
  state.armed = preset === "ready";
  state.livePreset = preset;
  announce(
    "Preview state applied: " +
      (preset === "ready" ? "LIVE armed." : "LIVE disarmed with all checks passing.") +
      " This is illustrative."
  );
}

/* --------------------------------------------------------------------------
   Domain derivations
   -------------------------------------------------------------------------- */
function selectedAccount() {
  return byId(state.accounts, state.selectedId);
}
function previewAccount() {
  return byId(state.accounts, state.previewId);
}
function effectiveSelection() {
  return previewAccount() || selectedAccount();
}

function compareRows(selection) {
  const sel = selection === undefined ? effectiveSelection() : selection;
  const mt5 = state.mt5;
  const readable = state.connection === "connected" && mt5 && mt5.available;
  const rows = [
    { key: "login", label: "Login", mt5: readable ? mt5.mask : null, sel: sel ? sel.mask : null },
    { key: "server", label: "Server", mt5: readable ? mt5.server : null, sel: sel ? sel.server : null },
    { key: "mode", label: "Account mode", mt5: readable ? mt5.mode : null, sel: sel ? sel.mode : null },
    { key: "currency", label: "Currency", mt5: readable ? mt5.currency : null, sel: sel ? sel.currency : null },
  ];
  rows.forEach(function (row) {
    if (!readable || !sel || !row.mt5 || !row.sel) row.result = "unknown";
    else row.result = row.mt5 === row.sel ? "match" : "differs";
  });
  return rows;
}

function mismatchRows() {
  return compareRows(selectedAccount()).filter(function (r) { return r.result === "differs"; });
}

function accountStatus() {
  if (state.loading) return "checking";
  if (state.connection === "disconnected" || !state.mt5) return "disconnected";
  if (!state.mt5.available) return "unverified";
  const sel = selectedAccount();
  if (!sel) return "unverified";
  return mismatchRows().length ? "mismatch" : "match";
}

function accountStatusInfo() {
  const status = accountStatus();
  const rows = mismatchRows();
  const diffKeys = rows.map(function (r) { return r.key; });
  const both = diffKeys.indexOf("login") >= 0 && diffKeys.indexOf("server") >= 0;
  let info = {
    status: status,
    tone: "neutral",
    icon: "helpCircle",
    title: "Unable to verify account",
    sentence: "AXIOM cannot compare the terminal account with its selection.",
    badge: "Unverified",
    code: null,
    differing: "Unknown",
  };

  if (status === "disconnected") {
    return {
      status: status,
      tone: "neutral",
      icon: "plug",
      title: "Disconnected",
      sentence: "AXIOM has no open session with the MT5 terminal, so no account readback is available.",
      badge: "Offline",
      code: "mt5_terminal_not_connected",
      differing: "Not read",
    };
  }
  if (status === "checking") {
    return {
      status: status,
      tone: "neutral",
      icon: "refresh",
      title: "Reading MT5",
      sentence: "AXIOM is reading the active account from the terminal. No identity is being changed.",
      badge: "Reading",
      code: null,
      differing: "Pending",
    };
  }
  if (status === "unverified") {
    if (!selectedAccount()) {
      info.sentence = "No account is selected in AXIOM, so there is no expected identity to compare with MT5.";
      info.differing = "Selection missing";
    } else if (!state.mt5 || !state.mt5.available) {
      info.sentence = "AXIOM could not read a consistent account identity from MT5, so it cannot confirm which account is active.";
      info.differing = "Readback unavailable";
    }
    return info;
  }
  if (status === "mismatch") {
    info.tone = "warn";
    info.icon = "alertTriangle";
    info.title = "Account mismatch";
    info.sentence = both
      ? "The MT5 login and server differ from the account selected in AXIOM."
      : diffKeys.indexOf("server") >= 0
      ? "The MT5 server differs from the server selected in AXIOM."
      : diffKeys.indexOf("login") >= 0
      ? "The MT5 login differs from the login selected in AXIOM."
      : "The MT5 account mode or currency differs from the account selected in AXIOM.";
    info.badge = "Action required";
    info.code = diffKeys.indexOf("server") >= 0 ? "mt5_server_mismatch" : "mt5_account_mismatch";
    info.differing = rows.map(function (r) { return r.label; }).join(" and ");
    return info;
  }
  return {
    status: "match",
    tone: "ok",
    icon: "checkCircle",
    title: "Accounts match",
    sentence: "The MT5 readback and AXIOM selection agree on login, server, account mode, and currency.",
    badge: "Verified",
    code: null,
    differing: "None",
  };
}

function readinessChecks() {
  const demo = state.demoChecks;
  const acc = accountStatus();
  return [
    {
      id: "account",
      label: "Account identities match",
      blocked: "Account mismatch",
      pass: acc === "match",
      detail:
        acc === "match"
          ? "MT5 readback and AXIOM selection agree."
          : acc === "disconnected"
          ? "No terminal session is open."
          : acc === "unverified"
          ? "No verified MT5 identity is available."
          : "The MT5 identity differs from AXIOM's selection.",
      fix: "Open Account & terminal",
      route: "account",
    },
    {
      id: "terminal",
      label: "MT5 terminal connected and readable",
      blocked: "Terminal not readable",
      pass: state.connection === "connected" && !!state.mt5 && state.mt5.available,
      detail:
        state.connection === "connected" && state.mt5 && state.mt5.available
          ? "Terminal answered; account read at " + state.lastReadAt + "."
          : "AXIOM has no usable terminal readback.",
      fix: "Connect & verify",
      route: "account",
    },
    {
      id: "mode",
      label: "Trading mode confirmed for this account",
      blocked: "Trading mode unconfirmed",
      pass: state.modeConfirmed,
      detail: state.modeConfirmed
        ? state.tradingMode + " confirmed at " + state.modeConfirmedAt + "."
        : "The account changed. Confirm PAPER or LIVE before arming.",
      fix: "Confirm trading mode",
      route: "live",
    },
    {
      id: "strategy",
      label: "Strategy admitted for live execution",
      blocked: "Strategy not admitted",
      pass: demo,
      detail: demo
        ? "Strategy admission is illustrative in this preview state."
        : "London open breakout v3 is not admitted: 2 evidence checks unresolved.",
      fix: "Open Strategy",
      route: "strategy",
    },
    {
      id: "risk",
      label: "Risk limits validated for the active account",
      blocked: "Risk limits unverified",
      pass: demo,
      detail: demo
        ? "Limits are illustrative in this preview state."
        : "Leverage and minimum stop distance are unverified; position sizing is blocked.",
      fix: "Open Risk",
      route: "risk",
    },
    {
      id: "data",
      label: "Market data fresh for every mapped symbol",
      blocked: "Market data stale or missing",
      pass: demo,
      detail: demo
        ? "Freshness is illustrative in this preview state."
        : "GBPUSD.a and GBPJPY.a are stale; two symbols are missing.",
      fix: "Open Market data",
      route: "market",
    },
    {
      id: "recovery",
      label: "No unresolved LIVE recovery item",
      blocked: "Unresolved recovery item",
      pass: true,
      detail: "One PAPER close is unresolved. It stays attributed to PAPER and does not block LIVE.",
      fix: "Open Activity & recovery",
      route: "activity",
    },
    {
      id: "inflight",
      label: "No live order or close in flight",
      blocked: "Order outcome in flight",
      pass: true,
      detail: "No live order, close, or protection change is awaiting a broker response.",
      fix: "Open Orders & positions",
      route: "orders",
    },
  ];
}

function failingChecks() {
  return readinessChecks().filter(function (c) { return !c.pass; });
}

function liveStateInfo() {
  const failing = failingChecks();
  let preset = state.livePreset;
  if (preset === "ready") {
    return {
      state: "ready",
      label: "Armed and ready",
      tone: "danger",
      reason: "Armed for the reviewed plan",
      detail: "Illustrative state: every check passes and LIVE is armed. This prototype cannot send an order.",
    };
  }
  if (preset === "disarmed") {
    return {
      state: "disarmed",
      label: "Not armed",
      tone: "neutral",
      reason: "All checks pass; not armed",
      detail: "Illustrative state: every check passes, but the operator has not armed LIVE.",
    };
  }
  if (preset === "unconfirmed") {
    return {
      state: "unconfirmed",
      label: "Mode unconfirmed",
      tone: "warn",
      reason: "Trading mode unconfirmed",
      detail: "The account identity changed. Confirm PAPER or LIVE before LIVE controls can be armed.",
    };
  }
  if (accountStatus() === "mismatch") {
    return { state: "blocked", label: "Blocked", tone: "danger", reason: "Account mismatch", detail: accountStatusInfo().sentence };
  }
  if (accountStatus() === "unverified") {
    return {
      state: "blocked",
      label: "Blocked",
      tone: "danger",
      reason: selectedAccount() ? "Account unverified" : "No AXIOM selection",
      detail: accountStatusInfo().sentence,
    };
  }
  if (accountStatus() === "disconnected") {
    return { state: "blocked", label: "Blocked", tone: "danger", reason: "Terminal disconnected", detail: accountStatusInfo().sentence };
  }
  if (!state.modeConfirmed) {
    return { state: "unconfirmed", label: "Mode unconfirmed", tone: "warn", reason: "Trading mode unconfirmed", detail: "Confirm PAPER or LIVE for this account." };
  }
  if (state.armed) {
    return { state: "ready", label: "Armed and ready", tone: "danger", reason: "Armed for the reviewed plan", detail: "LIVE is armed. The next eligible signal can submit a real order." };
  }
  if (failing.length) {
    const first = failing[0];
    return { state: "blocked", label: "Blocked", tone: "danger", reason: first.blocked, detail: first.detail };
  }
  return {
    state: "disarmed",
    label: "Not armed",
    tone: "neutral",
    reason: "All checks pass; not armed",
    detail: "Every required check passes, but LIVE has not been armed.",
  };
}

function primaryBlocker() {
  const failing = failingChecks();
  return failing.length ? failing[0] : null;
}

function canRequestSwitch() {
  const sel = effectiveSelection();
  if (state.connection !== "connected") return { ok: false, reason: "Connect to MT5 before requesting an account switch." };
  if (!state.mt5 || !state.mt5.available) return { ok: false, reason: "Read the active MT5 account before requesting a switch." };
  if (!sel) return { ok: false, reason: "Choose an account in AXIOM first." };
  if (state.mt5.mask === sel.mask && state.mt5.server === sel.server) {
    return { ok: false, reason: "AXIOM already selects the account active in MT5. There is nothing to switch." };
  }
  if (state.paper.status === "running") return { ok: false, reason: "Stop the PAPER session before requesting an account switch." };
  return { ok: true, reason: "" };
}

function safetyChecks() {
  return [
    { title: "AXIOM is idle", pass: state.paper.status !== "running", detail: state.paper.status === "running" ? "A PAPER session is running." : "No run or order operation is in progress." },
    { title: "No LIVE order or close in flight", pass: true, detail: "No live order, close, or protection change is awaiting a broker response." },
    { title: "LIVE recovery is resolved", pass: true, detail: "One PAPER recovery item remains. It stays attributed to PAPER and does not block this switch." },
    { title: "Terminal is reachable", pass: state.connection === "connected" && !!state.mt5 && state.mt5.available, detail: state.connection === "connected" && state.mt5 && state.mt5.available ? "MT5 answered; last read " + state.lastReadAt + "." : "No usable terminal read." },
  ];
}

function canSaveSelectionPreview() {
  if (!state.previewId) return false;
  return state.previewId !== state.selectedId;
}

/* --------------------------------------------------------------------------
   Audit helpers
   -------------------------------------------------------------------------- */
function addEvent(event) {
  state.seq += 1;
  const entry = {
    id: "e-live-" + state.seq,
    group: "today",
    time: clockNow(),
    section: event.section || "System",
    tone: event.tone || "neutral",
    title: event.title,
    detail: event.detail || "",
    account: event.account || (state.mt5 && state.mt5.available ? state.mt5.mask : "—"),
    source: event.source || "AXIOM workstation",
    tag: event.tag || "",
  };
  state.events.unshift(entry);
  return entry;
}

function eventGroupLabel(group) {
  if (group === "today") return "Today · " + TODAY_LABEL;
  if (group === "yesterday") return "Yesterday · " + YESTERDAY_LABEL;
  if (group === "nov18") return "18 Nov 2026";
  if (group === "nov12") return "12 Nov 2026";
  return group;
}

/* --------------------------------------------------------------------------
   Counts used by several pages
   -------------------------------------------------------------------------- */
function marketCounts() {
  const counts = { live: 0, stale: 0, missing: 0, unmapped: 0, mapped: 0, total: state.symbols.length };
  state.symbols.forEach(function (s) {
    if (s.status === "Live") counts.live += 1;
    if (s.status === "Stale") counts.stale += 1;
    if (s.status === "Missing") counts.missing += 1;
    if (s.status === "Unmapped") counts.unmapped += 1;
    if (s.axiom) counts.mapped += 1;
  });
  return counts;
}

function activityFiltered() {
  const q = state.activityQuery.trim().toLowerCase();
  return state.events.filter(function (e) {
    if (state.activityFilter !== "all" && e.section !== state.activityFilter) return false;
    if (!q) return true;
    return (e.title + " " + e.detail + " " + e.section + " " + e.account + " " + e.source).toLowerCase().indexOf(q) >= 0;
  });
}

function symbolsFiltered() {
  const q = state.symbolQuery.trim().toLowerCase();
  return state.symbols.filter(function (s) {
    if (state.symbolFilter !== "all" && s.status.toLowerCase() !== state.symbolFilter) return false;
    if (!q) return true;
    return (s.broker + " " + s.axiom + " " + s.status).toLowerCase().indexOf(q) >= 0;
  });
}

function ordersFiltered(list) {
  const q = state.orderQuery.trim().toLowerCase();
  if (!q) return list;
  return list.filter(function (o) {
    return (o.symbol + " " + o.side + " " + o.status).toLowerCase().indexOf(q) >= 0;
  });
}

function preserveFocusKey() {
  const el = document.activeElement;
  if (!el || !el.dataset) return null;
  return el.dataset.focusKey || null;
}
