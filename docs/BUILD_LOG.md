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
/home/user/venv/bin/python -m pytest -q -> 215 passed
/home/user/venv/bin/python -m compileall -q axiom_forex tests -> passed
git diff --check -> passed
```

The FakeMT5 default now has no timestamp-basis attribute. Tests explicitly opt
into synthetic UTC evidence when that is what the fixture represents; they also
model server offsets of UTC+2 and UTC+3, stale ticks, and offset changes. The
actual wrapper rejects unlabelled live ticks. Daily risk refuses unverified or
unmatched deal history rather than treating it as zero loss; recovery remains
UNRESOLVED rather than claiming no fill. The importer uses the documented UTC
`copy_rates_range` and `copy_ticks_range` behavior and does not shift those UTC
requests or returned timestamps by a fake broker server offset. CLI `check-clock`
prints the production limitation without attaching to MT5. This is a fail-closed
design, not a measured production offset; live quote-dependent execution remains
blocked until the production timestamp basis is established safely.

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
