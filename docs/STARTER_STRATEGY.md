# AXIOM M1 Trend Starter

## Status and exact symbol

`AXIOM M1 Trend Starter` (`axiom_m1_trend_starter_v1`) is a technical starter,
not a validated or profitable strategy. Performance is **UNVALIDATED**.

The operator supplied **`XAUUSD`** as the exact MT5 Market Watch symbol. New
starter profiles use that non-secret selection as `broker_symbol`. AXIOM still
requires an exact `symbol_info` name match on the selected terminal. It does
not infer a suffix, substitute EUR/USD, or treat the repository's older
EURUSD.pro FakeMT5 fixture as a production gold specification.

## Attach and review broker facts

The starter does not ask the operator to copy broker contract terms into a
local JSON file. On the operator-initiated **LIVE attach** after Setup has
selected and confirmed an existing terminal, the worker reads only that exact
symbol's `symbol_info`. The read does not call `MT5.login`, select a symbol in
Market Watch, change an account, or submit an order.

The Strategy page displays the reported facts for review, including:

- canonical currency legs, description, digits and point size;
- contract size and minimum, step and maximum volume in lots;
- trade and filling modes, current spread snapshot, stop/freeze levels;
- available bid/ask and quote time, and swap fields when published.

The worker validates the pair, positive contract/price fields, volume rules,
filling mode, tradable status, stop metadata and any available quote snapshot.
A missing or invalid fact is a readiness blocker. The observation attach can
remain available for read-only inspection; the failure does not authorize,
arm, start, or send an order.

AXIOM builds its execution specification from those reported fields and keeps
a specification version for the reviewed contract snapshot. A later poll
re-reads the facts. If contract metadata changes after review, execution is
blocked with `strategy_broker_metadata_changed`; a new explicit attach review
is required. Swap and quote snapshots are not treated as immutable contract
terms.

MT5 does not reliably provide every instrument field used by other strategies.
This starter therefore leaves pip size and margin multiplier explicitly
unavailable in its broker-derived specification and does not use correlation
or trading-calendar metadata. It uses the broker's **point** size and
`stops_level` directly. No pip size, EUR/USD term, or gold contract value is
invented.

## Costs are not guaranteed facts

The review page labels the cost limitations instead of presenting invented
numbers:

| Cost item | Status | Operator review |
| --- | --- | --- |
| Commission | `NOT_RELIABLY_REPORTED` | Obtain the broker fee schedule; MT5 `symbol_info` does not provide a reliable future commission total. |
| Spread and slippage | `CURRENT_SPREAD_ONLY` | The spread is a current snapshot, not a future execution-cost guarantee. Include expected spread and slippage in the allowance. |
| Swap/rollover | `RATES_MAY_BE_AVAILABLE` | Reported swap fields are not a reliable forecast of future rollover charges. Review the broker schedule. |
| Gap risk | `NOT_PREDICTABLE` | Gaps and broker execution can exceed an estimated stop loss; no allowance guarantees a maximum loss. |

## Rules and assumptions

1. Read three consecutive, completed M1 **bid** bars from the selected MT5
   terminal. A current or incomplete bar is not used.
2. Strictly rising closes propose **BUY**; strictly falling closes propose
   **SELL**; flat or mixed closes propose nothing.
3. Evaluate at the current MT5 ask for BUY or bid for SELL, using the fixed
   `order_volume` in lots. AXIOM does not resize, round, or retry a rejected
   request for the same signal bar.
4. Every entry carries the operator-configured broker-side protective stop.
   MT5 must echo the stop on the open position before AXIOM continues. There
   is no take-profit rule and no automatic position closing.
5. Daily loss is scoped to this strategy's `magic` and symbol, using broker
   deals plus open-position P&L in the account currency, with a UTC day
   boundary. It is not an account-wide loss guarantee. Missing P&L evidence
   blocks new entries rather than being treated as zero.
6. The per-trade check uses broker-computed gross stop-loss plus the explicit
   `cost_allowance`. The allowance is an operator review input, not a guarantee
   against gaps or broker failure.
7. Broker timestamps use the existing MT5 UTC convention. The strategy does
   not assume a 24/5 trading calendar or validate historical profitability.

## Short setup flow: remaining operator choices

The browser does not change the account, server, credentials, protective-stop
choice, risk limits, or trading-mode declaration. Edit the non-secret
`mt5_settings.local.json` while AXIOM is stopped, then restart and attach
again. The profile still defaults to `OBSERVE_ONLY`.

| Field | Purpose | Where to find or choose the value | Default |
| --- | --- | --- | --- |
| `broker_symbol` | Identify the exact instrument without guessing a suffix | Exact name in MT5 Market Watch; select it in Setup/profile | `XAUUSD` operator selection |
| `protective_stops` | Provide the broker-side protective stop and check it against the broker minimum | Choose in your risk plan; use **points**, with the MT5 point size and `stops_level` for review | blank — required for `XAU/USD` |
| `order_volume` | Set fixed position size; AXIOM does not resize it | Your risk plan; enter explicitly in the local profile | blank — required |
| `max_loss_per_trade` | Block an order whose estimated loss exceeds your limit | Your risk plan; use the account currency shown by MT5 | blank — required |
| `max_daily_loss` | Stop this strategy at its daily loss trip | Your risk plan; use the account currency shown by MT5 | blank — required |
| `cost_allowance` | Plan for fees, spread, slippage and rollover | Broker fee schedule plus your own spread/slippage estimate; not a reliable MT5 fact | blank — required |
| `max_open_positions` | Limit this strategy's open-position count | Your risk plan; enter explicitly in the local profile | blank — required |
| `max_symbol_volume` | Limit aggregate lots for this symbol | Your risk plan; enter explicitly in the local profile | blank — required |
| `max_quote_age_seconds` | Require recent market data before evaluation | Your freshness rule; enter explicitly in the local profile | blank — required |
| `emergency_stop_enabled` | Enable the local emergency-stop/latch control | Explicit setup choice in the local profile | `false` — must be `true` to start |

The Strategy page repeats each remaining value, its purpose, and where to
find it. Broker-reported contract and volume facts are **not** manual setup
inputs. Missing values remain blockers; AXIOM does not choose safe-looking
risk limits or convert unavailable costs to zero.

For a demo execution test, the operator must separately approve
`mode=TRADING_ENABLED` in the local file after reviewing these values. That
mode change is not performed by the browser or during this work.

## Manual broker-demo validation

Use only your own MT5 **demo** terminal. AXIOM does not log in, switch accounts,
start MT5, or send an order during Setup.

1. Open the intended demo account and confirm Market Watch contains exactly
   `XAUUSD`. Start AXIOM, select the existing terminal in Setup, read and
   confirm its masked identity, then explicitly attach LIVE. Review the
   broker facts and cost labels on **Strategy**. Keep `mode` as
   `OBSERVE_ONLY` while reviewing.
2. Choose every remaining value in the table above, including a protective
   stop in points. After review, explicitly set `mode` to
   `TRADING_ENABLED` in the local file if you want to test execution. Restart
   AXIOM and attach again.
3. Open **LIVE readiness**. Authorize the displayed account fingerprint, arm
   after review, and press **Start execution** as three separate actions.
4. Watch **Strategy** for a signal and order outcome, then inspect the demo
   position in MT5. Confirm requested volume, symbol, side, and broker-side
   stop loss. Stop and disarm with **Stop and disarm** when finished.
5. Use **EMERGENCY STOP** to test immediate local revocation. Verify that no
   new AXIOM order can be sent. Emergency stop does **not** close or amend an
   existing broker position; handle that position deliberately in MT5.
6. Rejection and account/terminal drift are tested safely by FakeMT5. Do not
   deliberately send an unsafe order to a demo account just to force a
   rejection; use `python -m pytest -q tests/test_starter_strategy.py`.

## Exact external inputs needed to evaluate performance

- The chosen broker's actual `XAUUSD` `symbol_info` terms and a representative
  set of completed M1 bid bars, current bid/ask, timestamps and spread.
- Broker commission, swap/rollover schedule, spread and expected slippage for
  reviewing `cost_allowance`; these are not supplied as guaranteed facts by
  the repository.
- Your explicit risk limits, position limits, quote-age limit, protective-stop
  distance and cost allowance, plus demo-account evidence of fills, stop
  readback, rejection and drift handling.

No real historical dataset or broker cost schedule is included in this
repository, so no performance claim is made.

## Tests

```bash
python -m pytest -q
python -m pytest -q tests/test_starter_strategy.py
```

All tests use `FakeMT5` and temporary paths. They do not connect to a real
terminal, change accounts, change local settings, or send real orders.
