# UI verification tools

Two Node scripts used to check the static workstation prototype. They are not
part of the shipped application and do not write into the repository.

## Setup

From this directory, with Node 20+:

```bash
npm install
```

`@sparticuz/chromium` supplies a headless Chromium build. On a minimal Linux
container it can need the NSS/NSPR symbols that are not installed; the sandbox
used for this review resolved them from a small stub directory and ran with
`LD_LIBRARY_PATH` pointing at it. On a normal desktop Chrome installation,
replace the launch block in `audit.js` with `channel: 'chrome'`.

## Smoke assertions (jsdom)

```bash
node smoke.js
```

Boots `../index.html` with the five scripts, shortens timers, and checks copy,
state transitions, focus/label rules, unique IDs, one `h1` per route, and the
switch success/failure/ambiguity paths. It prints `FAILURES: none` on success.

## Screenshot and structure audit (headless Chromium)

```bash
node audit.js
```

Writes screenshots and `audit.json` to `$AXIOM_SHOTS` or
`$TMPDIR/axiom-ui-shots`. At 1440×900 it visits all nine routes and the drawer,
switch confirmation/password/progress/success/failure/ambiguity, connect result,
mode confirmation, and every account state. For each route it records:

- horizontal overflow, duplicate IDs, unlabelled controls, unnamed buttons/links;
- the `h1` text, table scroll containers, top-bar pod widths and overflow;
- control heights below 32 px (reported for review, not automatically failed);
- computed text/background pairs and contrast ratios (fails below 4.5:1, or 3:1
  for large text), with the list of failures printed at the end;
- page errors and console errors.

The last run used for this prototype reported 0 page errors, 0 overflow, 0
duplicate IDs, 0 unlabelled/unnamed controls, 0 contrast failures, one `h1` per
route, and every table inside a horizontal scroller.

Screenshots are evidence only; they are not committed.
