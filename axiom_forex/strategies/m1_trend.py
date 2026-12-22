"""AXIOM M1 Trend Starter and its guarded execution worker.

The strategy is deliberately small and boring:

* read three consecutive, completed M1 **bid** bars from the selected MT5
  terminal;
* propose BUY when the three closes strictly rise, SELL when they strictly
  fall, and otherwise propose nothing;
* use the current MT5 ask for BUY or bid for SELL;
* submit the operator's fixed lot quantity with the operator's broker-side
  stop distance, then require the broker to echo that stop.

Every entry has a broker-side protective stop.  The saved exit policy is either
TAKE_PROFIT (MT5 manages the requested target) or MANUAL_CLOSE (the operator
closes in MT5); AXIOM does not independently close a position.  The strategy is
a technical starter, not a validated or profitable system.  All risk values
come from the guided Strategy form saved in the non-secret local profile;
blank values are blockers, never zero or safe defaults.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from ..brokers.mt5.account import profit_for_order
from ..brokers.mt5.orders import protective_stop_price
from ..brokers.mt5.terminal import (
    TIME_BASIS_UTC,
    quote_age_seconds,
)
from ..brokers.mt5.review import SymbolReview, read_symbol_review
from ..config.mt5 import MT5Settings
from ..live.approval import LiveOrderIntent
from ..live.contracts import OrderSide
from ..live.instruments import CurrencyPairSpec
from ..live.validation import as_utc, parse_decimal
from ..workstation.review_binding import (
    account_binding_from_status,
    review_binding_matches,
    saved_review,
    saved_review_state,
)

STRATEGY_ID = "axiom_m1_trend_starter_v1"
STRATEGY_NAME = "AXIOM M1 Trend Starter"
# The operator selected XAUUSD.  The canonical pair is retained only for the
# legacy FX-labelled fixture; a CFD review uses the exact broker symbol and does
# not infer currency legs from this constant.
STARTER_PAIR = "XAU/USD"
M1_SECONDS = 60


class StrategyRefused(RuntimeError):
    """A stable, non-sensitive strategy or risk refusal."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = str(reason)
        self.detail = str(detail)
        super().__init__(self.reason if not self.detail else f"{self.reason}: {self.detail}")


def _blocker(reason: str, message: str, hint: str = "") -> dict[str, str]:
    return {"reason": reason, "message": message, "hint": hint}


@dataclass(frozen=True)
class StarterRiskConfig:
    """Validated, operator-supplied values for one starter run."""

    broker_symbol: str
    order_volume: Decimal
    max_loss_per_trade: Decimal
    max_daily_loss: Decimal
    cost_allowance: Decimal
    max_open_positions: int
    max_symbol_volume: Decimal
    max_quote_age_seconds: Decimal
    exit_policy: str
    take_profit_points: Decimal | None
    exit_policy_reviewed: bool
    emergency_stop_enabled: bool


def _decimal_field(
    raw: Any,
    name: str,
    errors: list[dict[str, str]],
    *,
    allow_zero: bool = False,
) -> Decimal | None:
    if raw is None or not str(raw).strip():
        errors.append(
            _blocker(
                f"strategy_missing_{name}",
                f"{name} is not configured.",
                f"Enter {name} explicitly in the Strategy guided form; AXIOM will not choose a limit.",
            )
        )
        return None
    value, error = parse_decimal(raw, name)
    if error or value is None:
        errors.append(
            _blocker(
                f"strategy_invalid_{name}",
                f"{name} is not a finite decimal.",
                f"Correct {name} with an explicit decimal value in the Strategy guided form.",
            )
        )
        return None
    if value < 0 or (value == 0 and not allow_zero):
        errors.append(
            _blocker(
                f"strategy_invalid_{name}",
                f"{name} must be {'non-negative' if allow_zero else 'positive'}.",
                f"Review and correct {name}; no order will be sent with the invalid value.",
            )
        )
        return None
    return value


def load_starter_config(settings: MT5Settings) -> tuple[StarterRiskConfig | None, tuple[dict[str, str], ...]]:
    """Validate all starter inputs without reading a terminal or sending anything."""

    errors: list[dict[str, str]] = []
    if not str(settings.broker_symbol or "").strip():
        errors.append(
            _blocker(
                "strategy_missing_broker_symbol",
                "The exact MT5 broker symbol is not configured.",
                "Use the exact XAUUSD symbol shown in MT5 Market Watch; AXIOM will not guess or substitute it.",
            )
        )
    order_volume = _decimal_field(settings.order_volume, "order_volume", errors)
    max_loss = _decimal_field(settings.max_loss_per_trade, "max_loss_per_trade", errors)
    daily_loss = _decimal_field(settings.max_daily_loss, "max_daily_loss", errors)
    cost = _decimal_field(settings.cost_allowance, "cost_allowance", errors, allow_zero=True)
    max_volume = _decimal_field(settings.max_symbol_volume, "max_symbol_volume", errors)
    quote_age = _decimal_field(settings.max_quote_age_seconds, "max_quote_age_seconds", errors)

    raw_positions = settings.max_open_positions
    max_positions: int | None = None
    if raw_positions is None or not str(raw_positions).strip():
        errors.append(
            _blocker(
                "strategy_missing_max_open_positions",
                "max_open_positions is not configured.",
                "Enter max_open_positions explicitly in the Strategy guided form; AXIOM will not choose a position limit.",
            )
        )
    else:
        parsed, error = parse_decimal(raw_positions, "max_open_positions")
        if error or parsed is None or parsed <= 0 or parsed != parsed.to_integral_value():
            errors.append(
                _blocker(
                    "strategy_invalid_max_open_positions",
                    "max_open_positions must be a positive whole number.",
                    "Enter max_open_positions as a positive whole number in the Strategy guided form.",
                )
            )
        else:
            max_positions = int(parsed)

    policy = str(settings.exit_policy or "").strip().upper()
    if policy not in {"TAKE_PROFIT", "MANUAL_CLOSE"}:
        errors.append(
            _blocker(
                "strategy_exit_policy_required" if not policy else "strategy_invalid_exit_policy",
                "Choose an explicit starter exit policy.",
                "Choose TAKE_PROFIT with a point distance or MANUAL_CLOSE with an explicit manual-exit acknowledgement.",
            )
        )
    if settings.exit_policy_reviewed is not True:
        errors.append(
            _blocker(
                "strategy_exit_policy_review_required",
                "The saved exit policy has not been reviewed.",
                "Review and tick the exit-policy choice in the guided Strategy form; no default is inferred.",
            )
        )
    take_profit: Decimal | None = None
    if policy == "TAKE_PROFIT":
        take_profit = _decimal_field(settings.take_profit_points, "take_profit_points", errors)
        if take_profit is not None and take_profit != take_profit.to_integral_value():
            errors.append(
                _blocker(
                    "strategy_invalid_take_profit_points",
                    "take_profit_points must be a positive whole number of MT5 points.",
                    "Enter a whole-point distance; AXIOM will not round it.",
                )
            )
    elif policy == "MANUAL_CLOSE" and str(settings.take_profit_points or "").strip():
        errors.append(
            _blocker(
                "strategy_exit_policy_conflict",
                "MANUAL_CLOSE cannot also carry a take-profit distance.",
                "Choose one exit policy and save it again.",
            )
        )
    if not settings.emergency_stop_enabled:
        errors.append(
            _blocker(
                "strategy_emergency_stop_required",
                "The starter emergency stop is not enabled.",
                "Enable the emergency stop in the Strategy guided form after reviewing its behaviour.",
            )
        )
    stop_key = str(settings.broker_symbol or "").strip() or STARTER_PAIR
    stop_distance = settings.stop_distance_for(stop_key)
    if stop_distance is None:
        errors.append(
            _blocker(
                "strategy_protective_stop_required",
                f"A protective stop distance is required for {stop_key}.",
                f"Choose a distance in points in your risk plan and MT5 contract specification for {stop_key}.",
            )
        )
    elif stop_distance[1] != "points":
        errors.append(
            _blocker(
                "strategy_protective_stop_points_required",
                f"Choose the protective stop distance in points for {stop_key}.",
                "MT5 reports point and minimum stops_level, not a reliable pip size for this starter. Use points from the MT5 contract specification.",
            )
        )
    if (
        order_volume is not None
        and max_volume is not None
        and max_volume < order_volume
    ):
        errors.append(
            _blocker(
                "strategy_invalid_max_symbol_volume",
                "max_symbol_volume is smaller than order_volume.",
                "Raise max_symbol_volume or lower order_volume; AXIOM will not resize the order.",
            )
        )
    if errors:
        return None, tuple(errors)
    assert order_volume is not None
    assert max_loss is not None
    assert daily_loss is not None
    assert cost is not None
    assert max_positions is not None
    assert max_volume is not None
    assert quote_age is not None
    return (
        StarterRiskConfig(
            broker_symbol=str(settings.broker_symbol).strip(),
            order_volume=order_volume,
            max_loss_per_trade=max_loss,
            max_daily_loss=daily_loss,
            cost_allowance=cost,
            max_open_positions=max_positions,
            max_symbol_volume=max_volume,
            max_quote_age_seconds=quote_age,
            exit_policy=policy,
            take_profit_points=take_profit,
            exit_policy_reviewed=bool(settings.exit_policy_reviewed),
            emergency_stop_enabled=bool(settings.emergency_stop_enabled),
        ),
        (),
    )


def completed_bid_closes(
    rows: Any,
    quote_at: datetime,
) -> tuple[list[Decimal], datetime]:
    """Return the latest three contiguous completed M1 bid closes.

    A row is accepted only when it explicitly says ``BID_ONLY`` and its full
    one-minute interval has ended at ``quote_at``.  Missing bars, gaps, current
    bars, and unknown price bases are refused rather than filled in.
    """

    if not isinstance(quote_at, datetime) or quote_at.tzinfo is None:
        raise StrategyRefused("strategy_quote_timestamp_invalid")
    quote_at = quote_at.astimezone(timezone.utc)
    candidates: list[tuple[datetime, Decimal]] = []
    for raw in rows or ():
        if not isinstance(raw, Mapping) or str(raw.get("price_basis") or "") != "BID_ONLY":
            continue
        timestamp, time_error = as_utc(raw.get("timestamp"), "bar_timestamp")
        if time_error or timestamp is None:
            continue
        duration = raw.get("duration_seconds")
        if duration != M1_SECONDS:
            continue
        close, close_error = parse_decimal(raw.get("close"), "bar_close")
        if close_error or close is None or close <= 0:
            continue
        if timestamp + timedelta(seconds=M1_SECONDS) <= quote_at:
            candidates.append((timestamp.astimezone(timezone.utc), close))
    candidates.sort(key=lambda item: item[0])
    if len(candidates) < 3:
        raise StrategyRefused("strategy_incomplete_m1_history", "three completed M1 bid bars are required")
    latest = candidates[-3:]
    expected_latest = quote_at.replace(second=0, microsecond=0) - timedelta(seconds=M1_SECONDS)
    if latest[-1][0] != expected_latest:
        raise StrategyRefused("strategy_m1_bar_not_current", "the latest completed M1 bar is not the immediately preceding bar")
    for previous, current in zip(latest, latest[1:]):
        if current[0] - previous[0] != timedelta(seconds=M1_SECONDS):
            raise StrategyRefused("strategy_m1_history_gap", "the three M1 bars must be consecutive")
    return [item[1] for item in latest], latest[-1][0]


def signal_from_closes(closes: list[Decimal] | tuple[Decimal, ...]) -> OrderSide | None:
    """Strict three-close trend rule; flat and mixed sequences send nothing."""

    if len(closes) != 3:
        return None
    oldest, middle, latest = (Decimal(value) for value in closes)
    if oldest < middle < latest:
        return OrderSide.BUY
    if oldest > middle > latest:
        return OrderSide.SELL
    return None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _reason(error: Any, fallback: str = "strategy_worker_refused") -> str:
    return str(getattr(error, "reason", "") or fallback)


class StarterStrategyWorker:
    """Poll the selected MT5 session and route signals through LIVE workflow.

    ``start`` only starts polling.  It does not attach, authorize, arm, or send
    an order.  The workflow remains the sole owner of authorization, arming,
    Start, Stop, and the execution router.  ``auto_poll=False`` is available to
    tests and embedding deployments that want to call ``run_once`` explicitly;
    it does not bypass any workflow or adapter gate.
    """

    strategy_id = STRATEGY_ID
    stage = "APPROVED"  # technical adapter lifecycle only; performance is unvalidated
    performance_status = "UNVALIDATED"

    def __init__(
        self,
        *,
        workflow: Any,
        settings: MT5Settings,
        clock: Any = None,
        auto_poll: bool = True,
        poll_interval_seconds: float = 30.0,
    ) -> None:
        self.workflow = workflow
        self.adapter = getattr(workflow, "adapter", None)
        self.settings = settings
        self.clock = clock or _utc_now
        self.auto_poll = bool(auto_poll)
        self.poll_interval_seconds = float(poll_interval_seconds)
        if self.poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds_must_be_positive")
        self.config, self._config_blockers = load_starter_config(settings)
        self.broker_review = read_symbol_review(
            None,
            settings.broker_symbol,
            expected_pair=STARTER_PAIR,
        )
        self.spec = self.broker_review.spec
        # The first explicit LIVE attach establishes the contract snapshot the
        # operator is asked to review.  Later polls may refresh display facts,
        # but cannot silently adopt a different contract specification.
        self._review_baseline_established = False
        self._review_baseline_valid = False
        self._reviewed_spec_version = ""
        #: A complete guided review may be persisted as non-secret account/spec
        #: facts.  It is still only reusable after a fresh attach reproduces the
        #: complete binding; no authority is restored by loading this profile.
        self._saved_review = saved_review(settings)
        self._saved_review_state = saved_review_state(settings)
        self._operator_review_fingerprint = ""
        self._operator_review_spec_version = ""
        if self._saved_review is not None:
            saved_account, saved_spec = self._saved_review
            self._operator_review_fingerprint = str(saved_account.get("fingerprint") or "")
            self._operator_review_spec_version = saved_spec
        self._review_account: dict[str, Any] = {}
        self._review_problem = ""
        self._running = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._run_lock = threading.RLock()
        self._state_lock = threading.RLock()
        self.last_signal: dict[str, Any] = {}
        self.last_outcome: dict[str, Any] = {}
        self.last_risk: dict[str, Any] = {}
        self.emergency_reason = ""

    @property
    def running(self) -> bool:
        return bool(self._running)

    def approve_active(self) -> bool:
        """Technical lifecycle fact consumed by the existing MT5 adapter."""

        return bool(
            self.running
            and not self.emergency_reason
            and self.config is not None
            and self.broker_review.valid
            and self.operator_review_valid
            and self.spec is not None
            and self.spec.validate().valid
        )

    def readiness_blockers(self) -> tuple[dict[str, str], ...]:
        blockers = list(self._config_blockers) + list(self.broker_review.blockers)
        if not self.operator_review_valid:
            if self._saved_review_state == "ready" and self._review_problem == "account_changed":
                blockers.append(
                    _blocker(
                        "strategy_saved_account_review_changed",
                        "The freshly read MT5 account facts differ from the saved reviewed account.",
                        "Review the new account and save the Strategy guided form again; execution remains blocked.",
                    )
                )
            elif self._saved_review_state == "ready" and self._review_problem == "symbol_changed":
                blockers.append(
                    _blocker(
                        "strategy_broker_metadata_changed",
                        "MT5 XAUUSD contract metadata differs from the saved reviewed specification.",
                        "Review the new facts and save the Strategy guided form again; execution remains blocked.",
                    )
                )
            else:
                blockers.append(
                    _blocker(
                        "strategy_operator_review_required",
                        "The guided account and broker review has not been recorded for this worker.",
                        "Complete and save the Strategy guided form after reviewing the current MT5 facts; execution remains blocked.",
                    )
                )
        if self.emergency_reason:
            blockers.append(
                _blocker(
                    "strategy_emergency_stop_active",
                    "The starter emergency stop is latched.",
                    "Review the reason and restart the workstation before starting the starter again.",
                )
            )
        # A saved-symbol mismatch can be reported by both the review and the
        # operator-binding check.  Present one stable blocker per reason.
        unique: dict[str, dict[str, str]] = {}
        for item in blockers:
            unique.setdefault(str(item.get("reason") or "strategy_blocked"), dict(item))
        return tuple(unique.values())

    def _review_view(self) -> dict[str, Any]:
        view = self.broker_review.view()
        view["reviewed_spec_version"] = self._reviewed_spec_version
        view["attach_review_required"] = not self._review_baseline_valid
        if not self._review_baseline_valid and view.get("status") == "REVIEWED":
            view["status"] = "ATTACH_REVIEW_REQUIRED"
        return view

    @property
    def operator_review_valid(self) -> bool:
        """Whether fresh account and contract facts exactly match a review."""

        if not self._operator_review_fingerprint or not self._operator_review_spec_version:
            return False
        if not self._review_baseline_valid or not self.broker_review.valid:
            return False
        if self.broker_review.spec_version != self._operator_review_spec_version:
            return False
        if self._saved_review is not None:
            matched, _reason = review_binding_matches(
                self.settings, self._review_account, self.broker_review.spec_version
            )
            if not matched:
                return False
        try:
            fingerprint = self.workflow.account_fingerprint()
        except Exception:
            return False
        return bool(fingerprint) and fingerprint == self._operator_review_fingerprint

    def mark_operator_reviewed(self, *, account_fingerprint: str = "") -> dict[str, Any]:
        """Bind the guided review to fresh account and broker facts.

        This method is called by the workstation only after the guided form's
        review checkboxes and fresh MT5 recheck have succeeded. It records the
        in-memory review and returns the non-secret facts for the guided save;
        it does not authorize, arm, start, or send.  The on-disk binding is
        written only by that guided save action.
        """

        review = self.refresh_broker_review()
        if review.get("status") != "REVIEWED" or review.get("attach_review_required"):
            return {"ok": False, "reason": "strategy_broker_attach_review_required"}
        try:
            actual = str(account_fingerprint or self.workflow.account_fingerprint() or "").strip()
        except Exception:
            actual = ""
        supplied = str(account_fingerprint or "").strip()
        if not actual or (supplied and supplied != actual):
            return {"ok": False, "reason": "strategy_account_identity_changed"}
        self._operator_review_fingerprint = actual
        self._operator_review_spec_version = self.broker_review.spec_version
        self._review_problem = ""
        return {
            "ok": True,
            "reviewed": True,
            "account_fingerprint": actual,
            "spec_version": self._operator_review_spec_version,
            "account": dict(self._review_account),
        }

    @staticmethod
    def _with_review_blocker(review: SymbolReview, blocker: dict[str, str]) -> SymbolReview:
        if blocker["reason"] in {item["reason"] for item in review.blockers}:
            return review
        return replace(review, blockers=tuple(review.blockers) + (blocker,))

    def refresh_broker_review(self, *, attach: bool = False, reuse_saved_review: bool = True) -> dict[str, Any]:
        """Refresh read-only MT5 facts; never connect, select, or send.

        ``attach=True`` establishes a fresh contract snapshot.  Launch and
        quick-start attaches reuse a saved binding only after an exact match;
        an explicit guided re-review can pass ``reuse_saved_review=False`` to
        retire the old binding for this review cycle.
        """

        terminal = None
        try:
            if self.adapter is not None and bool(getattr(self.adapter, "connected", False)):
                terminal = self.adapter.terminal
        except Exception:
            terminal = None
        account: dict[str, Any] = {}
        account_error = False
        if terminal is not None:
            try:
                account = account_binding_from_status(terminal.status())
            except Exception:
                account_error = True
        try:
            review = read_symbol_review(
                terminal,
                self.settings.broker_symbol,
                expected_pair=STARTER_PAIR,
            )
        except Exception:
            review = SymbolReview(
                symbol=str(self.settings.broker_symbol or ""),
                blockers=(
                    _blocker(
                        "strategy_broker_review_failed",
                        "The broker metadata review could not be completed.",
                        "Reconnect the explicit attach and review XAUUSD symbol_info before LIVE execution.",
                    ),
                ),
            )
        with self._state_lock:
            if attach and not reuse_saved_review:
                # This is an explicit new review cycle, not a launch reuse.
                # Retire the old binding in this worker so changed facts can be
                # reviewed and saved; the on-disk profile is changed only by
                # the guided save action.
                self._saved_review = None
                self._saved_review_state = "missing"
                self._operator_review_fingerprint = ""
                self._operator_review_spec_version = ""
            self._review_account = dict(account)
            matched = False
            comparison_reason = "missing"
            if self._saved_review is not None:
                matched, comparison_reason = review_binding_matches(
                    self.settings, account, review.spec_version
                )
                if account_error or not account:
                    review = self._with_review_blocker(
                        review,
                        _blocker(
                            "strategy_account_facts_unavailable",
                            "MT5 could not provide the fresh account facts required to reuse the saved review.",
                            "Reconnect and review the account and XAUUSD facts again; execution remains blocked.",
                        ),
                    )
                elif not matched and comparison_reason == "account_changed":
                    review = self._with_review_blocker(
                        review,
                        _blocker(
                            "strategy_saved_account_review_changed",
                            "The freshly read MT5 account facts differ from the saved reviewed account.",
                            "Review the new account and save the Strategy guided form again; execution remains blocked.",
                        ),
                    )
                elif not matched and comparison_reason == "symbol_changed":
                    review = self._with_review_blocker(
                        review,
                        _blocker(
                            "strategy_broker_metadata_changed",
                            "MT5 XAUUSD contract metadata differs from the saved reviewed specification.",
                            "Review the new facts and save the Strategy guided form again; execution remains blocked.",
                        ),
                    )
            self._review_problem = comparison_reason if self._saved_review is not None else ""
            if attach:
                self._review_baseline_established = True
                self._reviewed_spec_version = review.spec_version
            elif not self._review_baseline_established or not self._review_baseline_valid:
                review = self._with_review_blocker(
                    review,
                    _blocker(
                        "strategy_broker_attach_review_required",
                        "The explicit attach review has not accepted a valid broker contract snapshot.",
                        "Reconnect LIVE from Setup and review the displayed XAUUSD facts before execution.",
                    ),
                )
            elif review.spec_version != self._reviewed_spec_version:
                review = self._with_review_blocker(
                    review,
                    _blocker(
                        "strategy_broker_metadata_changed",
                        "MT5 contract metadata changed after the explicit attach review.",
                        "Review the new facts and reconnect LIVE from Setup; AXIOM will not silently adopt them.",
                    ),
                )
            self._review_baseline_valid = bool(review.valid)
            # A saved binding survives an attach only when every fresh fact
            # matches.  Profiles without one retain the old explicit-review
            # behavior: a new attach must be marked by the guided form again.
            if not review.valid or (attach and self._saved_review is None) or (self._saved_review is not None and not matched):
                self._operator_review_fingerprint = ""
                self._operator_review_spec_version = ""
            elif self._saved_review is not None:
                saved_account, saved_spec = self._saved_review
                self._operator_review_fingerprint = str(saved_account.get("fingerprint") or "")
                self._operator_review_spec_version = saved_spec
            self.broker_review = review
            self.spec = review.spec
            return self._review_view()

    def begin_broker_review(self, *, reuse_saved_review: bool = True) -> dict[str, Any]:
        """Establish a fresh snapshot on an explicit LIVE attach."""

        return self.refresh_broker_review(
            attach=True,
            reuse_saved_review=reuse_saved_review,
        )

    def start(self) -> dict[str, Any]:
        with self._state_lock:
            if self.emergency_reason:
                return {"started": False, "reason": "strategy_emergency_stop_active"}
            if not bool(getattr(self.workflow, "authorized", False)):
                return {"started": False, "reason": "live_authorization_required"}
            if not bool(getattr(self.adapter, "armed", False)):
                return {"started": False, "reason": "live_session_not_armed"}
            self.refresh_broker_review()
            if not self.broker_review.valid or self.spec is None or not self.spec.validate().valid:
                return {"started": False, "reason": "strategy_broker_review_incomplete"}
            if self.config is None:
                return {"started": False, "reason": "strategy_configuration_incomplete"}
            if not self.operator_review_valid:
                return {"started": False, "reason": "strategy_operator_review_required"}
            if self._running:
                return {"started": True, "reason": "already_running"}
            self._stop_event.clear()
            self._running = True
            if self.auto_poll:
                self._thread = threading.Thread(
                    target=self._run_loop,
                    name=f"{STRATEGY_ID}-worker",
                    daemon=True,
                )
                self._thread.start()
            return {"started": True, "reason": "started"}

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        if thread is not None and not thread.is_alive():
            self._thread = None

    def close(self) -> None:
        self.stop()

    def emergency_stop(self, *, reason: str = "operator_emergency_stop") -> dict[str, Any]:
        """Latch and revoke local authority immediately; never close a position."""

        self.emergency_reason = str(reason or "operator_emergency_stop")
        self._running = False
        self._stop_event.set()
        try:
            result = self.workflow.stop_session(reason=self.emergency_reason, close=False)
            view = result.view() if hasattr(result, "view") else {}
        except Exception:
            # The local gates are closed even if the workflow audit sink fails.
            self.stop()
            try:
                self.adapter.disarm(reason=self.emergency_reason)
            except Exception:
                pass
            try:
                revoke = getattr(self.workflow.mode, "revoke", None)
                if callable(revoke):
                    revoke(reason=self.emergency_reason)
            except Exception:
                pass
            view = {}
        # Do not rely on a best-effort workflow audit/disarm path during an
        # emergency.  Repeat the local revocations so a failing audit sink or
        # adapter callback cannot leave a mutation gate open.
        try:
            deactivate = getattr(self.adapter, "deactivate_execution", None)
            if callable(deactivate):
                deactivate(reason=self.emergency_reason)
        except Exception:
            pass
        try:
            disarm = getattr(self.adapter, "disarm", None)
            if callable(disarm):
                disarm(reason=self.emergency_reason)
        except Exception:
            pass
        try:
            revoke = getattr(self.workflow.mode, "revoke", None)
            if callable(revoke):
                revoke(reason=self.emergency_reason)
        except Exception:
            pass
        self._record_outcome(
            {
                "state": "EMERGENCY_STOPPED",
                "reason": self.emergency_reason,
                "sent": False,
                "message": "Emergency stop revoked local broker authority; no broker position was closed or changed.",
            }
        )
        return {"ok": True, "reason": self.emergency_reason, "workflow": view}

    def _run_loop(self) -> None:
        while not self._stop_event.wait(self.poll_interval_seconds):
            self.run_once()

    def _record_outcome(self, value: Mapping[str, Any]) -> None:
        with self._state_lock:
            self.last_outcome = dict(value)

    def _record_signal(self, value: Mapping[str, Any]) -> None:
        with self._state_lock:
            self.last_signal = dict(value)

    def _record_risk(self, value: Mapping[str, Any]) -> None:
        with self._state_lock:
            self.last_risk = dict(value)

    def _exact_symbol(self) -> tuple[str, Any]:
        if self.adapter is None:
            raise StrategyRefused("mt5_not_connected")
        if not self.broker_review.valid or self.spec is None:
            raise StrategyRefused("strategy_broker_review_incomplete")
        symbol = self.adapter.symbol_for(self.spec)
        if self.config is None or symbol != self.config.broker_symbol:
            raise StrategyRefused("strategy_broker_symbol_mismatch")
        info = self.adapter.terminal.symbol_info(symbol)
        if info is None:
            raise StrategyRefused("mt5_symbol_unavailable")
        return symbol, info

    def _account_currency(self) -> str:
        state = self.adapter.account_state()
        account = state.get("account") or {}
        currency = str(account.get("currency") or "").upper()
        if len(currency) != 3:
            raise StrategyRefused("strategy_account_currency_unavailable")
        return currency

    def _daily_risk(self, symbol: str) -> dict[str, Any]:
        """Read strategy-scoped daily P&L from broker evidence only."""

        now = self.clock()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise StrategyRefused("strategy_clock_time_basis_unconfirmed")
        now = now.astimezone(timezone.utc)
        start = datetime.combine(now.date(), datetime.min.time(), tzinfo=timezone.utc)
        end = start + timedelta(days=1)
        positions = [
            item
            for item in self.adapter.positions(symbol=symbol)
            if int(item.magic) == int(self.settings.magic)
        ]
        # Use the durable AXIOM write-ahead ledger to choose today's executions.
        # Its sent_at is UTC and survives restarts; broker deal timestamps are
        # not used for day membership because history_deals_get does not promise
        # a UTC basis. Each filled AXIOM order must then reconcile to exactly one
        # broker deal by its persisted deal ticket and full identity.
        try:
            records = self.adapter.repository.list_orders()
        except Exception as exc:
            raise StrategyRefused("strategy_order_ledger_unavailable", type(exc).__name__) from exc
        fingerprint = self.adapter.account_fingerprint()
        closed_net = Decimal(0)
        included_deals = []
        for record in records:
            if str(record.get("broker_id", "")).lower() != "mt5_terminal":
                continue
            if str(record.get("account_fingerprint", "")) != fingerprint:
                continue
            if int(record.get("magic") or 0) != int(self.settings.magic):
                continue
            if str(record.get("provider_symbol") or "").upper() != symbol.upper():
                continue
            raw_sent_at = record.get("sent_at")
            try:
                sent_at = raw_sent_at if isinstance(raw_sent_at, datetime) else datetime.fromisoformat(str(raw_sent_at))
            except (TypeError, ValueError) as exc:
                raise StrategyRefused("strategy_order_time_unavailable") from exc
            if sent_at.tzinfo is None or sent_at.utcoffset() is None:
                raise StrategyRefused("strategy_order_time_unavailable")
            sent_at = sent_at.astimezone(timezone.utc)
            if not start <= sent_at < end:
                continue
            state = str(record.get("state", "")).upper()
            if state == "REJECTED":
                if record.get("deal_ticket"):
                    raise StrategyRefused("strategy_rejected_order_has_fill")
                continue
            if state != "FILLED":
                raise StrategyRefused("strategy_order_outcome_unresolved")
            try:
                deal_ticket = int(record.get("deal_ticket") or 0)
            except (TypeError, ValueError, OverflowError) as exc:
                raise StrategyRefused("strategy_order_identity_invalid") from exc
            if deal_ticket <= 0:
                raise StrategyRefused("strategy_order_deal_unmatched")
            try:
                raw_deals = self.adapter.terminal.module.history_deals_get(ticket=deal_ticket)
            except Exception as exc:
                raise StrategyRefused("strategy_order_deal_unavailable", type(exc).__name__) from exc
            if raw_deals is None:
                raise StrategyRefused("strategy_order_deal_unavailable")
            try:
                matches = list(raw_deals)
            except Exception as exc:
                raise StrategyRefused("strategy_order_deal_invalid", type(exc).__name__) from exc
            if len(matches) != 1:
                raise StrategyRefused("strategy_order_deal_unmatched")
            deal = matches[0]
            def field(name: str, default: Any = None) -> Any:
                return deal.get(name, default) if isinstance(deal, Mapping) else getattr(deal, name, default)
            try:
                observed_ticket = int(field("ticket", 0) or 0)
                observed_magic = int(field("magic", 0) or 0)
                observed_order = int(field("order", 0) or 0)
                observed_position = int(field("position_id", 0) or 0)
                expected_order = int(record.get("order_ticket") or 0)
                expected_position = int(record.get("close_position_id") or record.get("position_id") or 0)
            except (TypeError, ValueError, OverflowError) as exc:
                raise StrategyRefused("strategy_order_deal_identity_invalid") from exc
            if (
                observed_ticket != deal_ticket
                or observed_magic != int(self.settings.magic)
                or str(field("symbol", "")).upper() != symbol.upper()
                or (expected_order and observed_order != expected_order)
                or (expected_position and observed_position != expected_position)
                or (record.get("broker_comment") and str(field("comment", "")) != str(record["broker_comment"]))
            ):
                raise StrategyRefused("strategy_order_deal_identity_conflict")
            try:
                profit, swap, commission = (
                    Decimal(str(field(name))) for name in ("profit", "swap", "commission")
                )
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise StrategyRefused("strategy_deal_pnl_unavailable") from exc
            if not all(value.is_finite() for value in (profit, swap, commission)):
                raise StrategyRefused("strategy_deal_pnl_unavailable")
            closed_net += profit + swap + commission
            included_deals.append(deal_ticket)
        open_net = Decimal(0)
        for position in positions:
            if position.profit is None or position.swap is None:
                raise StrategyRefused("strategy_position_pnl_unavailable")
            open_net += position.profit + position.swap
        daily_net = closed_net + open_net
        loss = max(Decimal(0), -daily_net)
        result = {
            "currency": self._account_currency(),
            "day_utc": now.date().isoformat(),
            "closed_deals": len(included_deals),
            "open_positions": len(positions),
            "closed_net": str(closed_net),
            "open_net": str(open_net),
            "daily_net": str(daily_net),
            "daily_loss": str(loss),
            "maximum_daily_loss": str(self.config.max_daily_loss) if self.config else "",
            "time_basis": TIME_BASIS_UTC,
            "source": "axiom_utc_order_ledger_exact_deals_and_positions",
        }
        self._record_risk(result)
        if self.config is not None and loss >= self.config.max_daily_loss:
            self.emergency_stop(reason="maximum_daily_loss_reached")
            result["emergency_stop"] = True
        return result

    def _signal(self) -> tuple[Any, OrderSide, datetime, list[Decimal]]:
        if self.config is None:
            raise StrategyRefused("strategy_configuration_incomplete")
        symbol, _info = self._exact_symbol()
        quote = self.adapter.quote(self.spec)
        validation = quote.validate(self.spec)
        if not validation.valid:
            raise StrategyRefused("strategy_quote_invalid", validation.reason)
        if quote.metadata.get("time_basis") != TIME_BASIS_UTC:
            raise StrategyRefused("strategy_quote_time_basis_unconfirmed")
        try:
            age = quote_age_seconds(self.clock(), quote.timestamp)
        except (TypeError, ValueError) as exc:
            raise StrategyRefused("strategy_quote_time_invalid") from exc
        maximum_age = float(self.config.max_quote_age_seconds)
        # Only an explicitly UTC-labelled quote reaches this check.  Do not
        # guess a broker offset or accept a future-dated quote as fresh.
        if age < 0 or age > maximum_age:
            raise StrategyRefused("strategy_quote_stale", f"age_seconds={age:.3f}")
        rows = self.adapter.terminal.rates(
            symbol,
            "1m",
            start=quote.timestamp - timedelta(minutes=5),
            end=quote.timestamp,
        )
        closes, bar_timestamp = completed_bid_closes(rows, quote.timestamp)
        side = signal_from_closes(closes)
        if side is None:
            self._record_signal(
                {
                    "state": "NO_SIGNAL",
                    "bar_timestamp": bar_timestamp.isoformat(),
                    "closes": [str(value) for value in closes],
                }
            )
            raise StrategyRefused("no_signal")
        self._record_signal(
            {
                "state": "SIGNAL",
                "strategy_id": STRATEGY_ID,
                "pair": self.spec.instrument_key,
                "broker_symbol": symbol,
                "side": side.value,
                "bar_timestamp": bar_timestamp.isoformat(),
                "closes": [str(value) for value in closes],
                "quote_timestamp": quote.timestamp.isoformat(),
                "executable_price": str(quote.executable_price(side)),
            }
        )
        return quote, side, bar_timestamp, closes

    def _check_position_limits(self, symbol: str, side: OrderSide) -> None:
        assert self.config is not None
        owned = [
            item
            for item in self.adapter.positions(symbol=symbol)
            if int(item.magic) == int(self.settings.magic)
        ]
        if len(owned) >= self.config.max_open_positions:
            raise StrategyRefused("strategy_max_open_positions_reached")
        if any(item.side != side.value for item in owned):
            raise StrategyRefused("strategy_position_direction_conflict")
        total = sum((item.volume for item in owned), Decimal(0))
        if total + self.config.order_volume > self.config.max_symbol_volume:
            raise StrategyRefused("strategy_max_symbol_volume_exceeded")

    def _check_trade_risk(
        self,
        *,
        symbol: str,
        info: Any,
        side: OrderSide,
        quote: Any,
    ) -> dict[str, Any]:
        assert self.config is not None
        price = quote.executable_price(side)
        requirement = self.adapter.stop_requirement(self.spec, symbol=symbol, info=info)
        if not requirement.get("valid"):
            raise StrategyRefused(
                str(requirement.get("reason") or "strategy_protective_stop_unavailable"),
                str(requirement.get("detail") or ""),
            )
        stop_price, problem = protective_stop_price(
            side=side.value,
            reference=price,
            point=info.point,
            digits=info.digits,
            points=int(requirement["distance_points"]),
            stops_level=int(info.stops_level or 0),
        )
        if stop_price is None:
            raise StrategyRefused(problem or "strategy_protective_stop_unavailable")
        gross_profit = profit_for_order(
            self.adapter.terminal,
            side=side.value,
            symbol=symbol,
            volume=self.config.order_volume,
            price_open=price,
            price_close=stop_price,
        )
        if gross_profit is None or gross_profit >= 0:
            raise StrategyRefused("strategy_stop_loss_estimate_unavailable")
        estimated_loss = -gross_profit + self.config.cost_allowance
        result = {
            "currency": self._account_currency(),
            "entry_price": str(price),
            "stop_price": str(stop_price),
            "gross_stop_loss": str(-gross_profit),
            "cost_allowance": str(self.config.cost_allowance),
            "estimated_loss_with_allowance": str(estimated_loss),
            "maximum_loss_per_trade": str(self.config.max_loss_per_trade),
            "order_volume": str(self.config.order_volume),
            "protective_stop": str(requirement.get("declared") or ""),
            "exit_policy": self.config.exit_policy,
            "take_profit_points": (
                "" if self.config.take_profit_points is None else str(self.config.take_profit_points)
            ),
        }
        self._record_risk(result)
        if estimated_loss > self.config.max_loss_per_trade:
            raise StrategyRefused("strategy_max_loss_per_trade_exceeded")
        return result

    def _request_id(self, bar_timestamp: datetime, side: OrderSide) -> str:
        stamp = bar_timestamp.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        return f"{STRATEGY_ID}:{stamp}:{side.value}"

    def _safety_stop_if_needed(self, reason: str) -> None:
        safety_prefixes = (
            "mt5_account_",
            "mt5_terminal_",
            "mt5_selected_",
            "mt5_execution_",
            "mt5_not_connected",
            "mt5_symbol_",
            "mt5_trading_not_armed",
            "live_authorization_account_changed",
            "live_execution_session_not_running",
        )
        if reason.startswith(safety_prefixes) or not bool(getattr(self.adapter, "armed", False)):
            try:
                self.workflow.stop_session(reason=f"strategy_safety_stop:{reason}", close=False)
            except Exception:
                self.stop()

    def run_once(self) -> dict[str, Any]:
        """Evaluate one poll and, only after every gate, route at most one order."""

        with self._run_lock:
            if not self.running:
                return {"state": "NOT_RUNNING", "sent": False, "reason": "worker_not_running"}
            if self.emergency_reason or self.config is None:
                return {"state": "REFUSED", "sent": False, "reason": self.emergency_reason or "strategy_configuration_incomplete"}
            try:
                self.refresh_broker_review()
                if not self.broker_review.valid or self.spec is None or not self.spec.validate().valid:
                    reason = (
                        self.broker_review.blockers[0]["reason"]
                        if self.broker_review.blockers
                        else "strategy_broker_review_incomplete"
                    )
                    outcome = {"state": "REFUSED", "sent": False, "reason": reason}
                    self._record_outcome(outcome)
                    self._safety_stop_if_needed("mt5_symbol_review_failed")
                    return outcome
                symbol, info = self._exact_symbol()
                daily = self._daily_risk(symbol)
                if daily.get("emergency_stop"):
                    return {
                        "state": "EMERGENCY_STOPPED",
                        "reason": "maximum_daily_loss_reached",
                        "sent": False,
                    }
                quote, side, bar_timestamp, _closes = self._signal()
                self._check_position_limits(symbol, side)
                self._check_trade_risk(symbol=symbol, info=info, side=side, quote=quote)
                request_id = self._request_id(bar_timestamp, side)
                repository = getattr(self.adapter, "repository", None)
                getter = getattr(repository, "get_order", None)
                if not callable(getter):
                    raise StrategyRefused("strategy_order_history_unavailable")
                if getter(request_id) is not None:
                    raise StrategyRefused("strategy_request_already_recorded")
                currency = self._account_currency()
                intent = LiveOrderIntent(
                    request_id=request_id,
                    pair=self.spec.pair,
                    side=side,
                    quantity=self.config.order_volume,
                    executable_price=quote.executable_price(side),
                    account_currency=currency,
                    evaluated_at=quote.timestamp,
                    strategy_id=STRATEGY_ID,
                    spec_version=self.spec.spec_version,
                    instrument_type=self.spec.instrument_type,
                    instrument_id=self.spec.instrument_id,
                )
                decision = self.workflow.approve_intent(intent)
                if not decision.allowed:
                    self._record_outcome(
                        {
                            "request_id": request_id,
                            "state": "REFUSED",
                            "reason": decision.reason,
                            "sent": False,
                        }
                    )
                    self._safety_stop_if_needed(decision.reason)
                    return dict(self.last_outcome)
                receipt = self.workflow.submit_approved(decision, intent, spec=self.spec)
                outcome = {
                    "request_id": request_id,
                    "state": str(receipt.state),
                    "reason": str(getattr(receipt.outcome, "retcode_name", "") or receipt.state),
                    "sent": True,
                    "stop_verified": False,
                    "broker_symbol": symbol,
                    "side": side.value,
                    "volume": str(self.config.order_volume),
                }
                try:
                    record = getter(request_id) or {}
                    protection = record.get("protective_stop") or {}
                    outcome["stop_verified"] = protection.get("verified") is True
                    # A fill can itself cross the daily limit.  Re-read broker
                    # evidence after the request instead of waiting for the next
                    # poll with authority still open.
                    daily_after = self._daily_risk(symbol)
                    if daily_after.get("emergency_stop"):
                        outcome["emergency_stop"] = True
                        outcome["reason"] = "maximum_daily_loss_reached"
                except Exception as error:
                    # The broker request has already been attempted.  Never
                    # downgrade this to a clean refusal or permit a retry.
                    outcome["state"] = "UNRESOLVED"
                    outcome["reason"] = _reason(error, "strategy_post_order_readback_failed")
                    outcome["stop_verified"] = False
                    self._record_outcome(outcome)
                    try:
                        self.workflow.stop_session(reason="strategy_post_order_readback_failed", close=False)
                    except Exception:
                        self.stop()
                    return outcome
                self._record_outcome(outcome)
                if not bool(getattr(self.adapter, "armed", False)) or str(receipt.state) in {"UNRESOLVED", "PARTIAL", "ACCEPTED"} or outcome.get("emergency_stop"):
                    self._safety_stop_if_needed("strategy_execution_safety_stop")
                return outcome
            except Exception as error:
                reason = _reason(error)
                if reason == "no_signal":
                    return {"state": "NO_SIGNAL", "sent": False, "reason": reason}
                outcome = {
                    "state": "REFUSED",
                    "reason": reason,
                    "sent": False,
                    "detail": str(getattr(error, "detail", "") or ""),
                }
                self._record_outcome(outcome)
                self._safety_stop_if_needed(reason)
                return outcome

    def view(self) -> dict[str, Any]:
        with self._state_lock:
            return {
                "strategy_id": STRATEGY_ID,
                "name": STRATEGY_NAME,
                "performance_status": self.performance_status,
                "running": self.running,
                "operator_reviewed": self.operator_review_valid,
                "operator_review": {
                    "account_fingerprint": self._operator_review_fingerprint if self.operator_review_valid else "",
                    "spec_version": self._operator_review_spec_version if self.operator_review_valid else "",
                },
                "broker_symbol": self.settings.broker_symbol,
                "pair": self.broker_review.pair or (self.spec.instrument_key if self.spec is not None else ""),
                "instrument_type": (
                    self.spec.instrument_type
                    if self.spec is not None
                    else self.broker_review.instrument_type
                ),
                "instrument_id": (
                    self.spec.instrument_id
                    if self.spec is not None
                    else self.broker_review.instrument_id
                ),
                "broker_review": self._review_view(),
                "configuration": self.settings.strategy_view(),
                "blockers": [dict(item) for item in self.readiness_blockers()],
                "last_signal": dict(self.last_signal),
                "last_outcome": dict(self.last_outcome),
                "last_risk": dict(self.last_risk),
                "emergency_stop": {
                    "active": bool(self.emergency_reason),
                    "reason": self.emergency_reason,
                },
                "auto_poll": self.auto_poll,
            }


__all__ = [
    "STRATEGY_ID",
    "STRATEGY_NAME",
    "STARTER_PAIR",
    "StarterRiskConfig",
    "StarterStrategyWorker",
    "StrategyRefused",
    "completed_bid_closes",
    "load_starter_config",
    "signal_from_closes",
]
