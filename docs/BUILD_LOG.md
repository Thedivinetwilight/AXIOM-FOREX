# Build log

Work done against the build brief of 2026-12-22. Every command listed here was
actually run in the build sandbox (Linux, Python 3.11.2). Nothing in this log
was run against a real MetaTrader 5 terminal or a real broker.

## Baseline (commit 1dd4102, before any change)

```
/home/user/venv/bin/python -m pytest -q                                   -> 197 passed
COVERAGE_FILE=/tmp/cov_baseline /home/user/venv/bin/coverage run --source=axiom_forex -m pytest -q
COVERAGE_FILE=/tmp/cov_baseline /home/user/venv/bin/coverage report       -> TOTAL 76%
    adapter.py 75%, reconcile.py 71%, terminal.py 76%, m1_trend.py 81%
```

## WP1 current verification

```
/home/user/venv/bin/python -m pytest -q -> 224 passed
/home/user/venv/bin/python -m compileall -q axiom_forex tests -> passed
git diff --check -> passed
```

The FakeMT5 default has no timestamp-basis attribute. Tests explicitly opt into
synthetic UTC evidence where appropriate and model UTC+2/+3 server timestamps,
stale ticks and offset changes. `MT5Terminal.tick()` now uses
MetaQuotes-documented `copy_ticks_from` (INFO ticks), validates API availability,
UTC basis, timestamp order, future dates and five-minute age; adapter preflight
applies its configured stricter age limit. It never falls back to
`symbol_info_tick`.

Daily P&L day membership now uses persisted AXIOM `sent_at` UTC records. Each
filled ledger record is reconciled to exactly one history deal by persisted deal
ticket, order, magic, symbol and comment; unknown outcomes, unavailable or
ambiguous matches and missing P&L block entries. Deal timestamps are not used
for daily boundaries. This depends on write-ahead ledger coverage of all AXIOM
orders and does not assert compatibility with an untested broker. The history
importer continues to use MetaQuotes-documented UTC copy APIs without offsetting
their request bounds or results. `check-clock` does not attach; it explicitly
says the target broker was not checked. No Tradeify compatibility claim is made.

## Baseline findings

- The official `MetaTrader5` module labels `symbol_info_tick`, deal history and
  order history timestamps with no declared basis. Unknown values cannot be
  promoted to UTC or used for freshness, daily loss, or recovery.
- MetaQuotes documents the copy-tick and copy-rate APIs in UTC. The importer
  continues to use those documented UTC ranges and labels.
- Existing tests had `FakeMT5(timestamp_basis="UTC")` as an implicit default,
  masking the production mismatch; the fake now defaults to no declaration.
- `reconcile_positions()` re-parsed `MT5Position` objects as raw broker rows.
  This was noted during initial review but is outside the WP1 changes here.
