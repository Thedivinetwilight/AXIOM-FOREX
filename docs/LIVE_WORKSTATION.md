# LIVE workstation operating flow

AXIOM is an attach-only LIVE workstation. It controls no terminal account
selection and has no credential entry surface.

## Required sequence

1. Start MetaTrader 5 yourself and sign in to the intended account there.
2. Open **Setup** in AXIOM.
3. Select exactly one currently running terminal process. The browser sees only
   an opaque selection token; the process path remains local to the process
   verifier.
4. Request **Read existing terminal identity**. AXIOM performs a path-bound,
   read-only attach and shows only a masked account identity.
5. Confirm the masked identity. AXIOM repeats selected-process and exact
   identity checks before it writes a first non-secret local profile or attaches
   a saved matching profile.
6. Open **Strategy**, review the MT5 account and read-only XAUUSD `symbol_info`
   facts and cost limitations, then complete the single guided form with every
   operator-chosen risk, protective-stop, cost, and safety value. Its performance
   is UNVALIDATED. Save `OBSERVE_ONLY` by default, or explicitly enable trading
   capability in that form after review.
7. Open **LIVE readiness** and resolve named blockers.
8. Type `ENABLE LIVE TRADING` and the displayed account fingerprint to
   authorize LIVE for this process.
9. Review readiness again, arm broker authority with a distinct confirmation,
   then press **Start execution** separately.

## Optional read-only history import

After the existing terminal is attached, **History import** can export exact
`XAUUSD` M1 bars and bid/ask ticks for a whole-minute, half-open UTC range. It
uses the same observation session and does not connect, log in, switch accounts,
change settings, or send orders. Partial data is marked with exact gaps and a
manual-export fallback; every export has coverage, provenance, and local
SHA-256 digests. See `docs/HISTORY_IMPORT.md`. This is separate from LIVE
authorization, arming, and Start.

## Important boundaries

- No browser action carries a password, full account number, server target,
  vault reference, or raw terminal path.
- AXIOM never calls `MT5.login()` or changes the account in MetaTrader 5.
- If the saved and observed identities differ, AXIOM refuses the attach. Change
  the account inside MT5, then attach again.
- The LIVE adapter only shares the already-connected observation session for the
  selected PID/path. It never opens a path-only fallback terminal session.
- A first confirmed profile is observe-only. The guided Strategy form is the
  only browser route for changing operator choices or explicitly declaring
  trading capability; saving it does not authorize, arm, start, or send.
- Connecting does not authorize, arm, start, or submit an order. The attach
  review reads XAUUSD metadata only; it never selects a Market Watch symbol.
  Missing facts block readiness while leaving the observation session readable.
- Authorization does not arm. Arming does not start. Start is never automatic.
- A worker must report that it is running at dispatch time; a stopped or
  disconnected session revokes in-process authority. AXIOM never closes broker
  positions as a side effect of stopping or disconnecting.
- Guided profile replacement disconnects the old observation session and is
  refused if prior profile authority cannot be retired and durably invalidated
  first. `replace_source()` itself still refuses a connected-session swap.
- Starter operator review is an in-memory binding to the current account and
  broker specification, not a JSON field. A restart or manual profile load is
  unreviewed until the guided form is completed again.

## States

| State | Meaning | Operator action |
| --- | --- | --- |
| Disconnected | No selected terminal is attached. | Select a running terminal and use Setup. |
| Identity pending | A masked terminal readback awaits confirmation. | Verify the mask and confirm, or clear selection. |
| Mismatch | The terminal differs from the saved profile. | Change the account inside MT5; do not edit it through AXIOM. |
| Readiness blocked | An adapter or terminal safety check is unmet. | Resolve the specific blocker and refresh. |
| Authorized | Process-level LIVE approval exists, but no broker authority is armed. | Review and arm separately. |
| Armed | Broker authority is prepared, but execution is stopped. | Press Start explicitly. |
| Running | The injected approved execution session is active. | Monitor in MT5; Stop revokes local authority without closing positions. |

The stock launcher injects the explicit **AXIOM M1 Trend Starter** worker into
this workflow. It remains stopped until the separate Start action, and incomplete
risk configuration blocks authorization and Start. See
`docs/STARTER_STRATEGY.md` for its rules and validation limits.
