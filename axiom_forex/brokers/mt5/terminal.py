"""Terminal/session handling for the official MetaTrader 5 Python integration.

The ``MetaTrader5`` package is an *optional* dependency and is never imported at
module load: the adapter receives the module object (production passes
:func:`import_mt5`; tests pass a fake).  Every call into it is wrapped so that a
missing function, a wrong-shaped result, or a terminal error becomes a typed
refusal instead of an exception escaping the trading path.

Nothing here sends or modifies an order. It reads terminal status, symbols, and
market data; its attach-only primitive reads a selected already-running terminal
without credentials or account mutation so Setup can confirm that existing
identity before writing a profile.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from os import name as _os_name
from types import MappingProxyType
from typing import Any, Callable, Iterable, Mapping, Sequence

from ...live.instruments import CurrencyPairSpec
from ...live.market import ForexQuote

from ...config.mt5 import MT5Settings, mask_account_login


# -- bounded API diagnostics -------------------------------------------------
#
# ``last_error()`` belongs to an external compiled module.  Its description is
# useful to a local operator, but it is not a safe browser/log value: versions of
# the terminal have included executable paths and an implementation could include
# arbitrary text.  Keep the only rendered form intentionally small and redact
# the few shapes that could name a machine, account, or secret.  The numeric code
# is surfaced independently, so a redacted description does not hide the useful
# API evidence.

_MT5_ERROR_TEXT_LIMIT = 180
_MT5_ERROR_CODE_MIN = -2_147_483_648
_MT5_ERROR_CODE_MAX = 2_147_483_647
_MT5_URL_RE = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s,;]+")
_MT5_EMAIL_RE = re.compile(r"(?i)\b[^\s@,;]+@[^\s@,;]+\b")
# Keep the path matcher deliberately greedy until a quote/newline.  Over-redacting
# a trailing fragment is preferable to leaving even part of a Windows path (which
# may contain spaces) in a browser or workstation console.
_MT5_WINDOWS_PATH_RE = re.compile(r'''(?i)(?:[a-z]:[\\/]|\\\\)[^"'\r\n]*''')
_MT5_POSIX_PATH_RE = re.compile(r'''(?<![a-z0-9_.-])/(?:[^"'\r\n]*)''')
_MT5_SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(?:password|pass|passphrase|passcode|pwd|secret|token|credential|login|account)\b"
    r"(?:\s*(?:=|:|is)\s*|\s+)(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
_MT5_LONG_NUMBER_RE = re.compile(r"\d{5,}")
_MT5_SPACE_RE = re.compile(r"\s+")

#: Generic categories documented by the official package's public result
#: constants.  They are intentionally API-level categories only: no code here
#: infers a terminal identity, account, broker state, or Windows root cause.
_MT5_ERROR_CATEGORIES: dict[int, tuple[str, str]] = {
    -10003: ("internal_initialization_failure", "internal initialization failure"),
    -10004: ("internal_connection_failure", "internal connection failure"),
    -10005: ("internal_timeout", "internal timeout"),
}


def _bounded_mt5_error_code(value: Any) -> int:
    """Return one ordinary signed API result code, or ``0`` when malformed."""

    if isinstance(value, bool):
        return 0
    try:
        code = int(value)
    except Exception:
        return 0
    if _MT5_ERROR_CODE_MIN <= code <= _MT5_ERROR_CODE_MAX:
        return code
    return 0


def sanitize_mt5_error_text(value: Any) -> str:
    """Make external ``last_error`` text safe for a local UI or console.

    This is deliberately a lossy presentation value.  It normalizes whitespace,
    removes control/non-ASCII characters, redacts URL/email/path/secret-shaped
    fragments and long numeric identifiers, and caps the result.  It must never
    be used as a machine-readable protocol value.
    """

    if value is None:
        return ""
    try:
        text = str(value)
    except Exception:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(
        character if character.isascii() and character.isprintable() else " "
        for character in text
    )
    text = _MT5_SECRET_ASSIGNMENT_RE.sub("[redacted]", text)
    text = _MT5_URL_RE.sub("[address]", text)
    text = _MT5_EMAIL_RE.sub("[address]", text)
    text = _MT5_WINDOWS_PATH_RE.sub("[path]", text)
    text = _MT5_POSIX_PATH_RE.sub("[path]", text)
    text = _MT5_LONG_NUMBER_RE.sub("[number]", text)
    # Keep the final presentation vocabulary deliberately narrow.  In
    # particular, do not retain quotes, equals signs, slashes, or backslashes
    # that could carry a raw path or secret-shaped assignment missed above.
    text = "".join(
        character
        if character.isalnum() or character in " .,:;()[]_-"
        else " "
        for character in text
    )
    text = _MT5_SPACE_RE.sub(" ", text).strip(" .")
    if len(text) <= _MT5_ERROR_TEXT_LIMIT:
        return text
    return text[: _MT5_ERROR_TEXT_LIMIT - 3].rstrip() + "..."


@dataclass(frozen=True)
class MT5FailureDiagnostic:
    """Safe evidence from one rejected official-MT5 API operation."""

    operation: str
    code: int
    category: str
    category_label: str
    message: str

    def audit_view(self) -> dict[str, Any]:
        return {
            "operation": self.operation,
            "code": self.code,
            "category": self.category,
            "category_label": self.category_label,
            "message": self.message,
        }


def mt5_failure_diagnostic(operation: str, code: Any, text: Any) -> MT5FailureDiagnostic:
    """Build safe, generic diagnostic evidence without guessing a root cause."""

    safe_code = _bounded_mt5_error_code(code)
    category, category_label = _MT5_ERROR_CATEGORIES.get(
        safe_code,
        ("unclassified", "no documented generic category"),
    )
    try:
        operation_name = str(operation)
    except Exception:
        operation_name = "operation"
    return MT5FailureDiagnostic(
        operation=operation_name if operation_name == "initialize" else "operation",
        code=safe_code,
        category=category,
        category_label=category_label,
        message=sanitize_mt5_error_text(text),
    )


# -- constants from the official integration --------------------------------
# Declared locally so a fake module (tests) never has to reproduce them, and so
# a newer module cannot silently change their meaning.

ACCOUNT_TRADE_MODE_DEMO = 0
ACCOUNT_TRADE_MODE_CONTEST = 1
ACCOUNT_TRADE_MODE_REAL = 2

#: Account modes AXIOM can name.  Anything else is ``UNCONFIRMED``: a terminal
#: answer we cannot interpret is never assumed to be demo (or real).
ACCOUNT_MODE_NAMES = {
    ACCOUNT_TRADE_MODE_DEMO: "DEMO",
    ACCOUNT_TRADE_MODE_CONTEST: "CONTEST",
    ACCOUNT_TRADE_MODE_REAL: "REAL",
}
ACCOUNT_MODE_UNCONFIRMED = "UNCONFIRMED"

# Timestamp domains are evidence, not a formatting preference.  In particular,
# the Python ``symbol_info_tick`` and ``history_deals_get`` pages do not state
# the UTC guarantee given by the copy-tick/copy-rate pages.  A raw result must
# carry an explicit UTC basis before it can be used for freshness or a UTC day
# window.  The official module has no such field, so its basis stays unknown.
TIME_BASIS_UTC = "UTC"
TIME_BASIS_UNCONFIRMED = "UNCONFIRMED"


def _integer_enum(value: Any) -> int | None:
    """Parse an actual integer enum without bool/float/null coercion."""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
        try:
            return int(value.strip(), 10)
        except (TypeError, ValueError, OverflowError):
            return None
    return None


def account_mode_name(trade_mode: Any) -> str:
    """Map the broker's ``trade_mode`` to a name, or say it is unconfirmed."""

    parsed = _integer_enum(trade_mode)
    if parsed is None:
        return ACCOUNT_MODE_UNCONFIRMED
    return ACCOUNT_MODE_NAMES.get(parsed, ACCOUNT_MODE_UNCONFIRMED)

ACCOUNT_MARGIN_MODE_RETAIL_NETTING = 0
ACCOUNT_MARGIN_MODE_EXCHANGE = 1
ACCOUNT_MARGIN_MODE_RETAIL_HEDGING = 2

SYMBOL_TRADE_MODE_DISABLED = 0
SYMBOL_TRADE_MODE_LONGONLY = 1
SYMBOL_TRADE_MODE_SHORTONLY = 2
SYMBOL_TRADE_MODE_CLOSEONLY = 3
SYMBOL_TRADE_MODE_FULL = 4

# Numeric ENUM_SYMBOL_CALC_MODE compatibility values, checked against the
# official MetaTrader5 Python package constants.  Textual enum names are
# preferred where available; unknown numeric modes fail closed rather than
# becoming a CFD or an inferred currency pair/sector.
SYMBOL_CALC_MODE_FOREX = 0
SYMBOL_CALC_MODE_FUTURES = 1
SYMBOL_CALC_MODE_CFD = 2
SYMBOL_CALC_MODE_CFDINDEX = 3
SYMBOL_CALC_MODE_CFDLEVERAGE = 4
SYMBOL_CALC_MODE_FOREX_NO_LEVERAGE = 5
SYMBOL_CALC_MODE_EXCH_STOCKS = 32
SYMBOL_CALC_MODE_EXCH_FUTURES = 33
SYMBOL_CALC_MODE_EXCH_OPTIONS = 34
SYMBOL_CALC_MODE_EXCH_OPTIONS_MARGIN = 36
SYMBOL_CALC_MODE_EXCH_BONDS = 37
SYMBOL_CALC_MODE_EXCH_STOCKS_MOEX = 38
SYMBOL_CALC_MODE_EXCH_BONDS_MOEX = 39
SYMBOL_CALC_MODE_SERV_COLLATERAL = 64
SYMBOL_CALC_MODE_NAMES = {
    SYMBOL_CALC_MODE_FOREX: "FOREX",
    SYMBOL_CALC_MODE_FUTURES: "FUTURES",
    SYMBOL_CALC_MODE_CFD: "CFD",
    SYMBOL_CALC_MODE_CFDINDEX: "CFD_INDEX",
    SYMBOL_CALC_MODE_CFDLEVERAGE: "CFD_LEVERAGE",
    SYMBOL_CALC_MODE_FOREX_NO_LEVERAGE: "FOREX_NO_LEVERAGE",
    SYMBOL_CALC_MODE_EXCH_STOCKS: "EXCH_STOCKS",
    SYMBOL_CALC_MODE_EXCH_FUTURES: "EXCH_FUTURES",
    SYMBOL_CALC_MODE_EXCH_OPTIONS: "EXCH_OPTIONS",
    SYMBOL_CALC_MODE_EXCH_OPTIONS_MARGIN: "EXCH_OPTIONS_MARGIN",
    SYMBOL_CALC_MODE_EXCH_BONDS: "EXCH_BONDS",
    SYMBOL_CALC_MODE_EXCH_STOCKS_MOEX: "EXCH_STOCKS_MOEX",
    SYMBOL_CALC_MODE_EXCH_BONDS_MOEX: "EXCH_BONDS_MOEX",
    SYMBOL_CALC_MODE_SERV_COLLATERAL: "SERV_COLLATERAL",
}
SYMBOL_TRADE_EXECUTION_NAMES = {
    0: "Request",
    1: "Instant",
    2: "Market",
    3: "Exchange",
}
# Keep the old public name for callers while using the complete enum map for
# explicit non-CFD classifications as well.
CFD_CALC_MODE_NAMES = SYMBOL_CALC_MODE_NAMES


def _calculation_text(value: Any) -> str:
    text = str(value).strip().upper().replace("-", "_").replace(" ", "_")
    if text.startswith("SYMBOL_CALC_MODE_"):
        text = text.removeprefix("SYMBOL_CALC_MODE_")
    return {
        "CONTRACT_FOR_DIFFERENCE": "CFD",
        "CFDINDEX": "CFD_INDEX",
        "CFDLEVERAGE": "CFD_LEVERAGE",
    }.get(text, text)

COPY_TICKS_ALL = 0
COPY_TICKS_INFO = 1

#: AXIOM timeframe label -> MT5 ``TIMEFRAME_*`` value and its duration.
TIMEFRAMES: dict[str, tuple[int, int]] = {
    "1m": (1, 60),
    "5m": (5, 300),
    "15m": (15, 900),
    "30m": (30, 1800),
    "1h": (16385, 3600),
    "4h": (16388, 14400),
    "1d": (16408, 86400),
    "1w": (32769, 604800),
    "1mn": (49153, 2592000),
}


class MT5Error(Exception):
    """Base class: a typed refusal from the MT5 integration."""

    def __init__(
        self,
        reason: str,
        detail: str = "",
        *,
        diagnostic: MT5FailureDiagnostic | None = None,
    ):
        self.reason = reason
        self.detail = detail
        #: Optional safe evidence from the official API.  It is present only
        #: when this wrapper created it from bounded ``last_error()`` values.
        self.diagnostic = diagnostic
        super().__init__(reason if not detail else f"{reason}: {detail}")


class MT5ModuleUnavailable(MT5Error):
    """The ``MetaTrader5`` package is not importable in this interpreter."""


class MT5TerminalUnavailable(MT5Error):
    """The terminal could not be initialised (missing, wrong build, refused)."""


class MT5NotConnected(MT5Error):
    """A call needed a live terminal session, and there is none."""


class MT5DataRefused(MT5Error):
    """Market data was missing, malformed, or from an unconfigured symbol."""


def import_mt5() -> Any:
    """Import the official package, or say precisely why it is missing."""

    try:  # optional dependency
        import MetaTrader5 as mt5  # type: ignore[import-not-found]
    except Exception as exc:  # ImportError, or a broken install
        raise MT5ModuleUnavailable(
            "metatrader5_package_not_installed", type(exc).__name__
        ) from exc
    return mt5


def _reported_field_names(value: Any) -> tuple[str, ...]:
    """Names actually supplied by an MT5 result, for fail-closed binding reads."""

    if value is None:
        return ()
    if isinstance(value, Mapping):
        return tuple(str(item) for item in value)
    fields = getattr(value, "_fields", None)
    if fields is not None:
        return tuple(str(item) for item in fields)
    try:
        return tuple(str(item) for item in vars(value))
    except TypeError:
        return ()


def _field(value: Any, name: str, default: Any = None) -> Any:
    """Read a named field from a namedtuple, dict, or attribute object."""

    if value is None:
        return default
    if isinstance(value, Mapping):
        return value.get(name, default)
    if hasattr(value, name):
        return getattr(value, name)
    try:
        return value[name]
    except Exception:
        return default


def _timestamp_basis(value: Any) -> str:
    """Return a bounded, explicit timestamp-domain label.

    Missing, null, non-string, and arbitrary values are all unconfirmed.  Do
    not infer UTC from an epoch number or from another MT5 API's documentation.
    """

    if not isinstance(value, str):
        return TIME_BASIS_UNCONFIRMED
    label = value.strip().upper()
    return label if label in {TIME_BASIS_UTC, "SERVER_LOCAL", "LOCAL"} else TIME_BASIS_UNCONFIRMED


_MISSING = object()


def _module_timestamp_basis(module: Any) -> str:
    """Read explicit timestamp evidence supplied by an injected module.

    The official MetaTrader5 module does not define this attribute.  Test
    doubles may declare it to describe their own fixture records; absence is
    never promoted to UTC for the raw tick/history APIs.
    """

    try:
        value = getattr(module, "timestamp_basis", None)
    except Exception:
        return TIME_BASIS_UNCONFIRMED
    return _timestamp_basis(value)


def _resolve_timestamp_basis(module: Any, record: Any, *, documented_utc: bool = False) -> str:
    """Resolve raw response evidence without inventing a broker offset.

    ``documented_utc`` is used only for copy_ticks_range/copy_rates_range,
    whose official pages explicitly describe their returned data as UTC.
    For other APIs, a missing declaration remains unconfirmed.  An explicit
    per-record basis can supply evidence when the module has none, but two
    different known bases (or a malformed explicit basis) are refused.
    """

    metadata_error = False
    try:
        raw_module_basis = getattr(module, "timestamp_basis", _MISSING)
    except Exception:
        # A broken metadata property is not permission to use the copy-API
        # default or to promote a raw response to UTC.
        raw_module_basis = None
        metadata_error = True
    if metadata_error:
        return TIME_BASIS_UNCONFIRMED
    if raw_module_basis is _MISSING:
        response_basis = TIME_BASIS_UTC if documented_utc else TIME_BASIS_UNCONFIRMED
    else:
        response_basis = _timestamp_basis(raw_module_basis)
    raw_record_basis = _field(record, "time_basis", _MISSING)
    if raw_record_basis is _MISSING:
        return response_basis
    record_basis = _timestamp_basis(raw_record_basis)
    if record_basis == TIME_BASIS_UNCONFIRMED:
        return TIME_BASIS_UNCONFIRMED
    if response_basis != TIME_BASIS_UNCONFIRMED and response_basis != record_basis:
        return TIME_BASIS_UNCONFIRMED
    return record_basis


def _sequence(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        return []
    try:
        return list(value)
    except TypeError:
        return []


def quote_age_seconds(now: Any, timestamp: Any) -> float:
    """Return ``now - timestamp`` for timezone-aware datetime values.

    This function does not establish a broker timestamp's domain.  Callers must
    first prove UTC evidence through the relevant MT5 API; naive and numeric
    inputs are refused instead of being silently labelled UTC here.
    """

    def aware_utc(value: Any, name: str) -> datetime:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"{name}_time_basis_unconfirmed")
        try:
            return value.astimezone(timezone.utc)
        except (OverflowError, ValueError) as exc:
            raise ValueError(f"invalid_{name}_timestamp") from exc

    current = aware_utc(now, "now")
    quoted = aware_utc(timestamp, "quote")
    return (current - quoted).total_seconds()


def _utc(value: Any) -> datetime | None:
    """Convert a value already labelled UTC, without proving its source domain.

    Numeric values are interpreted as Unix epoch seconds and naive datetimes
    are labelled UTC only for compatibility with already-normalized records.
    Broker-facing callers must establish the source basis before calling this
    helper for a safety decision; no broker offset is inferred or applied.
    """

    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(
            tzinfo=timezone.utc
        )
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _strict_history_window(start: datetime, end: datetime, reason: str) -> tuple[datetime, datetime]:
    if (
        not isinstance(start, datetime)
        or not isinstance(end, datetime)
        or start.tzinfo is None
        or end.tzinfo is None
        or start.utcoffset() != timedelta(0)
        or end.utcoffset() != timedelta(0)
        or start >= end
    ):
        raise MT5DataRefused(reason)
    return start, end


def _strict_history_sequence(value: Any, reason: str) -> list[Any]:
    """Materialize a history response without confusing failure with empty data."""

    if value is None or isinstance(value, (str, bytes)):
        raise MT5DataRefused(reason)
    try:
        return list(value)
    except Exception as exc:
        raise MT5DataRefused(reason) from exc


def _strict_time_msc(value: Any, reason: str) -> int | None:
    """Read an optional integral MT5 millisecond timestamp without truncation."""

    if value is None:
        return None
    number = _decimal(value)
    if number is None or number != number.to_integral_value():
        raise MT5DataRefused(reason)
    result = int(number)
    if result <= 0:
        raise MT5DataRefused(reason)
    return result


def _strict_history_timestamp(
    entry: Any,
    *,
    start: datetime,
    end: datetime,
    reason: str,
    boundary_grace_seconds: int = 0,
) -> tuple[datetime, int | None]:
    """Return a UTC timestamp and optional milliseconds for a strict row."""

    when = _utc(_field(entry, "time"))
    if when is None:
        raise MT5DataRefused(reason)
    milliseconds = _strict_time_msc(_field(entry, "time_msc"), reason)
    if milliseconds is not None:
        # MqlTick/MqlRates time is seconds; time_msc is epoch milliseconds.
        # A disagreement is not permission to choose one silently.
        if int(when.timestamp()) != milliseconds // 1000:
            raise MT5DataRefused(reason)
        try:
            when = datetime.fromtimestamp(milliseconds / 1000, tz=timezone.utc)
        except (OverflowError, OSError, ValueError) as exc:
            raise MT5DataRefused(reason) from exc
    # MT5 copy_*_range accepts an inclusive date_to.  Tick responses can also
    # carry milliseconds within that final second; the exporter filters the
    # whole boundary afterward.  Rates use no grace because their open time is
    # a whole-minute timestamp.
    boundary = end + timedelta(seconds=boundary_grace_seconds)
    if when < start or when > boundary:
        raise MT5DataRefused(reason)
    return when, milliseconds


def _strict_history_flags(value: Any, reason: str) -> int | None:
    if value is None:
        return None
    number = _decimal(value)
    if number is None or number != number.to_integral_value():
        raise MT5DataRefused(reason)
    return int(number)


#: The specification fields the symbol catalogue needs.  ``symbols_get`` returns
#: all of them in one call, so nothing has to be read one symbol at a time.
#: ``workstation/symbols.py`` keeps its own copy of the subset it renders; the two
#: must agree on the currency legs, which is asserted by a test.
SYMBOL_SPEC_FIELDS: tuple[str, ...] = (
    "description",
    "currency_base",
    "currency_profit",
    "digits",
    "point",
    "trade_contract_size",
    "trade_mode",
    "volume_min",
    "volume_step",
    "volume_max",
)


def _mapping_of(value: Any) -> Mapping[str, Any]:
    """A symbol record's fields as a mapping, from a namedtuple, dict or object."""

    if isinstance(value, str) or value is None:
        return {}
    if isinstance(value, Mapping):
        return value
    fields = getattr(value, "_asdict", None)
    if callable(fields):
        try:
            mapping = fields()
        except Exception:
            mapping = None
        if isinstance(mapping, Mapping):
            return mapping
    return {
        field: getattr(value, field)
        for field in SYMBOL_SPEC_FIELDS
        if hasattr(value, field)
    }


def _raw_mapping(value: Any) -> dict[str, Any]:
    """Retain the fields a fake or broker actually returned.

    ``MT5SymbolInfo`` has a small typed view for the execution path, while the
    review also needs to know which optional fields were absent.  Keeping the
    raw mapping (rather than only raw key names) lets those facts be displayed
    without turning absent values into zero or empty-string defaults.
    """

    if value is None or isinstance(value, (str, bytes)):
        return {}
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    as_dict = getattr(value, "_asdict", None)
    if callable(as_dict):
        try:
            mapping = as_dict()
        except Exception:
            mapping = None
        if isinstance(mapping, Mapping):
            return {str(key): item for key, item in mapping.items()}
    if hasattr(value, "__dict__"):
        return {str(key): item for key, item in vars(value).items()}
    return {}


def _first_field(value: Any, names: Iterable[str], default: Any = None) -> Any:
    for name in names:
        item = _field(value, name, None)
        if item is not None:
            return item
    return default


def _integer_or_text(value: Any) -> Any:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return str(value)


def _filling_mask_from_text(value: Any) -> int | None:
    """Translate only explicit filling labels; never guess an unknown policy."""

    if value is None:
        return None
    text = str(value).upper()
    mask = 0
    if "FILL OR KILL" in text or re.search(r"\bFOK\b", text):
        mask |= 1
    if "IMMEDIATE OR CANCEL" in text or re.search(r"\bIOC\b", text):
        mask |= 2
    if "PASSIVE" in text or re.search(r"\bBOC\b", text):
        mask |= 4
    return mask or None


def _decimal(value: Any, default: Decimal | None = None) -> Decimal | None:
    if value is None:
        return default
    try:
        result = Decimal(str(value))
    except Exception:
        return default
    return result if result.is_finite() else default


@dataclass(frozen=True)
class MT5SymbolInfo:
    """The broker's own symbol specification, exactly as reported.

    The typed fields cover the existing FX path.  The additional fields retain
    explicit CFD/classification and contract metadata without treating a
    missing value as zero.  ``raw_values`` is internal evidence used by review;
    it is not automatically exposed as a browser payload.
    """

    name: str
    description: str
    digits: int
    point: Decimal
    trade_contract_size: Decimal
    volume_min: Decimal
    volume_max: Decimal
    volume_step: Decimal
    currency_base: str
    currency_profit: str
    currency_margin: str | None
    trade_mode: int
    filling_mask: int
    spread: int
    stops_level: int
    freeze_level: int
    bid: Decimal | None
    ask: Decimal | None
    time: datetime | None
    raw_keys: tuple[str, ...] = ()
    #: Overnight financing, exactly as the terminal reports it.  ``swap_mode``
    #: says how to read the two numbers; ``None`` means the terminal did not
    #: publish them, which is recorded rather than defaulted to zero.
    swap_long: Decimal | None = None
    swap_short: Decimal | None = None
    swap_mode: Any = None
    swap_rollover3days: Any = None
    calculation: Any = None
    sector: Any = None
    tick_size: Decimal | None = None
    tick_value: Decimal | None = None
    trade_calc_mode: Any = None
    trade_tick_size: Decimal | None = None
    trade_tick_value: Decimal | None = None
    trade_tick_value_profit: Decimal | None = None
    trade_tick_value_loss: Decimal | None = None
    execution: Any = None
    filling: str | None = None
    commission: Any = None
    commission_min: Any = None
    swap_type: Any = None
    swap_basis: Any = None
    friday_multiplier: Any = None
    raw_values: Mapping[str, Any] = field(default_factory=dict)
    #: UTC is retained only when the source explicitly supplies that basis.
    time_basis: str = TIME_BASIS_UNCONFIRMED

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw_values", MappingProxyType(dict(self.raw_values)))

    @property
    def tradable(self) -> bool:
        return self.trade_mode == SYMBOL_TRADE_MODE_FULL

    def audit_view(self) -> dict[str, Any]:
        return {
            "symbol": self.name,
            "description": self.description,
            "digits": self.digits,
            "point": self.point,
            "trade_contract_size": self.trade_contract_size,
            "volume_min": self.volume_min,
            "volume_max": self.volume_max,
            "volume_step": self.volume_step,
            "currency_base": self.currency_base,
            "currency_profit": self.currency_profit,
            "currency_margin": self.currency_margin,
            "trade_mode": self.trade_mode,
            "trade_mode_name": symbol_trade_mode_name(self.trade_mode),
            "filling_mask": self.filling_mask,
            "stops_level": self.stops_level,
            "freeze_level": self.freeze_level,
            "swap_long": str(self.swap_long) if self.swap_long is not None else "",
            "swap_short": str(self.swap_short) if self.swap_short is not None else "",
            "swap_mode": self.swap_mode,
            "swap_rollover3days": self.swap_rollover3days,
            "calculation": self.calculation,
            "sector": self.sector,
            "tick_size": self.tick_size,
            "tick_value": self.tick_value,
            "trade_calc_mode": self.trade_calc_mode,
            "trade_tick_size": self.trade_tick_size,
            "trade_tick_value": self.trade_tick_value,
            "trade_tick_value_profit": self.trade_tick_value_profit,
            "trade_tick_value_loss": self.trade_tick_value_loss,
            "execution": self.execution,
            "filling": self.filling,
            "commission": self.commission,
            "commission_min": self.commission_min,
            "swap_type": self.swap_type,
            "swap_basis": self.swap_basis,
            "friday_multiplier": self.friday_multiplier,
            "time_basis": self.time_basis,
            "source": "mt5_symbol_info",
        }


def symbol_trade_mode_name(mode: int) -> str:
    return {
        SYMBOL_TRADE_MODE_DISABLED: "DISABLED",
        SYMBOL_TRADE_MODE_LONGONLY: "LONG_ONLY",
        SYMBOL_TRADE_MODE_SHORTONLY: "SHORT_ONLY",
        SYMBOL_TRADE_MODE_CLOSEONLY: "CLOSE_ONLY",
        SYMBOL_TRADE_MODE_FULL: "FULL",
    }.get(int(mode), f"UNKNOWN_{mode}")


def _calculation_parts(value: Any) -> tuple[str, bool, bool]:
    """Return ``(name, is_numeric, is_generic_text)`` for one raw value."""

    try:
        numeric = int(value)
    except (TypeError, ValueError):
        numeric = None
    if numeric is not None and str(value).strip() == str(numeric):
        return SYMBOL_CALC_MODE_NAMES.get(numeric, f"UNKNOWN_{numeric}"), True, False
    text = _calculation_text(value)
    original = str(value).strip().upper().replace("-", "_").replace(" ", "_")
    return text, False, original in {"CFD", "CONTRACT_FOR_DIFFERENCE"} and text == "CFD"


def cfd_calculation_name(info: MT5SymbolInfo) -> str:
    """Return an explicitly reported CFD calculation name, or an empty/conflict marker.

    Numeric MT5 modes and textual aliases are accepted only when they agree.
    A generic operator label ``CFD`` may accompany one specific numeric CFD
    mode.  Two different specific modes, or a specific numeric mode and a
    conflicting textual label, remain an ambiguous refusal.
    """

    entries: list[tuple[str, bool, bool]] = []
    for value in (getattr(info, "trade_calc_mode", None), getattr(info, "calculation", None)):
        if value is not None and str(value).strip():
            entries.append(_calculation_parts(value))
    if not entries:
        return ""
    distinct = {entry[0] for entry in entries}
    if len(distinct) == 1:
        return entries[0][0]
    if len(entries) == 2:
        generic_text = [entry for entry in entries if entry[2]]
        specific_numeric = [
            entry
            for entry in entries
            if entry[1] and entry[0] in {"CFD_INDEX", "CFD_LEVERAGE"}
        ]
        if (
            len(generic_text) == 1
            and len(specific_numeric) == 1
            and generic_text[0][0] == "CFD"
            and specific_numeric[0][0] != generic_text[0][0]
        ):
            return "CFD"
    return "CONFLICT"


def cfd_sector_name(info: MT5SymbolInfo) -> str:
    """Return the explicitly reported sector/category text, never a name guess."""

    value = getattr(info, "sector", None)
    return "" if value is None else str(value).strip()


@dataclass(frozen=True)
class MT5Tick:
    symbol: str
    time: datetime
    bid: Decimal
    ask: Decimal
    last: Decimal | None
    volume: Decimal | None
    time_basis: str = TIME_BASIS_UNCONFIRMED
    #: Optional MT5 precision/sequence evidence.  These fields are populated by
    #: the strict historical reader; ordinary live quote aggregation remains
    #: second-based and does not invent a millisecond timestamp.
    time_msc: int | None = None
    flags: int | None = None


@dataclass(frozen=True)
class MT5TerminalStatus:
    """Terminal + account snapshot.  No secret and no balance guesswork."""

    connected: bool
    terminal_connected: bool
    trade_allowed: bool
    tradeapi_disabled: bool
    build: int
    company: str
    terminal_name: str
    path_configured: bool
    server: str
    account_login: int
    account_server: str
    account_name: str
    account_currency: str
    currency_digits: int
    trade_mode: int
    trade_mode_name: str
    account_mode: str
    account_mode_confirmed: bool
    margin_mode: int
    margin_mode_name: str
    leverage: int
    fifo_close: bool
    balance: Decimal | None
    equity: Decimal | None
    margin: Decimal | None
    margin_free: Decimal | None
    margin_level: Decimal | None
    margin_so_call: Decimal | None
    margin_so_so: Decimal | None
    error_code: int
    error_text: str
    module_version: str
    #: The process that answered, as the terminal reports it, and the folder it
    #: runs from.  Read only to confirm the session attached to the terminal the
    #: operator selected; neither value is a secret and neither is an account.
    terminal_pid: int = 0
    path: str = ""
    #: Raw result field names are retained only to distinguish an absent value
    #: from a reported zero/false.  They are not rendered or persisted.
    account_reported_fields: tuple[str, ...] = field(default_factory=tuple)
    terminal_reported_fields: tuple[str, ...] = field(default_factory=tuple)

    def audit_view(self) -> dict[str, Any]:
        return {
            "connected": self.connected,
            "terminal_connected": self.terminal_connected,
            "trade_allowed": self.trade_allowed,
            "tradeapi_disabled": self.tradeapi_disabled,
            "build": self.build,
            "company": self.company,
            "terminal_name": self.terminal_name,
            "path_configured": self.path_configured,
            "server": self.server,
            "account_login": mask_account_login(self.account_login),
            "account_server": self.account_server,
            "account_name": "<withheld>" if self.account_name else "",
            "account_currency": self.account_currency,
            "currency_digits": self.currency_digits,
            "trade_mode": self.trade_mode,
            "trade_mode_name": self.trade_mode_name,
            "account_mode": self.account_mode,
            "account_mode_confirmed": self.account_mode_confirmed,
            "margin_mode": self.margin_mode,
            "margin_mode_name": self.margin_mode_name,
            "leverage": self.leverage,
            "fifo_close": self.fifo_close,
            # Raw balance/equity/margin values are execution-account facts, not
            # browser/log/audit data. Consumers may report that they were withheld
            # but cannot reconstruct a brokerage balance from a status payload.
            "balance_reporting": "withheld",
            "error_code": self.error_code,
            "error_text": self.error_text,
            "module_version": self.module_version,
            "terminal_pid": self.terminal_pid,
            "path": "<local-terminal-path>" if self.path else "",
            "source": "mt5_terminal_info",
        }


@dataclass(frozen=True)
class MT5AttachTarget:
    """A path-only target for reading an already-open terminal identity.

    This is deliberately *not* a connection profile.  Before Setup has read and
    confirmed the account that MT5 already selected, there is no server/login
    identity AXIOM is allowed to declare or persist.  The object carries only
    the executable path and timeout needed for ``initialize(path=...)`` and can
    never be used by :meth:`MT5Terminal.connect` or a login method.
    """

    terminal_path: str
    timeout_ms: int = 60_000

    def validate(self):
        """Validate only the attach target, never invent an account identity."""

        # Reuse the profile's path/timeout validator with inert internal values.
        # Those values never leave this method, are never passed to MT5, and are
        # never a profile candidate; the returned result proves only that the
        # selected executable can be an already-running attach target.
        return MT5Settings(
            terminal_path=str(self.terminal_path or ""),
            server="AXIOM_ATTACH_ONLY",
            account_login=1,
            timeout_ms=self.timeout_ms,
        ).validate()


class MT5Terminal:
    """One terminal session, opened explicitly and never at import time."""

    def __init__(
        self,
        settings: MT5Settings | MT5AttachTarget,
        *,
        module: Any,
        clock: Any | None = None,
        process_lister: Callable[[], Iterable[Any]] | None = None,
    ):
        if module is None:
            raise MT5ModuleUnavailable("metatrader5_module_not_supplied")
        self.settings = settings
        self.module = module
        self.clock = clock
        #: Injected by the observation source in tests and used by the Windows
        #: guard before initialize(). ``None`` means the native Windows probe.
        self.process_lister = process_lister
        self._connected = False
        #: The executable path this session asked ``initialize`` for.
        self.selected_path = ""

    # -- lifecycle ------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._connected

    def _require_running_terminal(self) -> None:
        """Prove that initialize() cannot start a missing terminal.

        The official API may launch a terminal when asked to initialize an absent
        path.  AXIOM's Windows integration is intentionally already-running-only,
        so the central terminal wrapper repeats the observation source's check.
        On non-Windows the production MT5 integration is unsupported; leaving the
        native probe off there preserves fake-module unit tests unless they supply
        an explicit process list.
        """

        if self.process_lister is None and _os_name != "nt":
            return
        from .terminals import discovery_report, normalise_terminal_path

        report = discovery_report(
            configured_path=self.settings.terminal_path,
            process_lister=self.process_lister,
        )
        errors = tuple(report.get("errors") or ())
        if errors:
            first = errors[0]
            raise MT5TerminalUnavailable(
                str(getattr(first, "reason", "") or "mt5_terminal_probe_failed"),
                str(getattr(first, "detail", "") or ""),
            )
        wanted = normalise_terminal_path(self.settings.terminal_path)
        candidate = next(
            (
                item
                for item in tuple(report.get("candidates") or ())
                if normalise_terminal_path(getattr(item, "executable_path", "")) == wanted
            ),
            None,
        )
        if candidate is None or not getattr(candidate, "processes", ()):
            raise MT5TerminalUnavailable("mt5_terminal_not_running")
        if bool(getattr(candidate, "ambiguous", False)):
            raise MT5TerminalUnavailable("mt5_terminal_ambiguous")
        if not bool(getattr(candidate, "selectable", False)):
            raise MT5TerminalUnavailable("mt5_terminal_path_unavailable")

    @classmethod
    def attach_existing_session(
        cls,
        *,
        terminal_path: str,
        module: Any,
        timeout_ms: int = 60_000,
        clock: Any | None = None,
        process_lister: Callable[[], Iterable[Any]] | None = None,
    ) -> tuple["MT5Terminal", MT5TerminalStatus]:
        """Read the identity of one already-running terminal without login.

        Setup uses this only before an operator has confirmed a profile.  It
        proves the selected process, calls the official API's ``initialize``
        against that exact path, and reads the terminal's existing account.  It
        has no server/login/password argument and never invokes ``MT5.login``.
        The caller owns the returned terminal briefly and must disconnect it
        after its readback; it cannot call :meth:`connect` because its settings
        are path-only rather than a validated profile.
        """

        terminal = cls(
            MT5AttachTarget(terminal_path=str(terminal_path or ""), timeout_ms=timeout_ms),
            module=module,
            clock=clock,
            process_lister=process_lister,
        )
        try:
            status = terminal._connect_existing_terminal()
        except Exception:
            terminal.disconnect()
            raise
        return terminal, status

    def _connect_existing_terminal(self) -> MT5TerminalStatus:
        """Attach to the proven already-running process and read its identity.

        This internal primitive deliberately does *not* authenticate or choose an
        account. ``connect()`` applies the normal configured-identity check on
        top; :meth:`attach_existing_session` uses it for path-only Setup identity
        readback. Every supported path retains the same already-running and
        selected-path proof before ``initialize()``.
        """

        result = self.settings.validate()
        if not result.valid:
            raise MT5TerminalUnavailable("mt5_settings_invalid", result.reason)
        self._require_running_terminal()
        kwargs: dict[str, Any] = {"timeout": int(self.settings.timeout_ms)}
        try:
            initialized = self.module.initialize(self.settings.terminal_path, **kwargs)
        except Exception as exc:
            raise MT5TerminalUnavailable(
                "mt5_initialize_failed", type(exc).__name__
            ) from exc
        if not initialized:
            code, text = self._last_error()
            diagnostic = mt5_failure_diagnostic("initialize", code, text)
            detail = f"{diagnostic.code}:{diagnostic.message}"
            raise MT5TerminalUnavailable(
                "mt5_initialize_refused",
                detail,
                diagnostic=diagnostic,
            )
        self._connected = True
        #: What ``initialize`` was asked for.  The terminal's own answer is
        #: compared against it by the caller, so a session that silently attached
        #: to another running process is refused rather than trusted.
        self.selected_path = str(self.settings.terminal_path)
        status = self.status()
        if not status.terminal_connected:
            self.disconnect()
            raise MT5TerminalUnavailable("mt5_terminal_not_connected")
        return status

    def connect(self) -> MT5TerminalStatus:
        """Open one already-running, selected terminal session without authentication."""

        if not isinstance(self.settings, MT5Settings):
            raise MT5TerminalUnavailable("mt5_profile_required")
        status = self._connect_existing_terminal()
        if status.account_login != int(self.settings.account_login):
            self.disconnect()
            raise MT5TerminalUnavailable(
                "mt5_account_mismatch",
                "the terminal login differs from the configured login",
            )
        if status.account_server != self.settings.server:
            self.disconnect()
            raise MT5TerminalUnavailable(
                "mt5_server_mismatch",
                f"terminal={status.account_server} configured={self.settings.server}",
            )
        return status

    def disconnect(self) -> None:
        if not self._connected:
            return
        try:
            self.module.shutdown()
        except Exception:
            pass
        self._connected = False

    def _require_connection(self) -> None:
        if not self._connected:
            raise MT5NotConnected("mt5_not_connected")

    def _last_error(self) -> tuple[int, str]:
        """Read bounded, display-safe evidence from the official API.

        ``last_error`` text is not trusted diagnostic data.  Returning it through
        this one choke point protects every refusal/audit path that includes a
        broker error while preserving the numeric result code separately.
        """

        try:
            error = self.module.last_error()
        except Exception:
            return (0, "")
        code = _field(error, "code", 0) if not isinstance(error, tuple) else (
            error[0] if error else 0
        )
        text: Any = ""
        if isinstance(error, tuple) and len(error) > 1:
            text = error[1]
        else:
            text = _field(error, "description", "")
        return (_bounded_mt5_error_code(code), sanitize_mt5_error_text(text))

    # -- status ---------------------------------------------------------

    def status(self) -> MT5TerminalStatus:
        self._require_connection()
        code, text = 0, ""
        try:
            terminal = self.module.terminal_info()
            account = self.module.account_info()
        except Exception as exc:
            raise MT5Error("mt5_status_unavailable", type(exc).__name__) from exc
        if terminal is None:
            code, text = self._last_error()
        # ``None`` is not zero/DEMO.  Missing, null, boolean, and malformed
        # account modes are all UNCONFIRMED; only an actual reported integer
        # (or integer string) can be classified.
        raw_trade_mode = _field(account, "trade_mode", None)
        parsed_trade_mode = _integer_enum(raw_trade_mode)
        trade_mode = -1 if parsed_trade_mode is None else parsed_trade_mode
        parsed_margin_mode = _integer_enum(_field(account, "margin_mode", None))
        margin_mode = -1 if parsed_margin_mode is None else parsed_margin_mode
        return MT5TerminalStatus(
            connected=terminal is not None and account is not None,
            terminal_connected=bool(_field(terminal, "connected", False)),
            trade_allowed=bool(_field(terminal, "trade_allowed", False))
            and bool(_field(account, "trade_allowed", False)),
            tradeapi_disabled=bool(_field(terminal, "tradeapi_disabled", True)),
            build=int(_field(terminal, "build", 0) or 0),
            company=str(_field(account, "company", "") or _field(terminal, "company", "") or ""),
            terminal_name=str(_field(terminal, "name", "") or ""),
            path_configured=bool(str(self.settings.terminal_path).strip()),
            # A pre-profile attach target intentionally has no declared server.
            # The observed account_server below is the only identity fact Setup
            # may use before the operator explicitly confirms a profile.
            server=str(getattr(self.settings, "server", "") or ""),
            account_login=int(_field(account, "login", 0) or 0),
            account_server=str(_field(account, "server", "") or ""),
            account_name=str(_field(account, "name", "") or ""),
            account_currency=str(_field(account, "currency", "") or ""),
            currency_digits=int(_field(account, "currency_digits", 0) or 0),
            trade_mode=trade_mode,
            trade_mode_name=account_mode_name(trade_mode),
            account_mode=account_mode_name(trade_mode),
            account_mode_confirmed=account_mode_name(trade_mode)
            != ACCOUNT_MODE_UNCONFIRMED,
            margin_mode=margin_mode,
            margin_mode_name={
                ACCOUNT_MARGIN_MODE_RETAIL_NETTING: "RETAIL_NETTING",
                ACCOUNT_MARGIN_MODE_EXCHANGE: "EXCHANGE",
                ACCOUNT_MARGIN_MODE_RETAIL_HEDGING: "RETAIL_HEDGING",
            }.get(margin_mode, f"UNKNOWN_{margin_mode}"),
            leverage=int(_field(account, "leverage", 0) or 0),
            fifo_close=bool(_field(account, "fifo_close", False)),
            balance=_decimal(_field(account, "balance")),
            equity=_decimal(_field(account, "equity")),
            margin=_decimal(_field(account, "margin")),
            margin_free=_decimal(_field(account, "margin_free")),
            margin_level=_decimal(_field(account, "margin_level")),
            margin_so_call=_decimal(_field(account, "margin_so_call")),
            margin_so_so=_decimal(_field(account, "margin_so_so")),
            error_code=code,
            error_text=text,
            module_version=str(getattr(self.module, "__version__", "") or ""),
            terminal_pid=int(_field(terminal, "process_id", 0) or 0),
            path=str(_field(terminal, "path", "") or ""),
            account_reported_fields=_reported_field_names(account),
            terminal_reported_fields=_reported_field_names(terminal),
        )

    # -- symbols --------------------------------------------------------

    def symbol_names(self, group: str | None = None) -> list[str]:
        self._require_connection()
        try:
            result = (
                self.module.symbols_get(group) if group else self.module.symbols_get()
            )
        except Exception as exc:
            raise MT5DataRefused("mt5_symbols_unavailable", type(exc).__name__) from exc
        names: list[str] = []
        for entry in _sequence(result):
            name = entry if isinstance(entry, str) else _field(entry, "name")
            if isinstance(name, str) and name.strip():
                names.append(name.strip())
        return sorted(set(names))

    def symbol_snapshots(self, group: str | None = None) -> list[dict[str, Any]]:
        """Every reported symbol with its specification, from one terminal call.

        ``symbols_get`` returns complete symbol records, so the currency legs, the
        point size and the trade mode for the *whole* symbol list arrive together.
        That single call is the point of this method: the symbol page used to keep
        only the names from it and then read specifications for the first N names in
        alphabetical order, so on a real broker -- thousands of CFD tickers before
        ``EURUSD`` -- only the alphabetically earliest pairs were ever examined and
        every other pair was invisible.

        A wrapper that returns bare names produces name-only snapshots; the caller
        then falls back to per-symbol reads.  Either way no field is invented and no
        name is rewritten.
        """

        self._require_connection()
        try:
            result = (
                self.module.symbols_get(group) if group else self.module.symbols_get()
            )
        except Exception as exc:
            raise MT5DataRefused("mt5_symbols_unavailable", type(exc).__name__) from exc
        snapshots: list[dict[str, Any]] = []
        seen: set[str] = set()
        for entry in _sequence(result):
            name = entry.strip() if isinstance(entry, str) else _field(entry, "name")
            if not isinstance(name, str) or not name.strip():
                continue
            name = name.strip()
            if name in seen:
                continue
            seen.add(name)
            record: dict[str, Any] = {"name": name}
            fields = _mapping_of(entry)
            for field in SYMBOL_SPEC_FIELDS:
                value = fields.get(field)
                if value is not None:
                    record[field] = value
            snapshots.append(record)
        snapshots.sort(key=lambda item: item["name"])
        return snapshots

    def symbol_info(self, symbol: str) -> MT5SymbolInfo:
        self._require_connection()
        try:
            info = self.module.symbol_info(symbol)
        except Exception as exc:
            raise MT5DataRefused("mt5_symbol_info_failed", type(exc).__name__) from exc
        if info is None:
            raise MT5DataRefused("mt5_symbol_not_found", symbol)
        # Reading a specification does NOT require the symbol to be in Market
        # Watch, and this used to call ``symbol_select(symbol, True)`` here -- a
        # write that silently added a hundred-odd symbols to the operator's own
        # Market Watch every time the symbol page was opened.  Reading is now
        # read-only: nothing in this method changes the terminal or the account.
        point = _decimal(_field(info, "point"))
        contract = _decimal(
            _first_field(info, ("trade_contract_size", "contract_size"), None)
        )
        volume_min = _decimal(
            _first_field(info, ("volume_min", "volume_min_lots"), None)
        )
        volume_max = _decimal(
            _first_field(info, ("volume_max", "volume_max_lots"), None)
        )
        volume_step = _decimal(
            _first_field(info, ("volume_step", "volume_step_lots"), None)
        )
        missing_numeric = [
            name
            for name, value in (
                ("point", point),
                ("trade_contract_size", contract),
                ("volume_min", volume_min),
                ("volume_max", volume_max),
                ("volume_step", volume_step),
            )
            if value is None
        ]
        if missing_numeric:
            raise MT5DataRefused("mt5_symbol_spec_incomplete", ",".join(missing_numeric))
        raw = _raw_mapping(info)
        raw_keys = tuple(raw) if raw else ()
        time_basis = _resolve_timestamp_basis(self.module, info)
        quote_time = _utc(_field(info, "time")) if time_basis == TIME_BASIS_UTC else None
        calculation = _first_field(info, ("calculation", "trade_calc_mode"), None)
        sector = _first_field(
            info,
            ("sector_name", "sector", "category", "category_name"),
            None,
        )
        tick_size = _decimal(
            _first_field(info, ("trade_tick_size", "tick_size"), None)
        )
        tick_value = _decimal(
            _first_field(info, ("trade_tick_value", "tick_value"), None)
        )
        filling_text = _first_field(info, ("filling", "filling_mode_name"), None)
        filling_mask_raw = _first_field(info, ("filling_mode", "filling_mask"), None)
        if filling_mask_raw is None:
            filling_mask_raw = _filling_mask_from_text(filling_text)
        return MT5SymbolInfo(
            name=str(_field(info, "name", symbol) or symbol),
            description=str(_field(info, "description", "") or ""),
            digits=int(_field(info, "digits", 0) or 0),
            point=point,
            trade_contract_size=contract,
            volume_min=volume_min,
            volume_max=volume_max,
            volume_step=volume_step,
            currency_base=str(_field(info, "currency_base", "") or ""),
            currency_profit=str(
                _first_field(info, ("currency_profit", "profit_currency"), "") or ""
            ),
            currency_margin=(
                str(_first_field(info, ("currency_margin", "margin_currency"), None))
                if _first_field(info, ("currency_margin", "margin_currency"), None)
                else None
            ),
            trade_mode=int(_field(info, "trade_mode", 0) or 0),
            filling_mask=int(filling_mask_raw or 0),
            spread=int(_first_field(info, ("spread", "spread_points"), 0) or 0),
            stops_level=int(
                _first_field(info, ("trade_stops_level", "stops_level"), 0) or 0
            ),
            freeze_level=int(
                _first_field(info, ("trade_freeze_level", "freeze_level"), 0) or 0
            ),
            bid=_decimal(_field(info, "bid")),
            ask=_decimal(_field(info, "ask")),
            time=quote_time,
            raw_keys=raw_keys,
            raw_values=raw,
            time_basis=time_basis,
            swap_long=_decimal(_field(info, "swap_long")),
            swap_short=_decimal(_field(info, "swap_short")),
            swap_mode=_integer_or_text(_field(info, "swap_mode", None)),
            swap_rollover3days=_integer_or_text(_field(info, "swap_rollover3days", None)),
            calculation=calculation,
            sector=sector,
            tick_size=tick_size,
            tick_value=tick_value,
            trade_calc_mode=_field(info, "trade_calc_mode", None),
            trade_tick_size=_decimal(_field(info, "trade_tick_size", None)),
            trade_tick_value=_decimal(_field(info, "trade_tick_value", None)),
            trade_tick_value_profit=_decimal(_field(info, "trade_tick_value_profit", None)),
            trade_tick_value_loss=_decimal(_field(info, "trade_tick_value_loss", None)),
            execution=_first_field(info, ("execution", "trade_exemode"), None),
            filling=(
                str(_first_field(info, ("filling", "filling_mode_name"), "") or "")
                or None
            ),
            commission=_first_field(info, ("commission", "commission_per_lot"), None),
            commission_min=_first_field(
                info, ("commission_min", "commission_minimum", "min_commission"), None
            ),
            swap_type=_first_field(info, ("swap_type", "swap_mode_name"), None),
            swap_basis=_first_field(info, ("swap_basis", "swap_calculation_basis"), None),
            # Do not equate a UI's Friday multiplier with MT5's day-of-week
            # swap_rollover3days field; they are different pieces of metadata.
            friday_multiplier=_field(info, "friday_multiplier", None),
        )

    def resolve_symbol(self, spec: CurrencyPairSpec) -> str:
        """Resolve only an explicitly reviewed instrument identity.

        FX keeps the catalog alias/canonical-pair/suffix behavior.  A CFD has
        no canonical pair: its exact broker symbol (and an exactly equal
        explicit alias) is the only permitted candidate.  No suffix or fuzzy
        fallback is allowed for either path when the identity is ambiguous.
        """

        alias = None
        aliases = getattr(spec, "provider_aliases", None) or {}
        for key in ("mt5", "MT5", "metaquotes", "MetaQuotes"):
            if key in aliases:
                alias = str(aliases[key]).strip()
                break
        is_cfd = bool(getattr(spec, "is_cfd", False))
        instrument_id = str(getattr(spec, "instrument_id", "") or "").strip()
        if is_cfd:
            if not instrument_id or (alias is not None and alias != instrument_id):
                raise MT5DataRefused("mt5_symbol_unresolved", "CFD exact symbol required")
            names = set(self.symbol_names())
            if instrument_id in names:
                return instrument_id
            raise MT5DataRefused(
                "mt5_symbol_unresolved", f"instrument={instrument_id}"
            )

        names = set(self.symbol_names())
        candidates: list[str] = []
        if alias:
            candidates.append(alias)
        canonical = str(
            getattr(spec, "canonical_pair", None) or spec.pair
        ).replace("/", "").replace("-", "").replace("_", "").strip().upper()
        candidates.append(canonical)
        if self.settings.symbol_suffix:
            candidates.append(canonical + self.settings.symbol_suffix)
        for candidate in candidates:
            if candidate in names:
                return candidate
        raise MT5DataRefused(
            "mt5_symbol_unresolved",
            f"pair={canonical} tried={candidates}",
        )

    # -- market data ----------------------------------------------------

    def tick(self, symbol: str) -> MT5Tick:
        """Read a fresh quote from MetaQuotes' documented-UTC copy-tick API.

        ``symbol_info_tick`` has no documented UTC timestamp basis, so it is
        deliberately not a fallback. Query a bounded recent window, require
        chronological records, and select the newest valid record. Adapter
        preflight applies its stricter configured age limit before any order.
        """
        self._require_connection()
        now_value = self.clock() if callable(self.clock) else datetime.now(timezone.utc)
        if not isinstance(now_value, datetime) or now_value.tzinfo is None or now_value.utcoffset() is None:
            raise MT5DataRefused("mt5_clock_time_invalid")
        now = now_value.astimezone(timezone.utc)
        start = now - timedelta(minutes=5)
        try:
            method = getattr(self.module, "copy_ticks_from", None)
        except Exception as exc:
            raise MT5DataRefused("mt5_tick_copy_api_unavailable", type(exc).__name__) from exc
        if not callable(method):
            raise MT5DataRefused("mt5_tick_copy_api_unavailable", symbol)
        try:
            raw_rows = method(symbol, start, 1000, COPY_TICKS_INFO)
        except Exception as exc:
            raise MT5DataRefused("mt5_tick_copy_failed", type(exc).__name__) from exc
        if raw_rows is None or isinstance(raw_rows, (str, bytes)):
            raise MT5DataRefused("mt5_tick_copy_unavailable", symbol)
        try:
            entries = list(raw_rows)
        except Exception as exc:
            raise MT5DataRefused("mt5_tick_copy_invalid", type(exc).__name__) from exc
        if not entries:
            raise MT5DataRefused("mt5_tick_copy_empty", symbol)
        parsed: list[MT5Tick] = []
        previous: datetime | None = None
        for row in entries:
            basis = _resolve_timestamp_basis(self.module, row, documented_utc=True)
            if basis != TIME_BASIS_UTC:
                raise MT5DataRefused("mt5_tick_copy_time_basis_conflict", symbol)
            when = _utc(_field(row, "time"))
            bid, ask = _decimal(_field(row, "bid")), _decimal(_field(row, "ask"))
            if when is None or bid is None or ask is None or bid <= 0 or ask < bid:
                raise MT5DataRefused("mt5_tick_copy_invalid", symbol)
            if previous is not None and when < previous:
                raise MT5DataRefused("mt5_tick_copy_order_invalid", symbol)
            if when > now + timedelta(seconds=1):
                raise MT5DataRefused("mt5_tick_future", symbol)
            parsed.append(MT5Tick(
                symbol=symbol,
                time=when,
                bid=bid,
                ask=ask,
                last=_decimal(_field(row, "last")),
                volume=_decimal(_field(row, "volume_real")) or _decimal(_field(row, "volume")),
                time_basis=TIME_BASIS_UTC,
            ))
            previous = when
        result = parsed[-1]
        age = (now - result.time).total_seconds()
        if age < 0 or age > 300:
            raise MT5DataRefused("mt5_tick_copy_stale", f"age_seconds={age:.3f}")
        return result

    def quote(self, spec: CurrencyPairSpec, symbol: str) -> ForexQuote:
        tick = self.tick(symbol)
        return ForexQuote(
            pair=str(spec.pair),
            timestamp=tick.time,
            bid=tick.bid,
            ask=tick.ask,
            source="mt5_terminal",
            quote_id=f"mt5:{symbol}:{int(tick.time.timestamp())}",
            received_at=tick.time,
            bid_size=tick.volume,
            ask_size=tick.volume,
            metadata={
                "provider_symbol": symbol,
                "price_basis": "BID_ASK",
                "time_basis": tick.time_basis,
                "timestamp_source": "copy_ticks_from",
                "data_class": "LIVE_BROKER_TICK",
            },
            instrument_type=getattr(spec, "instrument_type", "FX"),
            instrument_id=getattr(spec, "instrument_id", ""),
        )

    def ticks(
        self, symbol: str, start: datetime, end: datetime, *, strict: bool = False
    ) -> list[MT5Tick]:
        self._require_connection()
        if strict:
            start, end = _strict_history_window(
                start, end, "mt5_tick_history_window_invalid"
            )
        try:
            raw = self.module.copy_ticks_range(
                symbol, start, end, COPY_TICKS_ALL
            )
        except Exception as exc:
            raise MT5DataRefused("mt5_tick_history_failed", type(exc).__name__) from exc
        entries = (
            _strict_history_sequence(raw, "mt5_tick_history_invalid")
            if strict
            else _sequence(raw)
        )
        ticks: list[MT5Tick] = []
        for entry in entries:
            bid = _decimal(_field(entry, "bid"))
            ask = _decimal(_field(entry, "ask"))
            # copy_ticks_range has its own official UTC statement; this is not
            # inherited by symbol_info_tick or history_deals_get.  An explicit
            # local declaration still overrides the documented default.
            time_basis = _resolve_timestamp_basis(self.module, entry, documented_utc=True)
            if time_basis != TIME_BASIS_UTC:
                raise MT5DataRefused("mt5_tick_history_time_basis_unconfirmed", symbol)
            if strict:
                when, time_msc = _strict_history_timestamp(
                    entry,
                    start=start,
                    end=end,
                    reason="mt5_tick_history_invalid",
                    boundary_grace_seconds=1,
                )
                flags = _strict_history_flags(
                    _field(entry, "flags"), "mt5_tick_history_invalid"
                )
            else:
                when = _utc(_field(entry, "time"))
                time_msc = None
                flags = None
            last = _decimal(_field(entry, "last"))
            volume_real = _decimal(_field(entry, "volume_real"))
            volume = _decimal(_field(entry, "volume"))
            if strict and (
                (_field(entry, "last") is not None and last is None)
                or (_field(entry, "volume_real") is not None and volume_real is None)
                or (_field(entry, "volume") is not None and volume is None)
                or (last is not None and last < 0)
                or (volume_real is not None and volume_real < 0)
                or (volume is not None and volume < 0)
            ):
                raise MT5DataRefused("mt5_tick_history_invalid")
            if bid is None or ask is None or when is None:
                if strict:
                    raise MT5DataRefused("mt5_tick_history_invalid")
                continue
            if bid <= 0 or ask <= 0 or ask < bid:
                if strict:
                    raise MT5DataRefused("mt5_tick_history_invalid")
                continue
            ticks.append(
                MT5Tick(
                    symbol=symbol,
                    time=when,
                    bid=bid,
                    ask=ask,
                    last=last,
                    volume=(
                        (volume_real if volume_real is not None else volume)
                        if strict
                        else (volume_real or volume)
                    ),
                    time_basis=time_basis,
                    time_msc=time_msc,
                    flags=flags,
                )
            )
        ticks.sort(key=lambda item: item.time)
        return ticks

    def rates(
        self,
        symbol: str,
        timeframe: str,
        *,
        start: datetime,
        end: datetime,
        strict: bool = False,
    ):
        """Broker OHLC rates.  Returned as raw records, deliberately.

        MT5 rate bars carry *one* price series (bid).  AXIOM's
        :class:`ForexQuoteBar` requires separate bid and ask OHLC, so these rows
        are never reinterpreted as a two-sided bar.  They are exposed for
        research/diagnostics with an explicit ``price_basis='BID_ONLY'`` label;
        executable decision data comes from ticks.  ``strict=True`` is reserved
        for historical export and turns malformed rows into explicit refusals.
        """

        self._require_connection()
        if timeframe not in TIMEFRAMES:
            raise MT5DataRefused("unsupported_timeframe", timeframe)
        if strict:
            start, end = _strict_history_window(
                start, end, "mt5_rates_history_window_invalid"
            )
        mt5_timeframe = TIMEFRAMES[timeframe][0]
        try:
            raw = self.module.copy_rates_range(
                symbol, mt5_timeframe, start, end
            )
        except Exception as exc:
            raise MT5DataRefused("mt5_rates_failed", type(exc).__name__) from exc
        entries = (
            _strict_history_sequence(raw, "mt5_rates_history_invalid")
            if strict
            else _sequence(raw)
        )
        rows: list[dict[str, Any]] = []
        for entry in entries:
            # copy_rates_range has its own official UTC documentation.
            time_basis = _resolve_timestamp_basis(self.module, entry, documented_utc=True)
            if time_basis != TIME_BASIS_UTC:
                raise MT5DataRefused("mt5_rates_time_basis_unconfirmed", symbol)
            if strict:
                when, time_msc = _strict_history_timestamp(
                    entry,
                    start=start,
                    end=end,
                    reason="mt5_rates_history_invalid",
                )
            else:
                when = _utc(_field(entry, "time"))
                time_msc = None
            if when is None:
                if strict:
                    raise MT5DataRefused("mt5_rates_history_invalid")
                continue
            open_price = _decimal(_field(entry, "open"))
            high = _decimal(_field(entry, "high"))
            low = _decimal(_field(entry, "low"))
            close = _decimal(_field(entry, "close"))
            if strict and (
                open_price is None
                or high is None
                or low is None
                or close is None
                or min(open_price, high, low, close) <= 0
                or high < max(open_price, close)
                or low > min(open_price, close)
                or high < low
                or any(
                    _field(entry, name) is not None and _decimal(_field(entry, name)) is None
                    for name in ("tick_volume", "real_volume", "spread")
                )
            ):
                raise MT5DataRefused("mt5_rates_history_invalid")
            row = {
                "symbol": symbol,
                "timeframe": timeframe,
                "timestamp": when,
                "time_basis": time_basis,
                "duration_seconds": TIMEFRAMES[timeframe][1],
                "open": open_price,
                "high": high,
                "low": low,
                "close": close,
                "tick_volume": _field(entry, "tick_volume"),
                "real_volume": _field(entry, "real_volume"),
                "spread_points": _field(entry, "spread"),
                "price_basis": "BID_ONLY",
                "source": "mt5_copy_rates_range",
                "complete": when is not None,
            }
            if time_msc is not None:
                row["time_msc"] = time_msc
            rows.append(row)
        rows.sort(key=lambda item: item["timestamp"])
        if strict:
            timestamps = [row["timestamp"] for row in rows]
            if len(set(timestamps)) != len(timestamps):
                raise MT5DataRefused("mt5_rates_history_duplicate")
        return rows


def bar_boundaries(
    start: datetime, end: datetime, duration_seconds: int
) -> Iterable[tuple[datetime, datetime]]:
    """Half-open ``[bucket_start, bucket_end)`` boundaries aligned to ``start``."""

    if duration_seconds <= 0:
        raise ValueError("duration_seconds must be positive")
    cursor = start
    delta = timedelta(seconds=duration_seconds)
    while cursor < end:
        nxt = cursor + delta
        yield cursor, min(nxt, end) if nxt > end else nxt
        cursor = nxt


def aggregate_ticks_to_bars(
    spec: CurrencyPairSpec,
    symbol: str,
    timeframe: str,
    ticks: Sequence[MT5Tick],
    *,
    start: datetime,
    end: datetime,
):
    """Build two-sided OHLC bars from ticks; never invent a missing side.

    A bucket is ``complete`` only when it is fully inside the requested window
    *and* at least one tick arrived after the bucket closed (proving the feed
    reached past its boundary).  Buckets without ticks are omitted rather than
    synthesised -- a gap must stay visible to the data quality layer.
    """

    from ...live.market import ForexQuoteBar, QuoteSideBar  # local: avoid cycle

    if timeframe not in TIMEFRAMES:
        raise MT5DataRefused("unsupported_timeframe", timeframe)
    duration = TIMEFRAMES[timeframe][1]
    bars = []
    ordered = sorted(ticks, key=lambda item: item.time)
    last_tick_at = ordered[-1].time if ordered else None
    for bucket_start, bucket_end in bar_boundaries(start, end, duration):
        bucket = [
            tick
            for tick in ordered
            if bucket_start <= tick.time < bucket_end
        ]
        if not bucket:
            continue
        def side(values):
            return QuoteSideBar(
                open=values[0],
                high=max(values),
                low=min(values),
                close=values[-1],
            )

        complete = (
            bucket_end <= end
            and last_tick_at is not None
            and last_tick_at >= bucket_end
        )
        bars.append(
            ForexQuoteBar(
                pair=str(spec.pair),
                timeframe=timeframe,
                timestamp=bucket_start,
                duration_seconds=duration,
                bid=side([tick.bid for tick in bucket]),
                ask=side([tick.ask for tick in bucket]),
                source="mt5_terminal_ticks",
                quote_count=len(bucket),
                last_quote_at=bucket[-1].time,
                complete=complete,
                volume=sum(
                    (tick.volume for tick in bucket if tick.volume is not None),
                    Decimal(0),
                ),
                volume_kind="tick_volume",
                instrument_type=getattr(spec, "instrument_type", "FX"),
                instrument_id=getattr(spec, "instrument_id", ""),
            )
        )
    return bars
