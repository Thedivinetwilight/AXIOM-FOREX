"""LIVE broker boundary.

AXIOM exposes one broker integration: the official MetaTrader 5 terminal already
running on the operator's Windows workstation. It has no local fill venue and no
credential-management surface.
"""

from __future__ import annotations

from .mt5 import (
    MT5ExecutionMode,
    MT5Settings,
    MT5SettingsError,
    MT5SettingsFileError,
    MT5SubmitRefused,
    MT5TradingAdapter,
    MT5TradingNotAuthorised,
    load_settings_file,
    make_mt5_adapter,
    mt5_settings_document,
    write_settings_file,
)

__all__ = [
    "MT5ExecutionMode",
    "MT5Settings",
    "MT5SettingsError",
    "MT5SettingsFileError",
    "MT5SubmitRefused",
    "MT5TradingAdapter",
    "MT5TradingNotAuthorised",
    "load_settings_file",
    "make_mt5_adapter",
    "mt5_settings_document",
    "write_settings_file",
]
