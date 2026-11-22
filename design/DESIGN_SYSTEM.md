# AXIOM workstation design system

**Status:** implemented in `design/` as a static, clickable prototype. This
document is the reference for anyone extending the prototype or porting it into
the Python workstation.

The workstation is for an experienced retail forex operator running MetaTrader
5. It is an operational surface, not a marketing page. Its first job is to say
what AXIOM knows, what it does not know, and what it is safe to do next.

---

## 1. Product rules

These rules outrank visual preference. If a change breaks one, the change is
wrong.

1. **Describe state; never infer it.** A login request is not a login. A
   readback is the only evidence that the active MT5 account changed.
2. **Keep the four account verdicts.** Account & terminal has exactly four:
   *Accounts match*, *Account mismatch*, *Unable to verify account*,
   *Disconnected*. Distinct causes (`mt5_account_mismatch`,
   `mt5_server_mismatch`) are carried by the explanation, differing field, and
   reason code — not by inventing a fifth verdict.
3. **Never claim what was not read.** If MT5 did not return a usable identity,
   show *Identity not read*, not the previous account and not the requested one.
   A failed switch never says “MT5 stayed on the old account”.
4. **Blocking is a state, not an error banner.** Every blocked action is still
   visible, still labelled, and carries the reason and the page that can fix it.
5. **No secrets, ever.** Passwords are opt-in, one-time, never saved, never
   logged, never redisplayed, never placed in the audit record. Full logins,
   tokens, and credentials never appear in the UI, a screenshot, or an event.
6. **No false readiness.** The dashboard may not look ready while an account,
   mode, strategy, risk, market-data, recovery, or in-flight check is unresolved.
7. **No simulated success.** Prototype states are labelled *Preview* / *Prototype*
   and never imply an order was sent, filled, settled, or cancelled.
8. **One safe next action per problem.** Prefer a specific verb and a destination
   over a generic “Retry”.
9. **Text carries meaning.** Colour is redundant with words and icons. No
   icon-only control where the icon could be ambiguous.
10. **Charts only for a decision.** No sparklines, gauges, or decorative metrics
    that do not change an operator action.

---

## 2. Information architecture

Persistent shell on every route:

- **Left sidebar, 248 px:** brand, workspace context (*Local*, *Illustrative*),
  nine routes, unresolved-activity count, compact connection summary, prototype
  disclosure.
- **Top bar, 62 px:** five persistent facts — overall connection, MT5 terminal,
  active MT5 identity (masked), trading mode, LIVE state — plus the Prototype
  preview control.
- **Main column:** one `h1` per route, a lede, source chips, then the page.

Routes, in sidebar order:

1. Overview
2. Account & terminal
3. Market data
4. Strategy
5. Risk
6. Orders & positions
7. Live controls
8. Activity & recovery
9. Settings

The core task path is not a route: mismatch → inspect identities → request a
switch → verify MT5 readback → verified success or safe failure/ambiguity.
Everything else is reachable from the same shell without losing that context.

### Top-bar facts

| Fact | Source | Examples |
| --- | --- | --- |
| Connection | `accountStatus()` | Verified · Mismatch · Read failed · No selection · Offline · Reading… |
| MT5 terminal | terminal process/read | Connected / Disconnected / Connected · read failed |
| Active in MT5 | terminal readback only | `35••••659` DEMO, or *Identity not read* |
| Trading mode | AXIOM session | PAPER / LIVE |
| LIVE | readiness + mode | Blocked / Mode unconfirmed / Not armed / Armed and ready |

The connection chip is the aggregate; the MT5 pod is the process and last read.
They intentionally differ: a mismatch is *Connection: Mismatch* with *MT5:
Connected*.

---

## 3. Colour

Semantic tokens live in `assets/tokens.css`; components never use raw hex.

| Token | Value | Meaning |
| --- | --- | --- |
| `--bg` | `#f5f7f9` | Workspace page |
| `--surface` | `#ffffff` | Cards, dialogs, tables |
| `--surface-subtle` | `#fbfcfd` | Drawer/table heads |
| `--surface-sunken` | `#edf1f5` | Disabled and inset surfaces |
| `--ink` | `#122334` | Primary text |
| `--ink-secondary` | `#3c5063` | Body, values |
| `--ink-muted` | `#5a6c7e` | Labels, hints |
| `--ink-faint` | `#6b7c8d` | Decorative/disabled only |
| `--brand` | `#0b1928` | Sidebar, primary buttons |
| `--teal-700` | `#0a6e62` | Verified / healthy |
| `--amber-700` | `#8a4d00` | Pending / warning / action required |
| `--red-700` | `#b42318` | Blocking error, urgent risk |
| `--blue-700` | `#1d4e89` | Informational notes only |
| `--line` | `#e1e7ed` | Default border |
| `--line-strong` | `#cdd6e0` | Control border |

Rules:

- Teal is **evidence**, not decoration. Never use it for a merely selected item.
- Amber is unresolved or “needs you”. It is not an error.
- Red is reserved for a blocking condition or urgent risk (LIVE blocked,
  dangerous arm action, failed switch). A mismatch summary uses amber; the LIVE
  pod uses red because live orders are blocked.
- The deep-navy sidebar is the only large dark plane. Do not reintroduce a dark
  page theme.
- Tone sets (`tone--ok`, `--warn`, `--danger`, `--neutral`) supply
  `--tone`, `--tone-bg`, `--tone-border`; use them instead of one-off colours.

Contrast is WCAG 2.2 AA at minimum; the checked pairs are documented at the top
of `tokens.css` (body 15.9:1, secondary 8.6:1, muted 5.3:1, teal 6.1:1, amber
6.0:1, red 5.7:1). `ink-faint` is not body copy.

---

## 4. Typography

System UI stack: `Inter var`, `Inter`, `-apple-system`, `Segoe UI`, Roboto,
Helvetica, Arial. Mono: `JetBrains Mono`, `ui-monospace`, Cascadia, Menlo,
Consolas. Nothing is fetched; the prototype renders offline.

| Role | Size / line / weight | Token |
| --- | --- | --- |
| Page title, hero verdict | 26 / 1.2 / 600, −0.025em | `--fs-26` |
| Compact/mobile title | 21 / 1.2 / 600 | `--fs-21` |
| Drawer/dialog title | 18–21 / 1.2–1.35 / 600 | `--fs-18` |
| Section title | 16 / 1.35 / 600 | `--fs-16` |
| Card title | 15 / 1.35 / 600 | `--fs-15` |
| Body | 14 / 1.5 / 400 | `--fs-14` |
| Dense body, table | 13 / 1.5 / 400 | `--fs-13` |
| Secondary, buttons, badges | 12 / 1.4–1.5 / 500–600 | `--fs-12` |
| Hints, meta | 11 / 1.5 / 400 | `--fs-11` |
| Labels, eyebrow | 9.5–10 / 1.3 / 700, +0.1em uppercase | `--fs-10` |

- Exactly one `h1` per route. Dialog titles are `h2`; cards use `h2`/`h3` in
  order, never as styling shortcuts.
- Numeric columns use tabular figures and the mono stack for logins, times,
  prices, and codes.
- Labels are uppercase tracking-wide; prose is sentence case.
- Do not justify text. Keep measure ≤ 78ch for explanatory copy.

---

## 5. Space, shape, layout

- Spacing scale: 4, 8, 12, 16, 20, 24, 32, 40, 48, 64 px (`--s-1`…`--s-10`).
- Radii: 4 (inputs/small), 6 (buttons), 8 (cards), 12 (dialogs), pill (badges).
- Shadows: `--shadow-1` resting, `--shadow-2` raised, `--shadow-pop` overlays.
  Cards use `1px solid var(--line)` + `--shadow-1`; do not stack heavy shadows.
- Frame: sidebar 248 px, top bar 62 px, content max 1440 px, main padding
  26/32 px at desktop, 16/14 px at mobile.
- Page grid: 12-column mental model; visual groups use 2 or 3 equal cards, never
  a card that changes width between routes without a reason.

Breakpoints (max-width, top to bottom):

| Width | Behaviour |
| --- | --- |
| 1320 | Pod padding/minimums tighten |
| 1180 | Top bar becomes a 2×2 pod grid with the connection chip in row one |
| 1080 | Sidebar becomes an off-canvas drawer with a Menu button; main is single column |
| 900 | Hero facts tighten; error-panel foot stacks |
| 760 | Page head, hero, and card grids stack; tables stay in horizontal scrollers |
| 520 | Mobile type (21 px title), full-width controls |

At all widths, the five top-bar facts remain visible. Long Windows paths break
at directory separators (`<wbr>` after `\`), never mid-filename.

---

## 6. Icon style

- 24×24 viewBox, stroke 1.7, round caps/joins, `currentColor`, no fills by
  default. 12–18 px rendered sizes.
- One family: geometric outline (shield, terminal, chart, layers, list, clock,
  database, map, alert triangle, ban, lock, key, refresh, flask, menu, x).
- Icons are always paired with visible text on controls. Icon-only is reserved
  for the dialog close `×`, which has an accessible name, and for decorative
  glyphs inside labelled regions.
- Meaning is not carried by colour or icon alone: badge text, explanation, and
  table column all state the same fact.

---

## 7. Components

### Shell
Sidebar: navy plane, brand with mark, context rows, nav with 17 px icons, active
item has a lighter navy fill and a teal left marker. Footer carries connection,
masked identity, mode, LIVE, and the prototype disclosure.

Top bar: sticky, white, 1 px bottom border. Pods are links to their pages; each
has a 9.5 px uppercase label, a value row, and an 11 px sub-line. The connection
chip uses the same label/value rhythm and is not interactive. Protect every pod
with `min-width: 0`, ellipsis, and a `title` mirror.

### Page head
`h1` + one-sentence lede + source chips + right-aligned actions. The heading
answers “what page”; the lede answers “what question”; chips answer “where did
this come from”; actions are the next verbs. One primary action max.

### Verdict hero
A tinted, bordered summary block with icon, verdict `h2`, badge, one-sentence
cause, four facts, and a side column of actions + a caveat. Tone follows the
verdict. The hero is a summary, not a duplicate of the structured error panel.

### Badges
Text + optional icon, pill, 11–12 px. Families: mode (`PAPER`, `LIVE`), account
type (`DEMO`, `REAL`), verification (`VERIFIED`, `UNVERIFIED`, `CONNECTED`,
`BLOCKED`), action (`ACTION REQUIRED`, `NOT ADMITTED`, `NEEDS VERIFICATION`),
session/saved sources (`Saved`, `Session only`, `Read from MT5`). Badges never
replace a sentence. A badge's colour must match its tone token.

### Structured error panel
Used instead of a generic error banner. Contract:

1. short title (`Account mismatch`, `Unable to verify account`, `Disconnected`);
2. plain-language cause;
3. expected AXIOM identity;
4. active MT5 identity only when a read succeeded;
5. the specific differing field(s);
6. last verification time and whether it failed;
7. exactly one safe next action, plus a reason code tag for support
   (`mt5_account_mismatch`, `mt5_server_mismatch`, `mt5_terminal_not_connected`).

Never put a raw backend exception or stack in this panel.

### Identity cards
Two equal cards: **Active in MT5** (source: MT5 terminal) and **Selected in
AXIOM** (source: AXIOM account selection). Each shows masked login (large mono
with spaced dots), exact server, mode, currency with source status, and a
verified/last-used time. The footer states what the card is *not*: “Saved in
AXIOM. MT5 has not changed.” or “Source: MT5 terminal · 14:32:08”. A card never
shows a value it did not read; unknown is *Not read*, *None selected*, or `—`.

### Comparison table
Fields: login, server, account mode, currency. Result badges: `MATCH`, `DIFFERS`
(amber row), `UNKNOWN`. Caption is available to screen readers. Footer states
what a match means (“a comparison, not a verified readback”) and what a mismatch
means. At narrow widths the table scrolls horizontally; it never collapses into
ambiguous stacked labels.

### Account selector
Searchable list of configured AXIOM accounts. Selecting a row only updates the
preview; a prominent note says *Selection preview is session-only* and *does not
claim that MT5 has changed*. Active/selected markers are text badges (`AXIOM`,
`Active in MT5`), not colour alone. Hidden search when no accounts exist.
Primary action remains **Switch MT5 to this account**, never “Connect”.

### Confirmation sheet
The consequential step. Sections: warning that the terminal will change; current
and requested identities side by side; “What happens next” four numbered stages;
safety checks; optional one-time password (unchecked by default, says that blank
uses saved terminal credentials, typed values are never saved/logged); footer
with the evidence rule and **Request account switch**. Cancel is always present.
Escape/scrim closes only before the request starts.

### Blocking progress
No cancel, no dismissal, no background mutation. A “Do not close” badge, four
stages (idle/recovery, login request, readback, comparison), and a footer that
states what happens on failure. The active stage has a spinner; completed stages
a check; future stages a number. The dialog announces stage changes through the
live region.

### Tables
Compact 13 px rows, 44–48 px tall, sticky header inside a scroller, numeric
columns right-aligned, source chips in the final column, `caption` for screen
readers. Row status is a badge with text; flagged rows get a 3 px left marker and
a tint, not red text. Actions are text links with specific verbs (“Read tick
again”, “Review mapping”, “View readback record”); read-only actions say what
they read and that they cannot send an order.

### Notices and callouts
Four tones: info (blue), ok (teal), warn (amber), danger (red). A notice has a
title, sentence, optional actions, and can be dismissible only when ephemeral.
Persistent conditions belong in the structured panel or hero, not a toast.

### Recovery cards
Show the unresolved object in plain language, the account/scope/time, and the
supported actions. A disabled reconciliation action carries a visible note that
says why it is unavailable and what it would read. “Reconcile from MT5” is never
presented as a way to retry an order.

### Drawer
Right-side 390 px panel for prototype state inspection. Header “Preview states”,
explicit **Close**, current state summary, account scenarios, switch outcome
radios, LIVE presets, loading-state trigger, restart/reset. It scrolls inside
the viewport; the page behind is dimmed, not interactive. It is a prototype
tool, not product UI.

### Save bar
Settings-only. Hidden until dirty; sticky at the bottom; says *Unsaved changes*,
what file saving writes (`mt5_settings.local.json`), and that MT5 is not changed.
Actions **Revert** and **Save changes**. Saving announces through the live region
and never contains secrets.

---

## 8. Interaction rules

### Connect vs Switch

| Action | Label | What it does | What it cannot do |
| --- | --- | --- | --- |
| Connect | **Connect & verify** | Reads the account already active in MT5 and compares it with AXIOM’s selection | Change the account, send an order |
| Read again | **Read MT5 again** / **Read broker state** | Repeats the read | Change the account |
| Switch | **Switch MT5 to this account** | Asks MT5 to log in to the selected account, then reads it back | Claim success before readback |

If accounts already match, Switch and Connect are disabled with a visible reason
(“AXIOM already selects the account active in MT5”). A mismatch’s primary action
is Switch; Connect remains available as the non-mutating alternative.

### Switch state machine

```
mismatch
  └─ Switch MT5 to this account
       └─ confirmation (Cancel / Request account switch)
            └─ blocking progress
                 ├─ verified success → readback + new active identity + mode confirmation required
                 ├─ failure → attempted/failed; active identity unknown; live blocked; verify in MT5
                 └─ ambiguity → attempted/ambiguous; no chosen identity; live blocked; read again
```

- Stages: (1) AXIOM idle + recovery resolved, (2) MT5 login request, (3) readback,
  (4) confirm login/server/mode/identity.
- Success changes *Active in MT5* and the AXIOM selection only from the readback,
  invalidates trading-mode confirmation, disarms LIVE, and writes both request and
  readback to the audit.
- Failure/ambiguity preserve settings, run state, and recovery records; never
  assert the prior account; show MT5 identity only if the read succeeded; keep
  live controls blocked; offer **Review account details** / **Return to overview**
  / **Read MT5 again** as appropriate.
- Ambiguity offers no new switch until a consistent read succeeds.

### Mode confirmation
A fresh PAPER/LIVE confirmation is required after an account change or re-read.
The dialog preselects the current mode, requires the LIVE acknowledgement
checkbox before confirming LIVE, and states that confirmation is session-only and
does not arm LIVE. The primary label is **Confirm mode**; cancel is available.
LIVE remains blocked until strategy, risk, market data, mode, and recovery checks
pass and the operator reviews the arm sheet.

### LIVE controls
Authorization, account binding, MT5 account, trading mode, and readiness are
visible before **Review & arm**. The arm review is explicit; starting PAPER is
separate. Start is not offered in the prototype; the installed product starts
evaluation and has no live authorization in this build. Disarm does not cancel
broker orders or close positions.

### Keyboard and focus
- Skip link to `#main`; visible focus ring (2 px teal + 4 px halo).
- All controls reachable and operable by keyboard; tabs support Arrow/Home/End.
- Overlays trap focus, restore it to the opener, and make the background inert.
- Escape closes non-blocking dialogs/drawer; blocking progress refuses Escape
  and announces why.
- Menus/nav set `aria-current`; filters are labelled groups; tables have captions.
- `prefers-reduced-motion` removes transitions and animations.

### Disabled controls
A disabled control stays in the tab order visually but announces its reason on
click through the live region and marks `aria-disabled="true"`. The reason is
also printed directly beneath the control or card. Never a bare disabled button.

---

## 9. Content contract

**Voice:** direct, calm, specific. Short sentences. No exclamation marks, no
marketing, no anthropomorphism, no promises about returns.

**Required distinctions:**

- *Read* vs *selected* vs *requested* vs *verified*.
- *Not read* vs *none selected* vs *read failed*.
- *Pending* vs *unresolved* vs *settled*.
- *Saved setting* vs *session value* vs *terminal fact*.
- *Attempted* vs *succeeded* vs *ambiguous*.

**Masks:** `35••••659` (spaced dots in large type). Never print a full login,
account number, ticket, token, password, or server credential. Reason codes are
allowed and useful; raw exceptions are not.

**Error copy pattern:**

> **Short title.** Plain cause. Expected: X. Active: Y (only if read). Differing
> field: Z. Last verified: time. One safe action.

**No:** “Something went wrong”, “Oops”, “Please try again”, “Success!” before
evidence, “Your account has been switched” without readback, “No positions” when
the read failed, “All good” while a check is unresolved.

---

## 10. Accessibility

- WCAG 2.2 AA target; contrast checked in the QA harness (0 failures at 1440).
- Text + icon + colour for every state; no colour-only meaning.
- Minimum target 24×24 px for standalone controls; dense table actions use
  inline links with 24 px hit height and surrounding spacing.
- Live regions announce reads, saves, mode confirmation, switch stages, and
  blocked-action reasons. Progress is `aria-busy` and labelled.
- Drawer/dialog: `role="dialog"`, `aria-modal`, labelled title, focus trap,
  inert background. Blocking progress has no close control.
- Tables: `caption`, `scope="col"`, no layout tables. Long content wraps or
  scrolls; the page itself never scrolls horizontally.
- Forms: every input has a label; hints are tied with `aria-describedby`; errors
  identify the field and the fix.
- `prefers-reduced-motion` honoured; no autoplay or flashing.
- 200% zoom: the shell stacks without losing the five top-bar facts (the pod
  grid wraps at 1180, tables scroll, path text breaks at separators).

---

## 11. Page specifications

### Overview
Answer: can AXIOM trade, and what is stopping it? Hero verdict with the failing
checks named, four facts, and two actions; then cards for account identity,
terminal connection, mode/LIVE, market data, strategy, risk, orders, recovery;
then recent activity. It must not show a green “ready” card while any check is
unresolved.

### Account & terminal
Answer: which account is active, which is selected, do they agree, and how do I
change it safely? Verdict hero, structured error panel, identity comparison,
field table, selector/preview, saved selection summary, terminal facts, recent
account events. Primary **Switch MT5 to this account**; secondary **Connect &
verify** when a non-mutating check is possible.

### Market data
Answer: what did the MT5 catalogue return, what maps where, and what is stale?
Source/last update/coverage/attention metrics, banner for stale/missing, filter
chips, searchable symbol table with per-symbol read/mapping actions. Never
substitute a similar symbol; never hide stale/missing rows.

### Strategy
Answer: is the selected strategy admitted for live execution, and why not?
Admission verdict, evidence package/version, five checks with pass/fail and
reasons, readiness blockers, validation action disabled with reason. Strategy
status is separate from account status.

### Risk
Answer: are the limits safe for this account? Account currency/leverage/margin
mode with source labels, declared limits, validation table, plain-language
summary, “no value is inferred” note. When the active MT5 account differs from
the selection, say so before the values.

### Orders & positions
Answer: what does the broker/engine report, and what is unresolved? Persistent
account-context notice when the read is from a different account or a saved view;
unresolved-outcome banner; counts; tabs for positions/pending/unresolved;
searchable table with account and source. Never mark an unknown outcome settled.

### Live controls
Answer: may LIVE be armed, and what is missing? PAPER and LIVE cards with
authorization, binding, MT5 account, mode, and state; readiness table with pass/
fail, detail, and fix route; mode-confirmation prompt when needed; arm review
disabled with reason. Start is documented as not offered by the prototype.

### Activity & recovery
Answer: what happened, in order, and what can be recovered? Recovery/saved-state
cards with supported actions and read-only explanations; searchable chronological
timeline grouped by date; filters by section; masked account and source on every
event. No retry that could send an order.

### Settings
Answer: what is saved, what is session-only, and what is terminal fact? Banner
distinguishing saved settings from session values; terminal path/timeouts/symbol
suffix; account identity (selected vs active); local storage paths; session-only
values; reset area disabled with explanation; save bar only when dirty. No
password field and no secret display.

---

## 12. State coverage

| State | Account verdict | Top-bar connection | LIVE |
| --- | --- | --- | --- |
| Default / login mismatch | Account mismatch | Mismatch | Blocked — account mismatch |
| Server mismatch | Account mismatch (server cause) | Mismatch | Blocked — account mismatch |
| Accounts match | Accounts match | Verified | Blocked by strategy/risk/data, or Not armed |
| Read failed | Unable to verify account | Read failed | Blocked — account unverified |
| No configured accounts | Unable to verify account (no selection) | No selection | Blocked — no AXIOM selection |
| Terminal closed | Disconnected | Offline | Blocked — terminal disconnected |
| Mode unconfirmed | Accounts match | Verified | Mode unconfirmed |
| Switch in progress | prior state, blocking dialog | previous state | Blocked until readback |
| Switch success | Accounts match | Verified | Mode unconfirmed until confirmation |
| Switch failed | Unable to verify account | Read failed | Blocked; verify in MT5 |
| Switch ambiguous | Unable to verify account | Read failed | Blocked; read again |
| Loading | loading page | Reading… | previous (safe) state |

Empty, loading, success, warning, error, disconnected, and ambiguous result are
all reachable in the prototype through the Prototype drawer or the core path.

---

## 13. Prototype boundaries

- All account, order, market, strategy, risk, and audit data is illustrative.
  The footer on every page says so; the drawer repeats it.
- There is no MT5 connection, no backend, no network, no credential storage, and
  no order-sending path. Start is not offered; Arm is a review, not an execution.
- Preview presets deliberately create otherwise-unreachable states (armed,
  disarmed, ambiguous, failure) so the interface can be inspected. They are
  labelled **Preview** and reset with the drawer.
- The prototype is the visual and interaction contract, not the runtime. Real
  integration must supply readbacks from the existing adapter and preserve the
  copy/state rules above.
