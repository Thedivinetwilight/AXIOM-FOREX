"""Attach-only MetaTrader 5 terminal and guarded LIVE execution adapter.

Importing this package does not import the optional ``MetaTrader5`` package,
connect to a terminal, inspect credentials, or submit an order. The official
module is injected for tests or loaded only by an explicit attach operation.
"""

from __future__ import annotations

from ...config.mt5 import (
    MASKED_DISPLAY,
    MT5ExecutionMode,
    MT5Settings,
    MT5SettingsError,
    MT5SettingsFileError,
    MT5TradingNotAuthorised,
    load_settings_file,
    mask_account_login,
    mt5_settings_document,
    write_settings_file,
)
from .account import AccountTerms, account_terms, margin_for_order
from .adapter import MT5BrokerCapabilities, MT5OrderReceipt, MT5SubmitRefused, MT5TradingAdapter, make_mt5_adapter
from .identity import account_fingerprint
from .orders import MT5OrderCheck, MT5OrderOutcome, MT5Position, MT5ProtectionOutcome, TRADE_ACTION_SLTP
from .reconcile import MT5_BLOCKING_STATES, MT5_FINAL_STATES, PositionReconciliation, RecoveryResult
from .symbols import SymbolCrossCheck, broker_terms_candidate, cross_check, require_data, require_trading, to_broker_volume
from .terminal import (
    TIMEFRAMES,
    MT5DataRefused,
    MT5Error,
    MT5FailureDiagnostic,
    MT5ModuleUnavailable,
    MT5NotConnected,
    MT5SymbolInfo,
    MT5Terminal,
    MT5TerminalStatus,
    MT5TerminalUnavailable,
    MT5Tick,
    aggregate_ticks_to_bars,
    import_mt5,
    mt5_failure_diagnostic,
    sanitize_mt5_error_text,
)
from .terminals import MT5TerminalChoiceRefused, TerminalChoice, discovery_report

__all__ = [name for name in globals() if not name.startswith("_")]
