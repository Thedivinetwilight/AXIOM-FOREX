"""Shared value types for the LIVE-only workstation."""

from __future__ import annotations

from enum import Enum


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


LIVE_MODE = "LIVE"


__all__ = ["LIVE_MODE", "OrderSide"]
