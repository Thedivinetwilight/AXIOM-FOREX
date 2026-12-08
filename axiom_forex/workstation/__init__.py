"""Local workstation for AXIOM-FOREX: paper and live, chosen explicitly.

The workstation reads what the paper platform and an already-running MetaTrader
5 terminal report, and it owns exactly one trading-shaped control: execution mode.
Paper simulates every fill locally; live routes an approved order through the MT5
execution path. There is no generic order entry, arming, account-target form, or
automatic reconnection. Setup has one attach/confirm identity boundary: it
reads the account already open in one selected terminal, shows a masked identity,
and writes a first non-secret profile only after a separate confirmation. It
accepts no browser account/server/password value, never calls MT5 login, and
never switches accounts. It requires selected-process and fresh identity-readback
guards; it neither changes mode, arms, nor places an order.

Modules
-------
``probes``
    Offline checks of the machine (OS, Python, packages, terminal, settings file).
``session``
    The data-only terminal session. Connects on request, never on its own.
``mode``
    Paper/live execution mode: persisted, audited, one confirmation for live.
``preflight``
    Every genuine blocker to live execution, each with the step that clears it.
``setup``
    The first-run wizard state machine and its read-only guarantees.
``context``
    Read model shared by every page; labels real / paper / fixture data.
``ui``
    The server-rendered UI: one design system, one page registry, no scripts.
``app``
    Stdlib HTTP server bound to loopback, read-only GETs and explicit POSTs.
"""

from __future__ import annotations

__all__ = [
    "app",
    "context",
    "probes",
    "session",
    "setup",
    "ui",
]
