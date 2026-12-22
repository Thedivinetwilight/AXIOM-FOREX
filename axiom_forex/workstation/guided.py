"""The single guided operator form for the XAUUSD starter.

The browser never edits the settings document directly.  This module turns the
form's explicit choices into a normal :class:`MT5Settings` value, validates all
of them together, and keeps broker/account facts out of the operator's manual
input.  The caller remains responsible for attach review and for the existing
authority-retirement/rebuild lifecycle.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ..config.mt5 import (
    DEFAULT_STARTER_BROKER_SYMBOL,
    MT5ExecutionMode,
    MT5Settings,
    normalise_pair_key,
    parse_stop_distance,
)
from ..strategies.m1_trend import STARTER_PAIR, load_starter_config


@dataclass(frozen=True)
class GuidedField:
    key: str
    label: str
    purpose: str
    where: str
    inputmode: str = "text"


GUIDED_FIELDS: tuple[GuidedField, ...] = (
    GuidedField(
        "protective_stop_points",
        "Protective stop distance (points)",
        "Sets the broker-side stop on every entry; MT5 must echo it on the position.",
        "Choose it in your risk plan. Use the MT5 point size and stops_level shown below; enter points, not pips.",
        "numeric",
    ),
    GuidedField(
        "take_profit_points",
        "Take-profit distance (points)",
        "Required only for TAKE_PROFIT; sets the broker-side target on every entry.",
        "Choose the distance in your risk plan using the MT5 point size and stops_level shown below.",
        "numeric",
    ),
    GuidedField(
        "order_volume",
        "Fixed order volume (lots)",
        "Sets the position size. AXIOM does not resize or round a signal order.",
        "Choose it in your risk plan; compare it with the MT5 minimum, step and maximum below.",
        "decimal",
    ),
    GuidedField(
        "max_loss_per_trade",
        "Maximum loss per trade",
        "Blocks an order whose estimated loss exceeds your explicit limit.",
        "Choose it in your risk plan, in the account currency reported by MT5.",
        "decimal",
    ),
    GuidedField(
        "max_daily_loss",
        "Maximum daily loss",
        "Stops this strategy at its daily loss trip; this is not an account-wide guarantee.",
        "Choose it in your risk plan, in the account currency reported by MT5.",
        "decimal",
    ),
    GuidedField(
        "cost_allowance",
        "Explicit cost allowance",
        "Plans for commission, spread, slippage and rollover; it does not guarantee a maximum loss.",
        "Use the broker fee schedule and your own spread/slippage estimate. MT5 cannot reliably report all future costs.",
        "decimal",
    ),
    GuidedField(
        "max_open_positions",
        "Maximum open positions",
        "Limits this strategy's open-position count.",
        "Choose a positive whole number in your risk plan.",
        "numeric",
    ),
    GuidedField(
        "max_symbol_volume",
        "Maximum symbol volume (lots)",
        "Limits aggregate lots for this symbol.",
        "Choose it in your risk plan; it must be at least the fixed order volume.",
        "decimal",
    ),
    GuidedField(
        "max_quote_age_seconds",
        "Maximum quote age (seconds)",
        "Requires recent MT5 market data before evaluating a signal.",
        "Choose your freshness rule in seconds; do not infer a safe default.",
        "decimal",
    ),
)

GUIDED_VALUE_KEYS: frozenset[str] = frozenset(field.key for field in GUIDED_FIELDS)
GUIDED_REVIEW_KEYS: frozenset[str] = frozenset(
    {"account_reviewed", "broker_reviewed", "costs_reviewed", "exit_policy_reviewed"}
)
EXIT_POLICIES: frozenset[str] = frozenset({"TAKE_PROFIT", "MANUAL_CLOSE"})
GUIDED_FORM_KEYS: frozenset[str] = frozenset(
    {
        "nonce",
        "broker_symbol",
        "mode",
        "exit_policy",
        "trading_enabled",
        "emergency_stop_enabled",
        *GUIDED_VALUE_KEYS,
        *GUIDED_REVIEW_KEYS,
    }
)


def _blocker(reason: str, message: str) -> dict[str, str]:
    return {"reason": reason, "message": message, "hint": ""}


class GuidedSetupError(Exception):
    """A consolidated, operator-safe guided-form refusal."""

    def __init__(self, blockers: tuple[dict[str, str], ...], message: str = "") -> None:
        self.blockers = tuple(blockers)
        self.message = str(message or "Complete every required value and review before saving.")
        super().__init__(self.message)


def _one(form: Mapping[str, list[str]], key: str) -> str:
    values = form.get(key) or [""]
    if not isinstance(values, (list, tuple)) or len(values) != 1:
        raise GuidedSetupError((_blocker("strategy_form_invalid", f"{key} must be submitted once."),))
    return str(values[0]).strip()


def submitted_values(form: Mapping[str, list[str]]) -> dict[str, str]:
    """Read only allow-listed form fields; no JSON or profile object is accepted."""

    unknown = set(form) - GUIDED_FORM_KEYS
    if unknown:
        raise GuidedSetupError(
            (_blocker("strategy_form_unknown_field", "The guided form contains an unsupported field."),),
            "The guided form refused an unsupported field. Use only the AXIOM form; no JSON or profile fields are accepted.",
        )
    values: dict[str, str] = {}
    for key in sorted(GUIDED_FORM_KEYS - {"nonce"}):
        if key in form:
            values[key] = _one(form, key)
    return values


def _profile_stop_value(profile: MT5Settings) -> str:
    selected = str(profile.broker_symbol or "").strip() or STARTER_PAIR
    text = profile.stop_text_for(selected).strip()
    parsed = parse_stop_distance(text)
    if parsed is not None and parsed[1] == "points":
        return str(parsed[0])
    return text


def values_from_profile(
    profile: MT5Settings | None,
    draft: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return display values, retaining a refused submission instead of losing it."""

    current = profile
    values: dict[str, str] = {
        "broker_symbol": (current.broker_symbol if current is not None else "") or DEFAULT_STARTER_BROKER_SYMBOL,
        "mode": current.mode_value if current is not None else MT5ExecutionMode.OBSERVE_ONLY.value,
        "exit_policy": current.exit_policy if current is not None else "",
        "exit_policy_reviewed": "yes" if current is not None and current.exit_policy_reviewed else "",
        "trading_enabled": "yes" if current is not None and current.trading_enabled else "",
        "emergency_stop_enabled": "yes" if current is not None and current.emergency_stop_enabled else "",
        "account_reviewed": "",
        "broker_reviewed": "",
        "costs_reviewed": "",
    }
    for field in GUIDED_FIELDS:
        if field.key == "protective_stop_points":
            value = _profile_stop_value(current) if current is not None else ""
        else:
            value = str(getattr(current, field.key, "") or "") if current is not None else ""
        values[field.key] = value
    if draft is not None:
        # A submission is authoritative for every field, not just the fields it
        # contains. In particular, an unchecked checkbox or omitted text input
        # must not be restored from the old profile after validation fails.
        values = {field.key: "" for field in GUIDED_FIELDS}
        values.update(
            {
                "broker_symbol": (current.broker_symbol if current is not None else "") or DEFAULT_STARTER_BROKER_SYMBOL,
                "mode": MT5ExecutionMode.OBSERVE_ONLY.value,
                "exit_policy": "",
                "exit_policy_reviewed": "",
                "trading_enabled": "",
                "emergency_stop_enabled": "",
                "account_reviewed": "",
                "broker_reviewed": "",
                "costs_reviewed": "",
            }
        )
        values.update({key: str(value) for key, value in draft.items() if key in GUIDED_FORM_KEYS and key != "nonce"})
    return values


def _candidate(
    current: MT5Settings,
    values: Mapping[str, str],
    account: Mapping[str, Any] | None = None,
) -> MT5Settings:
    """Build a candidate without writing it or changing terminal identity."""

    facts = dict(account or {})
    broker_symbol = str(values.get("broker_symbol", current.broker_symbol or DEFAULT_STARTER_BROKER_SYMBOL)).strip()
    mode_text = str(values.get("mode") or MT5ExecutionMode.OBSERVE_ONLY.value).strip().upper()
    try:
        mode: MT5ExecutionMode | str = MT5ExecutionMode(mode_text)
    except ValueError:
        mode = mode_text

    # Replace only the selected starter entry.  Keep an exact CFD symbol key
    # exact, while continuing to preserve the existing XAU/USD profile form.
    # Other explicitly configured instruments are preserved; no global or
    # legacy protective_stop_points value is used.
    starter_compact = STARTER_PAIR.replace("/", "").upper()
    broker_compact = broker_symbol.replace("/", "").replace("-", "").replace("_", "").upper()
    stops: dict[str, str] = {}
    stop_key = broker_symbol.strip() or STARTER_PAIR
    for key, value in dict(current.protective_stops or {}).items():
        key_text = str(key)
        pair = normalise_pair_key(key_text)
        compact = (pair or key_text).replace("/", "").replace("-", "").replace("_", "").upper()
        selected_compact = (
            broker_compact if broker_symbol.strip() else starter_compact
        )
        if compact in {starter_compact, selected_compact}:
            continue
        stops[key_text] = str(value)
    stop = str(values.get("protective_stop_points", "")).strip()
    if stop:
        stops[stop_key] = f"{stop} points"

    currency = str(facts.get("currency") or "").strip().upper() or current.declared_account_currency
    leverage = facts.get("leverage")
    if isinstance(leverage, bool) or not isinstance(leverage, int) or leverage <= 0:
        leverage = current.declared_leverage

    return MT5Settings(
        terminal_path=current.terminal_path,
        server=current.server,
        account_login=current.account_login,
        mode=mode,
        symbol_suffix=current.symbol_suffix,
        broker_symbol=broker_symbol,
        order_volume=str(values.get("order_volume", "")).strip(),
        max_loss_per_trade=str(values.get("max_loss_per_trade", "")).strip(),
        max_daily_loss=str(values.get("max_daily_loss", "")).strip(),
        cost_allowance=str(values.get("cost_allowance", "")).strip(),
        max_open_positions=str(values.get("max_open_positions", "")).strip(),
        max_symbol_volume=str(values.get("max_symbol_volume", "")).strip(),
        max_quote_age_seconds=str(values.get("max_quote_age_seconds", "")).strip(),
        exit_policy=str(values.get("exit_policy", "")).strip().upper(),
        take_profit_points=str(values.get("take_profit_points", "")).strip(),
        exit_policy_reviewed=values.get("exit_policy_reviewed") == "yes",
        emergency_stop_enabled=values.get("emergency_stop_enabled") == "yes",
        use_existing_session=True,
        declared_account_currency=currency,
        declared_leverage=leverage,
        magic=current.magic,
        deviation_points=current.deviation_points,
        max_price_drift_points=current.max_price_drift_points,
        protective_stops=stops,
        protective_stop_points=current.protective_stop_points,
        timeout_ms=current.timeout_ms,
        data_class=current.data_class,
    )


def validate_guided_form(
    current: MT5Settings,
    values: Mapping[str, str],
    *,
    account: Mapping[str, Any] | None = None,
) -> MT5Settings:
    """Validate every value and every required review in one fail-closed pass."""

    candidate = _candidate(current, values, account=account)
    _config, blockers = load_starter_config(candidate)
    errors: list[dict[str, str]] = [dict(item) for item in blockers]
    base = candidate.validate()
    if not base.valid:
        for reason in base.errors:
            errors.append(_blocker(f"strategy_profile_{reason}", f"The guided profile is invalid: {reason}."))

    # The exit policy is a one-time operator choice, not a default that can be
    # silently replaced by a later guided save.  Re-submitting the same choice
    # remains valid so the other reviewed risk fields can be updated; changing
    # or clearing it requires a new explicit operator decision outside this form.
    saved_policy = str(current.exit_policy or "").strip().upper()
    submitted_policy = str(candidate.exit_policy or "").strip().upper()
    if saved_policy and submitted_policy != saved_policy:
        errors.append(
            _blocker(
                "strategy_exit_policy_already_saved",
                f"The saved exit policy {saved_policy} is immutable in this form; choose it once and do not replace it.",
            )
        )

    mode = str(values.get("mode") or MT5ExecutionMode.OBSERVE_ONLY.value).strip().upper()
    trading_requested = mode == MT5ExecutionMode.TRADING_ENABLED.value
    if mode not in {MT5ExecutionMode.OBSERVE_ONLY.value, MT5ExecutionMode.TRADING_ENABLED.value}:
        errors.append(_blocker("strategy_invalid_mode", "Choose OBSERVE_ONLY or TRADING_ENABLED."))
    if values.get("trading_enabled") == "yes" and not trading_requested:
        errors.append(
            _blocker(
                "strategy_trading_mode_conflict",
                "Explicit trading enablement requires the TRADING_ENABLED mode choice.",
            )
        )
    if trading_requested and values.get("trading_enabled") != "yes":
        errors.append(
            _blocker(
                "strategy_trading_enablement_required",
                "Tick the explicit trading enablement choice. Saving does not authorize, arm, or start LIVE.",
            )
        )
    # Reviews are required for either save choice: observe-only is still a
    # deliberate reviewed configuration, and trading can never inherit a stale
    # or unchecked review.
    for key, reason, message in (
        ("account_reviewed", "strategy_account_review_required", "Review the MT5-reported masked account and broker server."),
        ("broker_reviewed", "strategy_broker_review_required_by_form", "Review the MT5-reported XAUUSD contract facts."),
        ("costs_reviewed", "strategy_cost_review_required", "Review the cost limitations and explicitly accept the cost allowance."),
        ("exit_policy_reviewed", "strategy_exit_policy_review_required", "Review the selected exit policy and its broker/manual closing behaviour."),
    ):
        if values.get(key) != "yes":
            errors.append(_blocker(reason, message))

    # Keep one blocker per stable reason while preserving all distinct missing
    # and invalid values for the operator.
    unique: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in errors:
        reason = str(item.get("reason") or "strategy_form_invalid")
        if reason in seen:
            continue
        seen.add(reason)
        unique.append(item)
    if unique:
        raise GuidedSetupError(tuple(unique))
    return candidate


__all__ = [
    "GUIDED_FIELDS",
    "GUIDED_FORM_KEYS",
    "GUIDED_REVIEW_KEYS",
    "GUIDED_VALUE_KEYS",
    "GuidedSetupError",
    "submitted_values",
    "validate_guided_form",
    "values_from_profile",
]
