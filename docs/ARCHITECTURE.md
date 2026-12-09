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
injected approved execution session
  │
  ▼
MT5 trading adapter → guarded broker request
```

The observation session is data-only. The LIVE workflow does not construct a
strategy, connect automatically, or submit an order during attachment or
authorization. The trading adapter has no path-only connection fallback: it can
only adopt the already-connected observation session for the selected PID/path
binding. It remains the final request gate and rechecks terminal binding,
account identity, local trading configuration, unresolved requests, strategy
lifecycle, broker terms, and risk constraints immediately before a broker call.

The workflow-owned router also requires the injected execution session to report
that it is still running at dispatch time. A stale Start action, stopped worker,
or missing runtime fact cannot retain a broker mutation path.

The UI is standard-library HTML with no scripts, no external network requests,
and a restrictive content-security policy. It exposes four routes only:

- `/` — guided status and next step
- `/setup` — selected-process attachment and masked identity confirmation
- `/live` — readiness, authorization, arm, start, and stop controls
- `/activity` — bounded safe lifecycle events

All state-changing controls are named in `POST_ACTIONS`; no generic order,
account-switch, credential, local-fill, or command-center action exists.
