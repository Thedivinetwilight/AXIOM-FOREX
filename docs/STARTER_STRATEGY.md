# AXIOM M1 Trend Starter

## Status and exact symbol

`AXIOM M1 Trend Starter` (`axiom_m1_trend_starter_v1`) is a technical starter,
not a validated or profitable strategy. Performance is **UNVALIDATED**.

The operator supplied **`XAUUSD`** as the exact MT5 Market Watch symbol. New
starter profiles use that non-secret selection as `broker_symbol`. AXIOM still
requires an exact `symbol_info` name match on the selected terminal. It does
not infer a suffix, substitute EUR/USD, or treat the repository's older
EURUSD.pro FakeMT5 fixture as a production gold specification.

## Timestamp evidence is fail-closed

The MT5 copy-tick and copy-rate APIs have explicit UTC documentation, and
AXIOM preserves that behavior for those paths. It does not assume that the
`symbol_info_tick` or history deal/order APIs provide the same guarantee.
Freshness, UTC-day loss accounting, and strict recovery therefore require an
explicit UTC basis at the broker boundary. Strict history requests use the
API's documented Unix-epoch number form for their bounds; returned records
still need explicit UTC evidence. Missing, null, malformed, or conflicting
basis evidence causes a refusal; AXIOM does not invent a broker offset or
interpret an unlabelled value as a safe UTC instant.

FakeMT5's `timestamp_basis` and record `time_basis` fields are test-fixture
evidence only. They do not prove anything about the operator's Tradeify
account or a real MT5 terminal. No real-terminal connection, order submission,
account eligibility, or profitability validation is performed by the tests.

## Attach and review broker facts

The starter does not ask the operator to copy broker contract terms into a
local JSON file. On the operator-initiated **LIVE attach** after Setup has
selected and confirmed an existing terminal, the worker reads only that exact
symbol's `symbol_info`. The read does not call `MT5.login`, select a symbol in
Market Watch, change an account, or submit an order.

The Strategy page displays the reported facts for review, including:

- description, digits and point size; for FX, the canonical currency legs;
- contract size and minimum, step and maximum volume in lots;
- for a CFD, the exact broker symbol, calculation mode, sector, tick size/value,
  execution mode and filling policies;
- trade and filling modes, current spread snapshot, stop/freeze levels;
- available bid/ask and quote time, and swap fields when published.

A broker-reported precious-metals CFD uses the exact MT5 symbol as its identity.
It does **not** require `currency_base` or `currency_profit`, and AXIOM does not
turn `XAUUSD` into an `XAU/USD` FX pair. The CFD review requires an explicit CFD
calculation family and a reported `Precious Metals` sector, plus the contract,
volume, tick and execution facts. The existing FX-labelled starter fixture is a
separate compatibility case: it continues to use its explicitly reported
`XAU/USD` legs and does not acquire CFD metadata by inference.

The worker validates the instrument identity, positive contract/price fields,
volume rules, filling mode, tradable status, stop metadata and any available
quote snapshot. A missing, blank or invalid required fact is a readiness
blocker. In particular, a null value is not converted into a zero default. An
explicit non-CFD or conflicting calculation mode cannot fall back to a valid FX
review for the selected CFD. The observation attach can remain available for
read-only inspection; the failure does not authorize, arm, start, or send an
order.

The review also distinguishes canonical MT5 fields from operator-supplied
aliases. Alias-only contract, volume, currency, tick, execution and filling
values are labelled `OPERATOR_SUPPLIED_ALIAS_NOT_CONFIRMED_BY_SYMBOL_INFO`.
Commission, commission minimum, Friday multiplier and the supplied swap type /
basis labels are marked as not confirmed by `symbol_info`; they are review
information, not guaranteed future costs or rollover terms. A filling mask
derived from textual filling policies is labelled as derived, not as a canonical
MT5 reading. No missing value is invented to make the review pass.

AXIOM builds its execution specification from those reported fields and keeps
a specification version for the reviewed contract snapshot. For a CFD, that
version includes the exact symbol, calculation/sector and supplied CFD contract
metadata so drift cannot be silently adopted. A later poll re-reads the facts.
If contract metadata changes after review, execution is blocked with
`strategy_broker_metadata_changed`, even when the changed snapshot is itself
invalid; a new explicit attach review is required. Swap and quote snapshots are
not treated as immutable FX contract terms.

MT5 does not reliably provide every instrument field used by other strategies.
This starter therefore leaves pip size and margin multiplier explicitly
unavailable in its broker-derived specification and does not use correlation
or trading-calendar metadata. It uses the broker's **point** size and
`stops_level` directly. No pip size, EUR/USD term, FX currency leg, or gold
contract value is invented or substituted for the reported CFD specification.

## Costs are not guaranteed facts

The review page labels the cost limitations instead of presenting invented
numbers:

| Cost item | Status | Operator review |
| --- | --- | --- |
| Commission | `NOT_RELIABLY_REPORTED` | Obtain the broker fee schedule; MT5 `symbol_info` does not provide a reliable future commission total. |
| Spread and slippage | `CURRENT_SPREAD_ONLY` | The spread is a current snapshot, not a future execution-cost guarantee. Include expected spread and slippage in the allowance. |
| Swap/rollover | `RATES_MAY_BE_AVAILABLE` | Reported swap fields are not a reliable forecast of future rollover charges. Review the broker schedule. The supplied `swap_type`/`swap_basis` labels and Friday multiplier are explicitly marked API-unconfirmed. |
| Gap risk | `NOT_PREDICTABLE` | Gaps and broker execution can exceed an estimated stop loss; no allowance guarantees a maximum loss. |

The Strategy page has a separate **API confirmation** list for these fields and
for alias-supplied values. It is part of the explicit operator review; it is not
a request to copy unconfirmed values into a local specification file.

## Rules and assumptions

1. Read three consecutive, completed M1 **bid** bars from the selected MT5
   terminal. A current or incomplete bar is not used.
2. Strictly rising closes propose **BUY**; strictly falling closes propose
   **SELL**; flat or mixed closes propose nothing.
3. Evaluate at the current MT5 ask for BUY or bid for SELL, using the fixed
   `order_volume` in lots. AXIOM does not resize, round, or retry a rejected
   request for the same signal bar.
4. Every entry carries the operator-configured broker-side protective stop.
   MT5 must echo the stop on the open position before AXIOM continues. The
   operator chooses one saved exit policy: `TAKE_PROFIT` asks MT5 to set and
   verify a broker-side target, while `MANUAL_CLOSE` leaves closing to the
   operator in MT5. AXIOM does not independently close a position.
5. Daily loss is scoped to this strategy's `magic` and symbol, using broker
   deals plus open-position P&L in the account currency, with a UTC day
   boundary. It is not an account-wide loss guarantee. Missing P&L evidence
   blocks new entries rather than being treated as zero. Strict history also
   requires explicit UTC evidence; an unlabelled response is not treated as an
   empty or zero-loss day.
6. The per-trade check uses broker-computed gross stop-loss plus the explicit
   `cost_allowance`. The allowance is an operator review input, not a guarantee
   against gaps or broker failure.
7. AXIOM uses the explicit UTC documentation of the MT5 copy-tick and
   copy-rate APIs for those API paths. It does not transfer that guarantee to
   `symbol_info_tick` or history deal/order responses: raw responses need
   explicit UTC evidence at the broker boundary, and unlabelled or conflicting
   timestamps are refused rather than assigned a guessed broker offset. The
   strategy does not assume a 24/5 trading calendar or validate historical
   profitability.

## One guided AXIOM setup form

After Setup selects and attaches the existing terminal, open **Strategy**. The
page shows the MT5-reported masked account, broker server, account currency and
leverage when available, together with the exact `XAUUSD` `symbol_info` facts
and the CFD/FX confirmation labels. These are read-only facts, not values the
operator must copy into a file. Review every alias and API-unconfirmed entry
before ticking the broker-fact review choice.

The single **Save guided setup** form contains every remaining operator choice,
with a short purpose and where to find it for each field:

| Form choice | Purpose | Where to find or choose the value |
| --- | --- | --- |
| Exact `XAUUSD` symbol (read-only) | Identify the instrument without guessing a suffix | The starter selection; AXIOM reads that exact name from MT5 Market Watch/`symbol_info` |
| Protective stop distance in points | Provide the broker-side stop and check it against the broker minimum | Your risk plan; use the MT5 point size and `stops_level` shown above |
| Fixed order volume (lots) | Set position size; AXIOM does not resize it | Your risk plan; compare with MT5 minimum, step and maximum |
| Maximum loss per trade | Block an order whose estimated loss exceeds your limit | Your risk plan, in the account currency reported by MT5 |
| Maximum daily loss | Stop this strategy at its daily loss trip | Your risk plan, in the account currency reported by MT5; not an account-wide guarantee |
| Explicit cost allowance | Plan for fees, spread, slippage and rollover | Broker fee schedule plus your own spread/slippage estimate; MT5 cannot reliably report all future costs |
| Maximum open positions | Limit this strategy's open-position count | A positive whole number from your risk plan |
| Maximum symbol volume (lots) | Limit aggregate lots for this symbol | Your risk plan; at least the fixed order volume |
| Maximum quote age (seconds) | Require recent market data before evaluation | Your freshness rule; no safe default is inferred |
| Exit policy (choose once) | Choose `TAKE_PROFIT` or `MANUAL_CLOSE`; a saved choice cannot be replaced by a later guided save | Review the broker-side target versus operator-close behavior, then choose explicitly |
| Take-profit distance (points) | Required only for `TAKE_PROFIT`; blank for `MANUAL_CLOSE` | Choose a whole-point distance using the MT5 point size and `stops_level` shown above |
| Emergency-stop latch | Enable the local emergency-stop/latch control | Explicitly tick it in the form; emergency stop does not close broker positions |

All missing or invalid values and required reviews are shown together. A
refused submission keeps the entered form values visible so they can be
corrected; it does not write a profile or send an order. AXIOM never chooses
risk limits, protective stops, or costs for the operator.

The default execution declaration is **`OBSERVE_ONLY`**. To declare trading
capability, select `TRADING_ENABLED`, explicitly tick the trading-enablement
choice, and complete the account, broker-fact, and cost review checkboxes.
Saving that declaration only updates the non-secret profile through AXIOM's
safe retirement/rebuild/attach path. It does **not** authorize LIVE, arm the
adapter, start the worker, or send an order. The guided review also saves a
non-secret binding to the current account facts and broker specification.
On a later launch AXIOM refreshes those facts read-only; when they match, the
LIVE page shows the saved summary and one **Start LIVE** action. That button is
the explicit authorization/arming/Start confirmation and still passes through
all existing readiness, gate, router, and order checks. The separate LIVE
controls remain available. A missing, incomplete, or changed binding requires
the guided review again; loading a manual profile never restores authority.

## Broker-demo validation

Use only your own MT5 **demo** terminal. AXIOM requires a positively reported,
confirmed DEMO account mode; REAL, CONTEST, missing, null, malformed, and
otherwise unconfirmed modes are blocked before authorization or order
submission. AXIOM does not log in, switch accounts, start MT5, or send an order
during Setup or while saving the guided form.

1. Open the intended demo account and confirm Market Watch contains exactly
   `XAUUSD`. Start AXIOM, select the existing terminal in Setup, read and
   confirm its masked identity, then explicitly attach LIVE. On **Strategy**,
   review the MT5 account facts, XAUUSD contract facts, and cost labels. Keep
   `OBSERVE_ONLY` while reviewing.
2. Complete every field in the one guided form, including a protective stop in
   points, your one-time exit-policy choice, and an explicit cost allowance.
   Tick the emergency-stop and review choices, then save in `OBSERVE_ONLY` if
   you want a review-only checkpoint. A later guided save must resubmit the
   same saved exit policy; it cannot silently replace that choice.
3. To test demo execution, return to the same form, select `TRADING_ENABLED`,
   explicitly tick trading enablement, and save again after reviewing the
   current facts and resubmitting the saved exit policy. AXIOM retires prior
   authority, disconnects, rebuilds, and reattaches; this still does not
   authorize, arm, start, or send.
4. Open **LIVE readiness**. On a later matching launch, use the single
   **Start LIVE** action, or use the separate authorize, arm, and **Start
   execution** controls. Both paths require the same fresh account, symbol,
   readiness, authorization, arming, gate, and router checks.
5. Watch **Strategy** for a signal and order outcome, then inspect the demo
   position in MT5. Confirm requested volume, symbol, side, and broker-side
   stop loss. Stop and disarm with **Stop and disarm** when finished.
6. Use **EMERGENCY STOP** to test immediate local revocation. Verify that no
   new AXIOM order can be sent. Emergency stop does **not** close or amend an
   existing broker position; handle that position deliberately in MT5.
7. Rejection and account/terminal drift are tested safely by FakeMT5. Do not
   deliberately send an unsafe order to a demo account just to force a
   rejection; use `python -m pytest -q tests/test_starter_strategy.py tests/test_quick_start.py`.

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
python -m pytest -q tests/test_cfd_review.py
python -m pytest -q tests/test_mt5_timestamp_basis.py
```

All tests use `FakeMT5` and temporary paths. They do not connect to a real
terminal, change accounts, change local settings, or submit orders. The CFD
regressions cover valid canonical and alias-supplied metadata, missing and
blank required fields, changed metadata, exact-symbol identity, and readiness;
they do not authorize, arm, start, or send an order.
