# Read-only XAUUSD historical import

AXIOM can export history from the **already-connected** MetaTrader 5 observation
session. Open **History import** in the local workstation, enter an ISO-8601 UTC
start and an exclusive UTC end, both aligned to a whole minute, and submit the
form. For example:

```text
start = 2026-03-01T12:00:00Z
end   = 2026-03-01T13:00:00Z
```

The range is half-open: `[start, end)`. MT5's copy APIs may include their
`date_to` boundary; AXIOM filters that boundary so adjacent reads and the final
export do not duplicate or add a row outside the requested range.

## Safety and provenance

- The import requires an existing connected observation session. It never calls
  `connect()`, `disconnect()`, `MT5.login()`, or an account-switch operation.
- It does not change terminal settings, select a Market Watch symbol, or send,
  modify, or close an order. It does not authorize, arm, or start LIVE.
- The broker symbol must be exactly `XAUUSD`. Aliases, fuzzy matches, and
  suffixed names are not accepted as substitutes.
- The manifest records broker company/server, a masked account fingerprint,
  terminal name/build/PID, wrapper version, and exact symbol metadata. It does
  not contain the raw account login or terminal path.
- Bars are explicitly `BID_ONLY`; ticks retain separate `bid` and `ask` values.
  No two-sided OHLC bar is synthesized from MT5's single-price rate bars.

## Local files

Exports are written below `data/history/` next to the local settings file (or
under the process working directory when no settings path is available). This
directory is ignored by Git. Each import gets a new run directory; an existing
export is not overwritten.

```text
data/history/<run-id>/
  m1_bars.csv
  ticks.csv
  manifest.json
```

`m1_bars.csv` contains the returned M1 open/high/low/close values, volumes,
spread points, UTC timestamp, optional `time_msc`, and `BID_ONLY` provenance.
`ticks.csv` contains ordered bid/ask ticks, optional last/volume/flags, UTC
timestamp, optional `time_msc`, and a local `sequence` number. `sequence` is only
an export ordering value, not a broker order or ticket identifier. If the source
does not provide milliseconds, the field is blank and the timestamp retains the
available precision; AXIOM does not invent precision.

## Coverage and incomplete data

The manifest distinguishes two kinds of absence:

- `M1_BAR_MISSING`: a whole-minute bar expected on the requested UTC grid was not
  returned. Consecutive missing minutes are compressed into precise half-open
  intervals.
- `NO_TICKS_RETURNED`: a requested minute had no returned tick. This is an
  observation about the response, **not** proof of a broker outage or a market
  calendar closure.

`COMPLETE` means every requested minute has both an M1 bar and at least one
returned tick. Otherwise the export is `PARTIAL`: available rows are still
written, but the manifest and History page list the exact gaps and the manual
export fallback. An API, timestamp-evidence, malformed-row, or identity-change
failure refuses the import instead of writing a look-alike dataset.

The importer reads M1 bars in one-day chunks and ticks in six-hour chunks. Strict
reading rejects malformed rows, inconsistent millisecond timestamps, duplicate
M1 timestamps, and out-of-window data rather than silently dropping them.

## Digests

`manifest.json` contains SHA-256 hashes of the exact bytes of `m1_bars.csv` and
`ticks.csv`, plus a combined dataset digest:

```text
dataset_sha256 = SHA256(ASCII(bars_sha256 + ":" + ticks_sha256))
```

Verify the files on the Windows workstation with PowerShell:

```powershell
Get-FileHash .\data\history\<run-id>\m1_bars.csv -Algorithm SHA256
Get-FileHash .\data\history\<run-id>\ticks.csv -Algorithm SHA256
```

The History page shows the same hashes and the local output directory. The
manifest's `manual_export` field always provides the fallback instructions.

## Manual-export fallback

If the import is partial or refused, use MetaTrader 5 itself to export exact
`XAUUSD` M1 bars and bid/ask ticks for the same `[start, end)` UTC range. Do not
change the account or terminal settings. Preserve `time_msc` where available and
compare row counts and UTC intervals with the manifest. Do not treat a manual
export as validated strategy evidence without reviewing its coverage and
provenance.

## Runtime limits

The attached Tradeify account and its actual XAUUSD history availability remain
**UNCONFIRMED** until an operator runs this flow on the intended Windows MT5
terminal with the official `MetaTrader5` package. Tests use `FakeMT5` only. No
real-terminal, real-account, profitability, or order-submission verification is
claimed. Starter strategy performance remains **UNVALIDATED**.

See `docs/LIVE_WORKSTATION.md` for the attach-only operating sequence and
`docs/STARTER_STRATEGY.md` for strategy limitations.
