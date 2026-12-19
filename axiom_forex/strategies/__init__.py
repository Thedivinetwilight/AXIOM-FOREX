"""Explicit starter strategies for the guarded MT5 workflow."""

from .m1_trend import (
    STARTER_PAIR,
    STRATEGY_ID,
    STRATEGY_NAME,
    StarterStrategyWorker,
    completed_bid_closes,
    load_starter_config,
    signal_from_closes,
)

__all__ = [
    "STARTER_PAIR",
    "STRATEGY_ID",
    "STRATEGY_NAME",
    "StarterStrategyWorker",
    "completed_bid_closes",
    "load_starter_config",
    "signal_from_closes",
]
