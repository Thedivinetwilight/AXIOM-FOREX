# LIVE workstation architecture

```text
browser
  │ opaque form token + explicit action
  ▼
workstation app
  │ selected terminal token resolves only in this process
  ▼
observation session ─── selected MT5 process / existing signed-in account
  │                         ▲
  │                         │ exact process + identity revalidation
  ▼                         │
LIVE workflow ──────────────┘
  │ authorization → arm → explicit start
  ▼
AXIOM M1 Trend Starter worker (explicitly started)
  │ signal + risk checks
  ▼
workflow approval gate → workflow-owned router
  │
  ▼
MT5 trading adapter → guarded broker request
```

The observation session is data-only. The launcher injects one explicit
`AXIOM M1 Trend Starter` worker into the LIVE workflow, but it does not start
automatically or submit an order during attachment or authorization. The
trading adapter has no path-only connection fallback: it can
only adopt the already-connected observation session for the selected PID/path
binding. The starter's operator-supplied `XAUUSD` symbol is resolved by an
explicit read-only attach review of the terminal's own `symbol_info`; contract,
volume, stop and other available facts are displayed for review rather than
copied into the profile. Missing or invalid terms block authorization and
Start without breaking the observation attach. The adapter remains the final
request gate and rechecks terminal binding, account identity, local trading
configuration, unresolved requests, strategy lifecycle, broker terms, and risk
constraints immediately before a broker call. Contract changes after review
require another explicit attach review.

The workflow-owned router also requires the injected execution session to report
that it is still running at dispatch time. A stale Start action, stopped worker,
or missing runtime fact cannot retain a broker mutation path.

The UI is standard-library HTML with no scripts, no external network requests,
and a restrictive content-security policy. It exposes six routes only:

- `/` — guided status and next concrete action
- `/setup` — selected-process attachment and masked identity confirmation
- `/live` — readiness, authorization, arm, start, stop, and emergency stop
- `/strategy` — read-only broker facts, cost limitations, remaining operator choices, blockers, and unvalidated-performance notice
- `/history` — attached-terminal XAUUSD history export, coverage, provenance, and digests
- `/activity` — bounded safe lifecycle events

All state-changing controls are named in `POST_ACTIONS`; no generic order,
account-switch, credential, local-fill, or command-center action exists.
