"""One place for exceptions that must not stop the caller but must not vanish.

Shutdown and revocation paths have to keep going when one step fails: a broken
audit sink may not prevent a disarm.  That is a reason to continue, not a reason
to stay silent.  Every such handler calls :func:`note_suppressed`, which logs
the location and exception type, keeps a bounded in-process record for the
status view, and forwards to an optional listener (the alert manager).

Only the exception *type* is recorded.  Messages can contain account numbers or
local paths.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable

LOGGER = logging.getLogger("axiom_forex")

_LOCK = threading.Lock()
_RECENT: deque[dict[str, str]] = deque(maxlen=50)
_LISTENERS: list[Callable[[dict[str, str]], None]] = []


def note_suppressed(where: str, error: BaseException) -> dict[str, str]:
    """Record one exception a safety path had to step over."""

    entry = {
        "where": str(where),
        "error": type(error).__name__,
        "reason": str(getattr(error, "reason", "") or ""),
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    LOGGER.error("suppressed %s in %s %s", entry["error"], entry["where"], entry["reason"])
    with _LOCK:
        _RECENT.append(entry)
        listeners = tuple(_LISTENERS)
    for listener in listeners:
        try:
            listener(dict(entry))
        except Exception as exc:  # the listener is the last resort; log and stop
            LOGGER.error("suppressed-error listener failed: %s", type(exc).__name__)
    return entry


def recent_suppressed() -> tuple[dict[str, str], ...]:
    with _LOCK:
        return tuple(dict(item) for item in _RECENT)


def clear_suppressed() -> None:
    with _LOCK:
        _RECENT.clear()


def add_listener(listener: Callable[[dict[str, str]], Any]) -> Callable[[], None]:
    """Register a listener; returns a function that removes it again."""

    with _LOCK:
        _LISTENERS.append(listener)

    def remove() -> None:
        with _LOCK:
            if listener in _LISTENERS:
                _LISTENERS.remove(listener)

    return remove


__all__ = ["add_listener", "clear_suppressed", "note_suppressed", "recent_suppressed"]
