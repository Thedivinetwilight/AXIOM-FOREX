# MetaTrader 5 attach-only boundary

The MT5 integration is intentionally not an authentication client.

## Permitted operations

- Inspect local running MT5 processes.
- Select one unique running process with path and PID evidence.
- Attach to the selected process's existing MT5 API session.
- Share that already-connected observation session with the LIVE adapter; there
  is no independent path-only adapter connection.
- Read terminal status, masked account identity, symbols, and broker facts.
- Revalidate selected-process binding and exact account/server identity before
  execution authority is armed or a broker request can be submitted.

## Prohibited operations

- `MT5.login()`
- Browser password prompts or password fields
- Credential-vault lookup from the workstation flow
- Account switching
- Starting an MT5 process
- Guessing a terminal process from a title
- Falling back from a selected process to another terminal path

When the terminal is signed in to the wrong account, the safe operator guidance
is always: **change the account inside MetaTrader 5, then reconnect**.

## Profile replacement

A profile names a terminal identity, so replacement is an authority boundary.
Before a new settings document is written AXIOM:

1. requires the observation session to be disconnected;
2. stops and disarms any existing LIVE workflow;
3. durably invalidates prior profile authority when an adapter is present;
4. clears the old selected-process binding; and
5. rebuilds only fresh profile-bound runtime wiring.

If any required invalidation step fails, the settings write is refused. Existing
local files are not deleted or overwritten merely because a replacement was
attempted.
