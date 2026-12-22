# AXIOM-FOREX · LIVE Workstation

AXIOM-FOREX is a local, **LIVE-only** MetaTrader 5 workstation. It is designed
for an operator who already has one MT5 terminal running and signed in on the
same Windows machine.

## What the workstation does

The workstation presents one deliberate sequence:

1. **Select** one already-running MT5 terminal process.
2. **Attach** to the account already signed in to that selected process.
3. **Verify** the masked terminal identity and save a non-secret local profile
   only after explicit confirmation.
4. **Review** LIVE readiness and actionable blockers.
5. **Authorize LIVE** for the verified account in the current process.
6. **Arm** broker authority after a separate review.
7. **Start execution** as a separate explicit action.

Connecting never submits an order. Authorization does not arm the broker.
Arming does not start execution. LIVE never starts automatically.

## Safety boundaries

- AXIOM never asks for a broker password, reads a credential vault, calls
  `MT5.login()`, starts MT5, or switches accounts.
- A wrong account must be changed **inside MetaTrader 5**, then selected and
  attached again.
- Setup uses selected-process binding and repeat identity readback. It does not
  infer terminal identity from a window title, and the LIVE adapter shares only
  that already-connected selected terminal session.
- Browser forms never carry a terminal path, full account number, server target,
  password, vault value, or arbitrary exception text.
- A changed profile retires prior authority before a replacement profile is
  written. If retirement cannot be verified, the profile write is refused.
- Disconnecting and stopping revoke local LIVE authority; neither action closes
  or changes a broker position.
- Setup saves a newly confirmed profile as observe-only. The single guided
  Strategy form is the browser route for every remaining operator choice and
  for explicitly declaring trading capability after account, broker-fact, and
  cost review. Saving that declaration does not authorize, arm, start, or send.
- The stock launcher wires one explicit technical starter,
  **AXIOM M1 Trend Starter**, into the existing workflow. Its exact `XAUUSD`
  symbol and contract facts are reviewed through read-only MT5 `symbol_info`
  on an explicit attach; the guided form collects the genuine risk,
  protective-stop, cost, and safety choices without manual JSON edits. Missing
  facts or choices block authorization and Start. The starter's performance is
  UNVALIDATED, and no order is sent on launch, attach, authorization, or arming.
- The optional **History import** page exports exact `XAUUSD` M1 bars and
  bid/ask ticks only from an already-connected terminal, with UTC coverage,
  broker/symbol provenance, partial-gap reporting, and local SHA-256 digests.
  It never connects, logs in, changes settings, or sends orders. See
  `docs/HISTORY_IMPORT.md` for the format and manual-export fallback.
- See `docs/STARTER_STRATEGY.md` for the rules, assumptions, configuration
  fields, external inputs, and broker-demo validation steps.

## Install on the Windows workstation

```bat
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
.venv\Scripts\python.exe -m pip install MetaTrader5
```

Start MT5 from your broker, sign in to the intended account there, and leave the
terminal running. Then start AXIOM:

```bat
.venv\Scripts\python.exe -m axiom_forex.workstation.launch
```

Or double-click `scripts\start-workstation.cmd`.

The launcher listens on loopback only and opens `http://127.0.0.1:8765/`.
Open **Setup**, select the intended running terminal, read its masked identity,
and confirm it. If the account or server is not the intended one, correct it in
MT5 and attach again.

## Local data preservation

Removing the legacy non-LIVE product does **not** delete or mutate existing local
settings, databases, recovery records, journals, or historical files. AXIOM
leaves user-owned local data in place. The legacy mode document is not read as
LIVE authority and is never deleted by the workstation.

## Development and tests

Tests use `tests/fake_mt5.py` and temporary paths only. They do not connect to a
real terminal, credential store, broker account, or order endpoint.

```bash
python -m pytest -q
```

The test suite proves the HTTP routes and actions, selected-terminal attach
safeguards, identity mismatch handling, explicit LIVE authorization and start
gating, and that no FakeMT5 order reaches the broker before both explicit
authorization and execution start. The starter tests additionally cover signal
generation, risk refusals, order request/rejection/fill, broker stop readback,
account/terminal drift, and emergency stop.

## Command line

```bash
python -m axiom_forex workstation -- --no-browser
```

There is intentionally no command-line password, account-switch, local-fill mode,
direct-order command, or automatic execution start.
