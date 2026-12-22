"""FakeMT5-only regressions for broker-reported precious-metals CFD review."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from axiom_forex.brokers.mt5.review import read_symbol_review
from axiom_forex.brokers.mt5.symbols import cross_check
from axiom_forex.brokers.mt5.terminal import MT5AttachTarget, MT5DataRefused, MT5Terminal
from axiom_forex.live.approval import LiveOrderIntent
from axiom_forex.strategies.m1_trend import STRATEGY_ID, StarterStrategyWorker
from axiom_forex.workstation.guided import validate_guided_form, values_from_profile
from tests.fake_mt5 import FakeMT5
from tests.test_live_workstation import (
    ACCOUNT_LOGIN,
    SERVER,
    TERMINAL_PATH,
    TERMINAL_PID,
    make_stack,
    select_and_attach,
)
from tests.test_starter_strategy import CLOCK, NOW, guided_values, starter_profile


# This is deliberately a complete, standalone record.  In particular it does
# not inherit currency_base/currency_profit from FakeMT5's EURUSD template.
CFD_SYMBOL: dict[str, Any] = {
    "description": "Gold",
    "digits": 2,
    "point": 0.01,
    "trade_contract_size": 100.0,
    "volume_min": 0.01,
    "volume_step": 0.01,
    "volume_max": 50.0,
    "currency_margin": "USD",
    "trade_mode": 4,
    "filling_mode": 3,  # Fill or Kill + Immediate or Cancel
    "spread": 1,
    "trade_stops_level": 5,
    "trade_freeze_level": 0,
    "trade_calc_mode": 2,  # SYMBOL_CALC_MODE_CFD
    "sector_name": "Precious Metals",
    "trade_tick_size": 0.01,
    "trade_tick_value": 0.01,
    "trade_exemode": 2,  # Market execution
    "swap_mode": 2,
    "swap_long": -7,
    "swap_short": -4,
    "swap_rollover3days": 3,
    "friday_multiplier": 3,
    "commission": "USD 6 per lot",
    "commission_min": 0.01,
    "bid": 2000.0,
    "ask": 2000.01,
    "time": int(NOW.timestamp()),
}


def cfd_record(**overrides: Any) -> dict[str, Any]:
    record = dict(CFD_SYMBOL)
    record.update(overrides)
    return record


def cfd_fake(record: dict[str, Any] | None = None) -> FakeMT5:
    return FakeMT5(
        account_login=ACCOUNT_LOGIN,
        account_server=SERVER,
        terminal_path=TERMINAL_PATH,
        terminal_pid=TERMINAL_PID,
        timestamp_basis="UTC",  # explicit synthetic evidence for quote-path tests
        default_symbol=False,
        symbols={"XAUUSD": record or cfd_record()},
    )


def fake_terminal(fake: FakeMT5) -> MT5Terminal:
    symbol = next(iter(fake.symbols))
    fake.symbols[symbol]["time"] = int(NOW.timestamp())
    terminal = MT5Terminal(
        MT5AttachTarget(terminal_path=TERMINAL_PATH), module=fake
    )
    # This is the same injected terminal boundary used by the review tests; no
    # initialize/login or real terminal is involved.
    terminal.clock = lambda: NOW
    terminal._connected = True
    return terminal


def worker_stack(tmp_path: Path, *, profile=None, fake: FakeMT5 | None = None):
    profile = profile or starter_profile(protective_stops={"XAUUSD": "300 points"})
    fake = fake or cfd_fake()
    stack = make_stack(tmp_path, fake=fake, profile=profile)
    worker = StarterStrategyWorker(
        workflow=stack.workflow,
        settings=profile,
        clock=CLOCK,
        auto_poll=False,
    )
    stack.worker = worker
    stack.workflow.session_factory = lambda: worker
    stack.workflow.session = worker
    stack.workflow.clock = CLOCK
    stack.adapter.clock = CLOCK
    stack.adapter.lifecycle_lookup = (
        lambda strategy_id: worker if strategy_id == STRATEGY_ID else None
    )
    select_and_attach(stack)
    return stack, worker


def close_stack(stack: Any, worker: StarterStrategyWorker) -> None:
    worker.stop()
    stack.close()


def test_valid_cfd_review_uses_exact_symbol_without_fx_legs(tmp_path: Path) -> None:
    fake = cfd_fake()
    terminal = fake_terminal(fake)
    review = read_symbol_review(terminal, "XAUUSD", expected_pair="XAU/USD")

    assert review.valid, review.blockers
    assert review.pair == ""
    assert review.spec is not None
    assert review.spec.instrument_type == "CFD"
    assert review.spec.instrument_id == "XAUUSD"
    assert review.spec.instrument_key == "XAUUSD"
    assert review.spec.canonical_pair is None
    assert terminal.resolve_symbol(review.spec) == "XAUUSD"
    assert review.facts["calculation"] == "CFD"
    assert review.facts["sector"] == "Precious Metals"
    assert review.facts["tick_size"] == "0.01"
    assert review.facts["tick_value"] == "0.01"
    assert review.facts["execution"] == "Market"
    assert review.facts["currency_base"] is None
    assert review.facts["currency_profit"] is None
    assert "commission" in review.facts["api_unconfirmed"]
    assert "friday_multiplier" in review.facts["api_unconfirmed"]
    assert fake.send_requests == []
    assert fake.symbol_select_calls == []

    quote = terminal.quote(review.spec, "XAUUSD")
    assert quote.validate(review.spec).valid
    intent = LiveOrderIntent(
        request_id="cfd-read-only-intent",
        pair=review.spec.pair,
        side="BUY",
        quantity="0.01",
        executable_price=quote.ask,
        account_currency="USD",
        evaluated_at=quote.timestamp,
        strategy_id=STRATEGY_ID,
        spec_version=review.spec.spec_version,
        instrument_type=review.spec.instrument_type,
        instrument_id=review.spec.instrument_id,
    )
    assert intent.validate().valid
    assert intent.canonical_pair is None
    assert intent.instrument_key == "XAUUSD"


def test_cfd_profit_currency_is_metadata_not_a_required_fx_leg() -> None:
    fake = cfd_fake(cfd_record(currency_profit="USD"))
    review = read_symbol_review(
        fake_terminal(fake), "XAUUSD", expected_pair="XAU/USD"
    )
    assert review.valid, review.blockers
    assert review.pair == ""
    assert review.facts["currency_profit"] == "USD"
    assert review.spec is not None and review.spec.profit_currency == "USD"


@pytest.mark.parametrize(
    ("field", "aliases"),
    [
        ("trade_contract_size", ("trade_contract_size",)),
        ("volume_max", ("volume_max",)),
        ("trade_calc_mode", ("trade_calc_mode", "calculation")),
        ("sector_name", ("sector_name", "sector", "category", "category_name")),
        ("trade_tick_size", ("trade_tick_size", "tick_size")),
        ("trade_tick_value", ("trade_tick_value", "tick_value")),
        ("trade_exemode", ("trade_exemode", "execution")),
    ],
)
def test_missing_required_cfd_fields_block_review(
    field: str, aliases: tuple[str, ...]
) -> None:
    record = cfd_record()
    for alias in aliases:
        record.pop(alias, None)
    fake = cfd_fake(record)
    review = read_symbol_review(
        fake_terminal(fake), "XAUUSD", expected_pair="XAU/USD"
    )
    assert not review.valid
    reasons = {item["reason"] for item in review.blockers}
    assert reasons & {
        "strategy_broker_spec_invalid",
        "strategy_cfd_classification_required",
        "strategy_cfd_sector_unsupported",
        "mt5_symbol_spec_mismatch",
    }
    assert fake.send_requests == []


@pytest.mark.parametrize(
    "field", ["digits", "trade_tick_size", "trade_tick_value", "trade_stops_level"]
)
def test_blank_required_cfd_fields_are_not_defaulted_to_zero(field: str) -> None:
    record = cfd_record()
    record[field] = None
    review = read_symbol_review(
        fake_terminal(cfd_fake(record)), "XAUUSD", expected_pair="XAU/USD"
    )
    assert not review.valid
    assert "strategy_broker_spec_invalid" in {
        item["reason"] for item in review.blockers
    }


def test_changed_cfd_metadata_requires_new_explicit_review(tmp_path: Path) -> None:
    stack, worker = worker_stack(tmp_path)
    try:
        assert worker.mark_operator_reviewed()["ok"] is True
        original_version = worker.broker_review.spec_version
        record = dict(stack.fake.symbols["XAUUSD"])
        record["volume_max"] = 60.0
        stack.fake.symbols["XAUUSD"] = record

        changed = worker.refresh_broker_review()
        assert changed["status"] == "BLOCKED"
        assert "strategy_broker_metadata_changed" in {
            item["reason"] for item in changed["blockers"]
        }
        assert worker.operator_review_valid is False
        assert stack.fake.send_requests == []

        accepted = worker.begin_broker_review()
        assert accepted["status"] == "REVIEWED"
        assert accepted["reviewed_spec_version"] != original_version
        assert worker.operator_review_valid is False
        assert worker.mark_operator_reviewed()["ok"] is True
        assert worker.operator_review_valid is True
        assert stack.fake.send_requests == []
    finally:
        close_stack(stack, worker)


def test_cfd_readiness_still_requires_risk_choices_and_operator_review(tmp_path: Path) -> None:
    incomplete = starter_profile(
        order_volume="", protective_stops={"XAUUSD": "300 points"}
    )
    stack, worker = worker_stack(tmp_path, profile=incomplete)
    try:
        assert worker.broker_review.valid
        reasons = {item["reason"] for item in worker.readiness_blockers()}
        assert "strategy_missing_order_volume" in reasons
        assert "strategy_operator_review_required" in reasons
        assert worker.approve_active() is False
        assert worker.running is False
        assert stack.fake.send_requests == []
    finally:
        close_stack(stack, worker)

    complete_profile = starter_profile(protective_stops={"XAUUSD": "300 points"})
    stack, worker = worker_stack(tmp_path / "complete", profile=complete_profile)
    try:
        assert worker.broker_review.valid
        assert worker.operator_review_valid is False
        assert "strategy_operator_review_required" in {
            item["reason"] for item in worker.readiness_blockers()
        }
        assert worker.start()["started"] is False
        assert worker.mark_operator_reviewed()["ok"] is True
        assert worker.operator_review_valid is True
        assert worker.readiness_blockers() == ()
        # Review is not authorization, arming, Start, or an order.
        assert stack.workflow.authorized is False
        assert stack.adapter.armed is False
        assert worker.running is False
        assert stack.fake.send_requests == []
    finally:
        close_stack(stack, worker)


def test_alias_supplied_cfd_metadata_is_explicitly_unconfirmed() -> None:
    record = cfd_record()
    for field in (
        "trade_calc_mode",
        "sector_name",
        "trade_tick_size",
        "trade_tick_value",
        "trade_exemode",
        "filling_mode",
    ):
        record.pop(field, None)
    record.update(
        calculation="CFD",
        sector="Precious Metals",
        tick_size=0.01,
        tick_value=0.01,
        execution="Market",
        filling="Fill or Kill, Immediate or Cancel",
    )
    review = read_symbol_review(
        fake_terminal(cfd_fake(record)), "XAUUSD", expected_pair="XAU/USD"
    )
    assert review.valid, review.blockers
    assert review.spec is not None and review.spec.is_cfd
    unconfirmed = {item["field"]: item["status"] for item in review.unconfirmed}
    for field in ("calculation", "sector", "tick_size", "tick_value", "execution", "filling"):
        assert unconfirmed[field] == "OPERATOR_SUPPLIED_ALIAS_NOT_CONFIRMED_BY_SYMBOL_INFO"
    assert review.facts["currency_base"] is None
    assert review.facts["currency_profit"] is None


def test_explicit_non_cfd_xauusd_metadata_never_falls_back_to_fx() -> None:
    record = cfd_record(
        trade_calc_mode=0,
        currency_base="XAU",
        currency_profit="USD",
    )
    review = read_symbol_review(
        fake_terminal(cfd_fake(record)), "XAUUSD", expected_pair="XAU/USD"
    )
    assert not review.valid
    assert review.spec is None
    assert "strategy_cfd_classification_required" in {
        item["reason"] for item in review.blockers
    }
    assert review.view()["instrument_type"] == "UNCONFIRMED"
    assert review.view()["instrument_id"] == "XAUUSD"


def test_conflicting_specific_cfd_modes_block_review() -> None:
    record = cfd_record(trade_calc_mode=2, calculation="CFD_INDEX")
    review = read_symbol_review(
        fake_terminal(cfd_fake(record)), "XAUUSD", expected_pair="XAU/USD"
    )
    assert not review.valid
    assert review.spec is None
    assert "strategy_cfd_classification_required" in {
        item["reason"] for item in review.blockers
    }


def test_precious_metals_metadata_never_produces_fx_spec_for_other_symbols() -> None:
    record = cfd_record(
        trade_calc_mode=0,
        currency_base="XAU",
        currency_profit="USD",
    )
    fake = FakeMT5(default_symbol=False, symbols={"GOLD.pro": record})
    review = read_symbol_review(fake_terminal(fake), "GOLD.pro")
    assert not review.valid
    assert review.spec is None
    assert review.instrument_type == "UNCONFIRMED"
    assert "strategy_cfd_classification_required" in {
        item["reason"] for item in review.blockers
    }


def test_explicit_exchange_mode_is_not_silently_fx() -> None:
    record = cfd_record(
        trade_calc_mode=32,  # SYMBOL_CALC_MODE_EXCH_STOCKS
        sector_name="Financial",
        currency_base="XAU",
        currency_profit="USD",
    )
    fake = FakeMT5(default_symbol=False, symbols={"STOCK.pro": record})
    review = read_symbol_review(fake_terminal(fake), "STOCK.pro")
    assert not review.valid
    assert review.spec is None
    assert review.instrument_type == "UNCONFIRMED"
    assert "strategy_cfd_classification_required" in {
        item["reason"] for item in review.blockers
    }


def test_blank_calculation_label_does_not_fall_back_to_fx() -> None:
    record = cfd_record(trade_calc_mode=None, sector_name="Financial")
    fake = FakeMT5(default_symbol=False, symbols={"BLANK.pro": record})
    review = read_symbol_review(fake_terminal(fake), "BLANK.pro")
    assert not review.valid
    assert review.spec is None
    assert review.instrument_type == "UNCONFIRMED"


def test_cfd_calculation_conflict_is_unconfirmed_for_other_symbols() -> None:
    record = cfd_record(trade_calc_mode=2, calculation="CFD_INDEX")
    fake = FakeMT5(default_symbol=False, symbols={"GOLD.pro": record})
    review = read_symbol_review(fake_terminal(fake), "GOLD.pro")
    assert not review.valid
    assert review.spec is None
    assert review.instrument_type == "UNCONFIRMED"
    assert "strategy_cfd_classification_required" in {
        item["reason"] for item in review.blockers
    }


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("trade_exemode", 1, "mt5_symbol_execution_mismatch"),
        ("filling_mode", 1, "mt5_symbol_filling_mismatch"),
    ],
)
def test_changed_cfd_execution_and_filling_fail_pre_submission_crosscheck(
    field: str, value: int, reason: str
) -> None:
    fake = cfd_fake()
    terminal = fake_terminal(fake)
    review = read_symbol_review(terminal, "XAUUSD", expected_pair="XAU/USD")
    assert review.spec is not None
    changed_record = cfd_record(**{field: value})
    fake.symbols["XAUUSD"] = changed_record
    changed_info = terminal.symbol_info("XAUUSD")
    checked = cross_check(review.spec, changed_info)
    assert not checked.trading_ok
    assert reason in checked.errors


def test_changed_cfd_tick_metadata_requires_new_review(tmp_path: Path) -> None:
    stack, worker = worker_stack(tmp_path)
    try:
        assert worker.mark_operator_reviewed()["ok"] is True
        record = dict(stack.fake.symbols["XAUUSD"])
        record["trade_tick_value"] = 0.02
        stack.fake.symbols["XAUUSD"] = record
        changed = worker.refresh_broker_review()
        assert "strategy_broker_metadata_changed" in {
            item["reason"] for item in changed["blockers"]
        }
        assert worker.operator_review_valid is False
        assert stack.fake.send_requests == []
    finally:
        close_stack(stack, worker)


def test_cfd_strategy_page_shows_confirmation_labels(tmp_path: Path) -> None:
    stack, worker = worker_stack(tmp_path)
    try:
        assert worker.mark_operator_reviewed()["ok"] is True
        status, html = stack.app.page("/strategy")
        assert status == 200
        assert "Precious Metals" in html
        assert "API CONFIRMATION" in html
        assert "NOT_CONFIRMED_BY_MT5_SYMBOL_INFO" in html
        assert "Instrument: CFD" in html
        assert "Exact symbol: XAUUSD" in html
        assert stack.fake.send_requests == []
    finally:
        close_stack(stack, worker)


def test_exact_cfd_stop_key_is_preserved_by_guided_validation() -> None:
    profile = starter_profile(
        protective_stops={"XAUUSD": "300 points", "EUR/USD": "30 points"}
    )
    displayed = values_from_profile(profile)
    assert displayed["protective_stop_points"] == "300"
    candidate = validate_guided_form(profile, guided_values())
    assert candidate.protective_stops == {
        "XAUUSD": "300 points",
        "EUR/USD": "30 points",
    }


def test_cfd_symbol_resolution_does_not_normalize_case() -> None:
    terminal = fake_terminal(cfd_fake())
    review = read_symbol_review(terminal, "XAUUSD", expected_pair="XAU/USD")
    assert review.spec is not None
    different_case = replace(
        review.spec,
        instrument_id="xauusd",
        provider_aliases={"mt5": "xauusd"},
    )
    with pytest.raises(MT5DataRefused) as refused:
        terminal.resolve_symbol(different_case)
    assert refused.value.reason == "mt5_symbol_unresolved"
