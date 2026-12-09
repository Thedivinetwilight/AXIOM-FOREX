"""Local, attach-only LIVE workstation for AXIOM-FOREX.

The workstation selects an already-running MetaTrader 5 process, attaches only
to its existing signed-in account, verifies a masked identity, reviews LIVE
readiness, then requires distinct authorization, arming, and start actions.  It
contains no local-fill execution path, no account switch, no credential prompt,
and no automatic reconnection.
"""

from __future__ import annotations

__all__ = ["app", "launch", "mode", "probes", "session", "setup"]
