# Workstation prototype — implementation and handoff

The current workstation design is the light, clickable prototype in `design/`.
It is a static build: open `design/index.html` directly, with no server, build
step, package manager, or network access.

- Design rules: [`design/DESIGN_SYSTEM.md`](../design/DESIGN_SYSTEM.md)
- Verification tools: [`design/tools/README.md`](../design/tools/README.md)
- Rejected dark direction (kept for history): [`UI_WORKSTATION_REDESIGN.md`](UI_WORKSTATION_REDESIGN.md)

## What is in the prototype

| File | Responsibility |
| --- | --- |
| `design/index.html` | Shell hosts, skip link, live region, deferred script order |
| `design/assets/tokens.css` | Colour/type/space/shape primitives, semantic tokens, reset, utilities, reduced motion |
| `design/assets/components.css` | Buttons, badges, cards, hero, error panel, identity cards, tables, dialogs, drawer, stages |
| `design/assets/pages.css` | App frame, sidebar, top bar/pods, per-page layout, responsive rules |
| `design/assets/data.js` | Icons, formatting, simulated clock, accounts, orders, strategy/risk/market data, scenarios, state, derived readback/status/readiness |
| `design/assets/ui.js` | Primitives, sidebar/top bar, shared hero, identity cards, tables, recovery cards, path wrapping |
| `design/assets/pages.js` | Nine route renderers, structured error panel, selector, timeline |
| `design/assets/dialogs.js` | Switch/connect/mode/paper/arm/disarm/readback/evidence dialogs, drawer |
| `design/assets/app.js` | Hash routing, render loop, focus management, switch/connect state machine, settings, preview drawer |

## Demo path (core requirement)

1. Open `index.html`. The default state is an **account mismatch**: MT5 has
   `35••••659`, AXIOM has selected `35••••118`, LIVE is blocked.
2. Open **Account & terminal**. Inspect the verdict, structured panel, both
   identity cards, and the field comparison (login differs; server/mode/currency
   match).
3. Use the selector to preview another AXIOM account. Note that the preview does
   not claim MT5 changed.
4. Select `35••••659` (IC Markets Demo 02) and press **Switch MT5 to this account**.
   Review the confirmation sheet, the four stages, and the safety checks.
5. Press **Request account switch**. The blocking progress cannot be dismissed.
6. On success, the readback is shown as the source of truth, the active identity
   updates, and a fresh mode confirmation is required.
7. Reopen the drawer (top-bar **Prototype**, or `?`) and set **Switch readback
   result** to *Login rejected* or *Readback inconsistent*. Repeat the switch to
   see the failed and ambiguous results. Neither claims a new or previous
   account; both keep LIVE blocked and preserve settings/run/recovery state.
8. Open **Activity & recovery**; both the request and the result are in the
   chronological record, with masked identifiers.
9. Use **Open LIVE controls** to see that authorization, account binding, mode,
   readiness, and blockers all precede **Review & arm**. **Start** is not offered
   by this prototype.

## Preview states

The Prototype drawer exposes states that cannot occur simultaneously in the
default walkthrough:

- Account & connection: login mismatch, server mismatch, verified match, read
  failure, disconnected, no configured accounts.
- Switch readback result: verified success, login rejected, inconsistent reads.
- LIVE indicator: blocked, mode unconfirmed, disarmed (all checks pass), armed.
- Loading state: the blocking read used by **Read MT5 again**.
- Restart walkthrough / reset.

Preview states are labelled **Preview** or **Prototype** and reset the
walkthrough. They are not product behaviour.

## State and evidence rules baked into the code

- `accountStatus()` has four verdicts; `accountStatusInfo()` supplies the cause,
  differing field, reason code, and explanation. The active identity is read
  from `state.mt5` only; no value is fabricated for a failed read.
- `finishSwitch()` updates `state.mt5`/`selectedId` from the requested identity
  only in the success branch. Failure writes an unavailable identity and a
  `lastSwitch` record; ambiguity writes no chosen identity. All three append
  audit events.
- `liveStateInfo()` blocks on account mismatch/unverified/disconnected, then
  mode confirmation, then readiness checks. Top-bar reasons use negative
  `blocked` phrases, not the positive readiness labels.
- `readinessChecks()` names each requirement, result, detail, and fix route.
  Orders/positions expose an account-context notice when the rows come from the
  active MT5 account or a saved view.
- No password value is stored. The one-time field is opt-in, cleared on re-render,
  and the copy states the saved-terminal-credentials path when blank.
- All identifiers in the prototype are illustrative and masked; the footer on
  every page states that no terminal is connected and no order can be sent.

## Verification evidence

The harness in `design/tools/` was run against this build at 1440×900:

- `node smoke.js` → **FAILURES: none**.
- `node audit.js` → **0 page errors, 0 horizontal overflow, 0 duplicate IDs,
  0 unlabelled controls, 0 unnamed buttons/links, 0 contrast failures**; one
  `h1` per route; every table inside a horizontal scroller. The top-bar pods fit
  without internal overflow at 1440 and 1024; below 1180 they wrap to a 2×2 grid
  with the connection chip in row one.
- Screenshots reviewed: all nine routes at 1440 and 390, all account states,
  switch confirm/password/progress/success/failure/ambiguity, connect result,
  mode confirmation, drawer, settings dirty/saved, and 900/880/768 widths.

These are design QA results, not a security audit and not a test of the Python
workstation.

## Porting into the Python workstation

The prototype is the visual/interaction contract. The existing WSGI workstation
(`axiom_forex/workstation/`) remains the runtime. When wiring it:

1. Keep the shell: nine-item sidebar, five top-bar facts, one `h1` per route.
2. Replace the illustrative `state` in `data.js` with the workstation's actual
   session/readback model. Never synthesize an identity for a failed read.
3. Preserve the action split: **Connect & verify** reads; **Switch MT5 to this
   account** requests a login and must not report success before the readback.
4. Keep the four-stage blocking progress and the failed/ambiguous outcomes. A
   backend refusal of the form `Could not connect: mt5_account_mismatch` should
   render through the structured panel with the cause, expected/active identity,
   differing field, last verification, and one safe action — not a raw string.
5. Keep the reason-code contract (`mt5_account_mismatch`,
   `mt5_server_mismatch`, `mt5_terminal_not_connected`) distinct, but do not make
   the code the user-facing title.
6. Preserve the audit rules: request and result are separate events; identifiers
   masked; passwords never logged; failed/ambiguous switches preserve settings,
   run state, and recovery records.
7. Keep **Start** out of the prototype copy unless the runtime actually offers
   it. The current installed product starts evaluation and has no live
   authorization in this build.

## Known limits

- Illustrative data only; no live terminal, broker, order, or credential path.
- The prototype is static; it does not persist settings or state across reloads.
- No backend integration, authentication, or OS credential-vault access.
- The screenshot audit is a structural/contrast check, not an axe or screen
  reader audit. Manual keyboard and screen-reader review is still required before
  release.
- The headless Chromium in this sandbox has a backdrop-filter compositing bug;
  the scrim intentionally uses a flat dim rather than a blur so screenshots and
  real rendering match.
