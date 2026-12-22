"""Non-secret local MetaTrader 5 connection profile.

The LIVE workstation uses this file to remember the selected terminal path,
the exact server/account identity previously confirmed from that terminal, and
operator choices entered through the guided Strategy form. It is not an
authentication profile: AXIOM never accepts a password, reads a vault, calls
``MT5.login()``, starts MT5, or switches accounts.

Settings are atomically written only after the Setup read/confirm flow or the
connected guided-form flow has revalidated the selected already-running
process. A credential-shaped field in an existing document is refused but never
removed or mutated by this module.
"""

from __future__ import annotations

import json
import tempfile
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from enum import Enum
from pathlib import Path
from typing import Any, Mapping

from ..live.validation import ValidationResult

MASKED_DISPLAY = "********"
SETTINGS_FILE_NAME = "mt5_settings.local.json"
# The operator supplied this exact Market Watch name for the starter.  It is a
# selection, not a claim about the broker's contract terms or a fuzzy match.
DEFAULT_STARTER_BROKER_SYMBOL = "XAUUSD"


def mask_account_login(value: Any) -> str:
    """Return a stable mask without exposing a full account identifier."""

    text = str(value or "").strip()
    if not text:
        return "not set"
    return "••••" + (text[-4:] if len(text) >= 4 else text)


def _is_control_character(character: str) -> bool:
    return unicodedata.category(character) in {"Cc", "Cf"}


def _is_path(value: Any) -> bool:
    return "/" in str(value) or "\\" in str(value)


def _looks_like_terminal(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    name = Path(value).name.lower()
    return name.endswith(".exe") or name.startswith("terminal")


def normalise_pair_key(value: Any) -> str:
    """Normalize a settings pair key; never resolve a broker symbol."""

    text = "".join(character for character in str(value or "").upper() if character.isalnum())
    if len(text) != 6 or not text.isalpha():
        return ""
    return f"{text[:3]}/{text[3:]}"


def parse_stop_distance(value: Any) -> tuple[Decimal, str] | None:
    """Read one explicit positive stop distance with an explicit unit."""

    parts = str(value or "").strip().lower().split()
    if len(parts) != 2:
        return None
    number, unit = parts
    if unit not in {"point", "points", "pip", "pips"}:
        return None
    try:
        distance = Decimal(number)
    except (InvalidOperation, ValueError):
        return None
    if not distance.is_finite() or distance <= 0:
        return None
    return distance, unit.rstrip("s") + "s"


class MT5ExecutionMode(str, Enum):
    """A non-secret local execution capability declaration."""

    DISABLED = "DISABLED"
    OBSERVE_ONLY = "OBSERVE_ONLY"
    TRADING_ENABLED = "TRADING_ENABLED"


@dataclass(frozen=True)
class MT5Settings:
    """One non-secret, attach-only MT5 profile."""

    terminal_path: str
    server: str
    account_login: int
    mode: MT5ExecutionMode | str = MT5ExecutionMode.OBSERVE_ONLY
    symbol_suffix: str = ""
    #: The operator supplied XAUUSD for this starter.  The worker and adapter
    #: must still resolve this exact name on the selected terminal; no fuzzy
    #: matching or EUR/USD substitution is allowed.
    broker_symbol: str = DEFAULT_STARTER_BROKER_SYMBOL
    #: Starter risk fields are strings so an unset value is distinguishable
    #: from an explicit zero.  They are validated by the starter worker; a
    #: missing value never becomes an implicit risk limit.
    order_volume: str = ""
    max_loss_per_trade: str = ""
    max_daily_loss: str = ""
    cost_allowance: str = ""
    max_open_positions: str = ""
    max_symbol_volume: str = ""
    max_quote_age_seconds: str = ""
    #: Explicit starter exit policy.  Blank is intentionally not a default:
    #: old/protective-stop-only profiles cannot become LIVE-ready by inference.
    exit_policy: str = ""
    take_profit_points: str = ""
    exit_policy_reviewed: bool = False
    emergency_stop_enabled: bool = False
    use_existing_session: bool = True
    declared_account_currency: str | None = None
    declared_leverage: int | None = None
    #: A token is never supported by the MT5 attach-only route. Retained as a
    #: false-only data invariant so an old unsafe document is rejected.
    market_access_token_required: bool = False
    magic: int = 26081001
    deviation_points: int = 10
    max_price_drift_points: int = 20
    protective_stops: Mapping[str, str] = field(default_factory=dict)
    #: Read for migration safety only; entries never use a global stop distance.
    protective_stop_points: int = 0
    timeout_ms: int = 60_000
    data_class: str = "OPERATOR_DECLARED"
    #: Non-secret facts recorded by the guided review.  These are deliberately
    #: optional for old profiles; an incomplete binding simply cannot be reused
    #: for quick start and requires a fresh guided review.
    reviewed_account: Mapping[str, Any] = field(default_factory=dict)
    reviewed_spec_version: str = ""

    @property
    def mode_value(self) -> str:
        return self.mode.value if isinstance(self.mode, MT5ExecutionMode) else str(self.mode).upper()

    @property
    def trading_enabled(self) -> bool:
        return self.mode_value == MT5ExecutionMode.TRADING_ENABLED.value

    def validate(self) -> ValidationResult:
        errors: list[str] = []
        if not _looks_like_terminal(self.terminal_path):
            errors.append("invalid_terminal_path")
        if not isinstance(self.server, str) or not self.server.strip():
            errors.append("missing_server")
        elif self.server != self.server.strip():
            errors.append("server_padded")
        elif any(_is_control_character(character) for character in self.server):
            errors.append("server_control_character")
        elif any(character.isspace() and character != " " for character in self.server):
            errors.append("server_invalid_whitespace")
        if not isinstance(self.account_login, int) or isinstance(self.account_login, bool) or self.account_login <= 0:
            errors.append("invalid_account_login")
        try:
            MT5ExecutionMode(self.mode_value)
        except ValueError:
            errors.append("invalid_execution_mode")
        if not isinstance(self.symbol_suffix, str) or (self.symbol_suffix and not self.symbol_suffix.startswith(".")):
            errors.append("invalid_symbol_suffix")
        if not isinstance(self.broker_symbol, str) or any(_is_control_character(character) for character in self.broker_symbol):
            errors.append("invalid_broker_symbol")
        elif self.broker_symbol != self.broker_symbol.strip():
            errors.append("broker_symbol_padded")
        for field_name in (
            "order_volume",
            "max_loss_per_trade",
            "max_daily_loss",
            "cost_allowance",
            "max_open_positions",
            "max_symbol_volume",
            "max_quote_age_seconds",
        ):
            if not isinstance(getattr(self, field_name), str):
                errors.append(f"invalid_{field_name}_type")
        if not isinstance(self.exit_policy, str) or self.exit_policy != self.exit_policy.strip():
            errors.append("invalid_exit_policy")
        elif self.exit_policy and self.exit_policy.upper() not in {"TAKE_PROFIT", "MANUAL_CLOSE"}:
            errors.append("invalid_exit_policy")
        if not isinstance(self.take_profit_points, str):
            errors.append("invalid_take_profit_points_type")
        if not isinstance(self.exit_policy_reviewed, bool):
            errors.append("invalid_exit_policy_reviewed")
        if not isinstance(self.emergency_stop_enabled, bool):
            errors.append("invalid_emergency_stop_enabled")
        if not isinstance(self.use_existing_session, bool) or not self.use_existing_session:
            errors.append("existing_session_required")
        if self.declared_account_currency is not None:
            currency = str(self.declared_account_currency).strip().upper()
            if len(currency) != 3 or not currency.isalpha():
                errors.append("invalid_declared_account_currency")
        if self.declared_leverage is not None and (
            not isinstance(self.declared_leverage, int)
            or isinstance(self.declared_leverage, bool)
            or self.declared_leverage <= 0
        ):
            errors.append("invalid_declared_leverage")
        if self.market_access_token_required is not False:
            errors.append("market_access_token_not_supported_for_mt5")
        for field_name in ("magic", "deviation_points", "max_price_drift_points", "protective_stop_points", "timeout_ms"):
            value = getattr(self, field_name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                errors.append(f"invalid_{field_name}")
        if int(self.timeout_ms or 0) <= 0:
            errors.append("invalid_timeout_ms")
        if not isinstance(self.reviewed_account, Mapping):
            errors.append("invalid_reviewed_account")
        if not isinstance(self.reviewed_spec_version, str):
            errors.append("invalid_reviewed_spec_version")
        if not isinstance(self.protective_stops, Mapping):
            errors.append("invalid_protective_stops")
        else:
            seen: set[str] = set()
            exact_broker_symbol = str(self.broker_symbol or "").strip()
            for key, value in self.protective_stops.items():
                key_text = str(key).strip()
                pair = normalise_pair_key(key_text)
                exact_key = bool(key_text) and key_text == exact_broker_symbol
                compact = key_text.replace("/", "").replace("-", "").replace("_", "").upper()
                broker_compact = exact_broker_symbol.replace("/", "").replace("-", "").replace("_", "").upper()
                # A non-pair key is accepted only when it is the exact selected
                # broker symbol (for example XAUUSD for a CFD), never an
                # arbitrary alias or suffix.  Check exact identity before the
                # legacy six-letter pair normalizer, which also sees XAUUSD.
                if exact_key:
                    identity = compact
                elif not pair:
                    errors.append("invalid_protective_stop_key")
                    continue
                elif (
                    broker_compact
                    and compact == broker_compact
                    and not any(separator in key_text for separator in ("/", "-", "_", "."))
                ):
                    # A bare case variant is not an exact broker symbol and
                    # must not silently become its canonical-pair alias.
                    errors.append("invalid_protective_stop_key")
                    continue
                else:
                    identity = pair.replace("/", "")
                if identity in seen:
                    errors.append("duplicate_protective_stop_pair")
                    continue
                seen.add(identity)
                parsed = parse_stop_distance(value)
                if parsed is None:
                    errors.append("invalid_protective_stop_value")
                elif parsed[1] == "points" and parsed[0] != parsed[0].to_integral_value():
                    errors.append("fractional_protective_stop_points")
        return ValidationResult.fail(*errors) if errors else ValidationResult.ok()

    def audit_view(self) -> dict[str, Any]:
        return {
            "terminal_path_configured": bool(str(self.terminal_path).strip()),
            "terminal_path": "<local-terminal-path>" if _is_path(self.terminal_path) else str(self.terminal_path),
            "server": self.server,
            "account_login": mask_account_login(self.account_login),
            "mode": self.mode_value,
            "trading_enabled": self.trading_enabled,
            "symbol_suffix": self.symbol_suffix,
            "strategy": self.strategy_view(),
            "use_existing_session": True,
            "declared_account_currency": self.declared_account_currency,
            "declared_leverage": self.declared_leverage,
            "magic": self.magic,
            "deviation_points": self.deviation_points,
            "max_price_drift_points": self.max_price_drift_points,
            "protective_stops": self.protective_stop_view(),
            "protective_stop_points_ignored": bool(self.protective_stop_points),
            "timeout_ms": self.timeout_ms,
            "data_class": self.data_class,
            "credentials": "not accepted or read by the attach-only workstation",
        }

    def strategy_view(self) -> dict[str, Any]:
        """Non-secret starter fields shown by the workstation.

        Empty strings mean ``not configured``; they are never rendered as zero
        or as a safe default.  No account or terminal identity is included.
        """

        return {
            "broker_symbol": self.broker_symbol,
            "order_volume": self.order_volume,
            "protective_stops": self.protective_stop_view(),
            "max_loss_per_trade": self.max_loss_per_trade,
            "max_daily_loss": self.max_daily_loss,
            "cost_allowance": self.cost_allowance,
            "max_open_positions": self.max_open_positions,
            "max_symbol_volume": self.max_symbol_volume,
            "max_quote_age_seconds": self.max_quote_age_seconds,
            "exit_policy": self.exit_policy,
            "take_profit_points": self.take_profit_points,
            "exit_policy_reviewed": self.exit_policy_reviewed,
            "emergency_stop_enabled": self.emergency_stop_enabled,
        }

    def stop_text_for(self, pair: Any) -> str:
        """Read a stop for an FX pair or an exact broker symbol.

        The compact comparison is only a compatibility alias for the starter's
        existing ``XAU/USD`` setting and the exact ``XAUUSD`` broker symbol.  It
        never resolves a different broker symbol or invents a pair.
        """

        exact = str(pair or "").strip()
        if not exact:
            return ""
        wanted = normalise_pair_key(exact)
        compact = exact.replace("/", "").replace("-", "").replace("_", "").upper()
        entries = dict(self.protective_stops or {}).items()
        # An exact broker-symbol entry wins over a legacy pair alias.
        for key, value in entries:
            if str(key).strip() == exact:
                return str(value or "").strip()
        for key, value in entries:
            key_text = str(key).strip()
            key_pair = normalise_pair_key(key_text)
            key_compact = key_text.replace("/", "").replace("-", "").replace("_", "").upper()
            if (wanted and key_pair == wanted) or (compact and key_compact == compact):
                return str(value or "").strip()
        return ""

    def stop_distance_for(self, pair: Any) -> tuple[Decimal, str] | None:
        return parse_stop_distance(self.stop_text_for(pair))

    def protective_stop_view(self) -> dict[str, str]:
        result: dict[str, str] = {}
        exact_broker_symbol = str(self.broker_symbol or "").strip()
        for key, value in dict(self.protective_stops or {}).items():
            key_text = str(key).strip()
            pair = normalise_pair_key(key_text)
            if key_text and key_text == exact_broker_symbol:
                result[key_text] = str(value or "").strip()
            elif pair:
                result[pair] = str(value or "").strip()
        return result

    def mode_label(self) -> str:
        return {
            MT5ExecutionMode.DISABLED.value: "disabled",
            MT5ExecutionMode.OBSERVE_ONLY.value: "observe_only",
            MT5ExecutionMode.TRADING_ENABLED.value: "trading_enabled",
        }.get(self.mode_value, "invalid")

    def assert_trading_allowed(self) -> None:
        if not self.validate().valid:
            raise MT5SettingsError("mt5_settings_invalid")
        if not self.trading_enabled:
            raise MT5TradingNotAuthorised("mt5_trading_not_enabled", "local profile is not trading-enabled")


class MT5SettingsError(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = str(reason)
        self.detail = str(detail)
        super().__init__(self.reason if not self.detail else f"{self.reason}: {self.detail}")


class MT5TradingNotAuthorised(MT5SettingsError):
    """The local profile never granted trading capability."""


class MT5SettingsFileError(MT5SettingsError):
    """The profile file is missing, malformed, or contains unsafe keys."""


_SECRET_KEY_FRAGMENTS = (
    "password", "passwd", "secret", "token", "apikey", "api_key", "credential", "vault",
)
_ALLOWED_KEYS = {
    "terminal_path",
    "server",
    "account_login",
    "mode",
    "symbol_suffix",
    "broker_symbol",
    "order_volume",
    "max_loss_per_trade",
    "max_daily_loss",
    "cost_allowance",
    "max_open_positions",
    "max_symbol_volume",
    "max_quote_age_seconds",
    "exit_policy",
    "take_profit_points",
    "exit_policy_reviewed",
    "emergency_stop_enabled",
    "use_existing_session",
    "declared_account_currency",
    "declared_leverage",
    "magic",
    "deviation_points",
    "max_price_drift_points",
    "protective_stops",
    "protective_stop_points",
    "timeout_ms",
    "reviewed_account",
    "reviewed_spec_version",
    "note",
}


def check_document_keys(document: Mapping[str, Any]) -> None:
    for key in document:
        lowered = str(key).lower()
        if any(fragment in lowered for fragment in _SECRET_KEY_FRAGMENTS):
            raise MT5SettingsFileError("mt5_settings_file_contains_secret", "credential-shaped key")
        if lowered not in _ALLOWED_KEYS:
            raise MT5SettingsFileError("mt5_settings_file_unknown_key", "unsupported key")


def _stops_from_document(document: Mapping[str, Any]) -> dict[str, str]:
    raw = document.get("protective_stops")
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise MT5SettingsFileError("mt5_settings_file_invalid", "protective stops")
    return {str(key): str(value if value is not None else "") for key, value in raw.items()}


def settings_from_document(document: Mapping[str, Any]) -> MT5Settings:
    check_document_keys(document)
    # Imported lazily to keep the profile module independent of the workstation
    # import graph.  The binding validator is also used by the launch/worker.
    from ..workstation.review_binding import account_binding_from_document

    try:
        raw_reviewed_account = document.get("reviewed_account", {})
        if raw_reviewed_account is None:
            raw_reviewed_account = {}
        reviewed_account = account_binding_from_document(raw_reviewed_account)
        reviewed_spec = document.get("reviewed_spec_version", "")
        if reviewed_spec is None:
            reviewed_spec = ""
        if not isinstance(reviewed_spec, str):
            raise ValueError("reviewed_spec_version_must_be_text")
    except ValueError as exc:
        raise MT5SettingsFileError("mt5_settings_file_invalid", str(exc)) from exc
    try:
        settings = MT5Settings(
            terminal_path=str(document.get("terminal_path", "")),
            server=str(document.get("server", "")),
            account_login=int(document.get("account_login", 0) or 0),
            mode=MT5ExecutionMode(str(document.get("mode", "OBSERVE_ONLY")).upper()),
            symbol_suffix=str(document.get("symbol_suffix", "") or ""),
            broker_symbol=str(document.get("broker_symbol", "") or ""),
            order_volume=str(document.get("order_volume", "") or ""),
            max_loss_per_trade=str(document.get("max_loss_per_trade", "") or ""),
            max_daily_loss=str(document.get("max_daily_loss", "") or ""),
            cost_allowance=str(document.get("cost_allowance", "") or ""),
            max_open_positions=str(document.get("max_open_positions", "") or ""),
            max_symbol_volume=str(document.get("max_symbol_volume", "") or ""),
            max_quote_age_seconds=str(document.get("max_quote_age_seconds", "") or ""),
            exit_policy=str(document.get("exit_policy", "") or "").upper(),
            take_profit_points=str(document.get("take_profit_points", "") or ""),
            exit_policy_reviewed=document.get("exit_policy_reviewed", False),
            emergency_stop_enabled=document.get("emergency_stop_enabled", False),
            use_existing_session=document.get("use_existing_session", True),
            declared_account_currency=(str(document["declared_account_currency"]).upper() if document.get("declared_account_currency") else None),
            declared_leverage=(int(document["declared_leverage"]) if document.get("declared_leverage") is not None else None),
            magic=int(document.get("magic", 26081001) or 0),
            deviation_points=int(document.get("deviation_points", 10) or 0),
            max_price_drift_points=int(document.get("max_price_drift_points", 20) or 0),
            protective_stops=_stops_from_document(document),
            protective_stop_points=int(document.get("protective_stop_points", 0) or 0),
            timeout_ms=int(document.get("timeout_ms", 60_000) or 0),
            reviewed_account=reviewed_account,
            reviewed_spec_version=reviewed_spec,
        )
    except (TypeError, ValueError) as exc:
        raise MT5SettingsFileError("mt5_settings_file_invalid", type(exc).__name__) from exc
    validation = settings.validate()
    if not validation.valid:
        raise MT5SettingsFileError("mt5_settings_invalid", validation.reason)
    return settings


def mt5_settings_document(settings: MT5Settings) -> dict[str, Any]:
    """Serialize a validated non-secret profile without revealing a password path."""

    return {
        "terminal_path": settings.terminal_path,
        "server": settings.server,
        "account_login": settings.account_login,
        "mode": settings.mode_value,
        "symbol_suffix": settings.symbol_suffix,
        "broker_symbol": settings.broker_symbol,
        "order_volume": settings.order_volume,
        "max_loss_per_trade": settings.max_loss_per_trade,
        "max_daily_loss": settings.max_daily_loss,
        "cost_allowance": settings.cost_allowance,
        "max_open_positions": settings.max_open_positions,
        "max_symbol_volume": settings.max_symbol_volume,
        "max_quote_age_seconds": settings.max_quote_age_seconds,
        "exit_policy": settings.exit_policy,
        "take_profit_points": settings.take_profit_points,
        "exit_policy_reviewed": settings.exit_policy_reviewed,
        "emergency_stop_enabled": settings.emergency_stop_enabled,
        "use_existing_session": True,
        "declared_account_currency": settings.declared_account_currency,
        "declared_leverage": settings.declared_leverage,
        "magic": settings.magic,
        "deviation_points": settings.deviation_points,
        "max_price_drift_points": settings.max_price_drift_points,
        "protective_stops": settings.protective_stop_view(),
        "protective_stop_points": settings.protective_stop_points,
        "timeout_ms": settings.timeout_ms,
        "reviewed_account": dict(settings.reviewed_account),
        "reviewed_spec_version": settings.reviewed_spec_version,
        "note": "No credential belongs in this file. AXIOM attaches only to the selected terminal's existing signed-in account.",
    }


def write_settings_file(path: str | Path, settings: MT5Settings) -> dict[str, Any]:
    """Atomically write an explicitly confirmed non-secret profile.

    Invalid settings fail before a temporary file is created. A write error leaves
    the prior user-owned document in place.
    """

    if not isinstance(settings, MT5Settings) or not settings.validate().valid:
        raise MT5SettingsFileError("mt5_settings_invalid")
    candidate = mt5_settings_document(settings)
    settings_from_document(candidate)
    location = Path(path)
    try:
        location.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MT5SettingsFileError("mt5_settings_file_unwritable", type(exc).__name__) from exc
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", prefix=location.name + ".", suffix=".tmp", dir=str(location.parent),
            delete=False, encoding="utf-8",
        ) as stream:
            temporary = Path(stream.name)
            json.dump(candidate, stream, indent=2)
            stream.write("\n")
        temporary.replace(location)
    except OSError as exc:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise MT5SettingsFileError("mt5_settings_file_unwritable", type(exc).__name__) from exc
    return {
        "location": "<local-settings-file>",
        "server": settings.server,
        "account": mask_account_login(settings.account_login),
        "mode": settings.mode_value,
    }


def load_settings_file(path: str | Path) -> MT5Settings | None:
    """Read a profile without mutating it; return ``None`` if absent."""

    location = Path(path)
    if not location.exists():
        return None
    try:
        document = json.loads(location.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MT5SettingsFileError("mt5_settings_file_unreadable", type(exc).__name__) from exc
    if not isinstance(document, dict):
        raise MT5SettingsFileError("mt5_settings_file_not_an_object")
    return settings_from_document(document)


__all__ = [
    "MASKED_DISPLAY",
    "DEFAULT_STARTER_BROKER_SYMBOL",
    "MT5ExecutionMode",
    "MT5Settings",
    "MT5SettingsError",
    "MT5SettingsFileError",
    "MT5TradingNotAuthorised",
    "SETTINGS_FILE_NAME",
    "check_document_keys",
    "load_settings_file",
    "mask_account_login",
    "mt5_settings_document",
    "normalise_pair_key",
    "parse_stop_distance",
    "settings_from_document",
    "write_settings_file",
]
