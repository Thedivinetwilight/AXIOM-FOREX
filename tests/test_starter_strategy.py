"""End-to-end FakeMT5 tests for the AXIOM M1 Trend Starter path."""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from axiom_forex.config.mt5 import MT5ExecutionMode, MT5Settings, load_settings_file, mt5_settings_document, settings_from_document
from axiom_forex.brokers.mt5.review import read_symbol_review
from axiom_forex.brokers.mt5.terminal import quote_age_seconds
import axiom_forex.workstation.app as workstation_app_module
import axiom_forex.workstation.launch as launch_module
from axiom_forex.workstation.launch import _build_live_workflow
from axiom_forex.workstation.session import ConnectionRefused
from axiom_forex.strategies.m1_trend import (
    STRATEGY_ID,
    StarterStrategyWorker,
    completed_bid_closes,
    load_starter_config,
    signal_from_closes,
)
from axiom_forex.database.repository import ForexRepository
from tests.fake_mt5 import FakeMT5, make_history_deal, make_position
from tests.test_live_workstation import (
    ACCOUNT_LOGIN,
    SERVER,
    TERMINAL_PATH,
    TERMINAL_PID,
    authorize_and_arm,
    form,
    make_stack,
    select_and_attach,
    settings,
    start,
)

NOW = datetime(2026, 3, 1, 12, 3, 30, tzinfo=timezone.utc)
CLOCK = lambda: NOW
TEST_BROKER_SYMBOL = "XAUUSD"


def starter_profile(**overrides: Any):
    values = {
        "broker_symbol": TEST_BROKER_SYMBOL,
        "order_volume": "0.01",
        "max_loss_per_trade": "100",
        "max_daily_loss": "500",
        "cost_allowance": "1",
        "max_open_positions": "2",
        "max_symbol_volume": "0.10",
        "max_quote_age_seconds": "5",
        "exit_policy": "TAKE_PROFIT",
        "take_profit_points": "300",
        "exit_policy_reviewed": True,
        "emergency_stop_enabled": True,
        "protective_stops": {"XAU/USD": "300 points"},
    }
    values.update(overrides)
    return replace(settings(), **values)


def rate(time: datetime, close: float) -> dict[str, Any]:
    return {
        "time": int(time.timestamp()),
        "open": close - 0.01,
        "high": close + 0.01,
        "low": close - 0.02,
        "close": close,
        "tick_volume": 10,
        "real_volume": 1,
        "spread": 12,
    }


def fake_with_rising_bars(**kwargs: Any) -> FakeMT5:
    values = {
        "account_login": ACCOUNT_LOGIN,
        "account_server": SERVER,
        "terminal_path": TERMINAL_PATH,
        "terminal_pid": TERMINAL_PID,
        "symbols": {
            TEST_BROKER_SYMBOL: {
                "description": "Gold vs US Dollar — FakeMT5 only",
                "digits": 2,
                "point": 0.01,
                "trade_contract_size": 100.0,
                "volume_min": 0.01,
                "volume_max": 100.0,
                "volume_step": 0.01,
                "currency_base": "XAU",
                "currency_profit": "USD",
                "currency_margin": "XAU",
                "trade_mode": 4,
                "filling_mode": 1,
                "spread": 20,
                "trade_stops_level": 30,
                "trade_freeze_level": 0,
                "swap_long": 1.25,
                "swap_short": -0.50,
                "swap_mode": 0,
                "swap_rollover3days": 3,
                "time": int(NOW.timestamp()),
                "bid": 2000.00,
                "ask": 2000.20,
            }
        },
        "rates": [
            rate(NOW.replace(hour=12, minute=0, second=0), 1997.00),
            rate(NOW.replace(hour=12, minute=1, second=0), 1998.00),
            rate(NOW.replace(hour=12, minute=2, second=0), 1999.00),
        ],
    }
    values.setdefault("timestamp_basis", "UTC")  # explicit synthetic test evidence
    values.update(kwargs)
    return FakeMT5(**values)


def guided_values(**overrides: Any) -> dict[str, str]:
    """A complete operator form; tests remove individual fields for refusals."""

    values = {
        "broker_symbol": TEST_BROKER_SYMBOL,
        "mode": MT5ExecutionMode.OBSERVE_ONLY.value,
        "protective_stop_points": "300",
        "order_volume": "0.01",
        "max_loss_per_trade": "100",
        "max_daily_loss": "500",
        "cost_allowance": "1",
        "max_open_positions": "2",
        "max_symbol_volume": "0.10",
        "max_quote_age_seconds": "5",
        "exit_policy": "TAKE_PROFIT",
        "take_profit_points": "300",
        "exit_policy_reviewed": "yes",
        "emergency_stop_enabled": "yes",
        "account_reviewed": "yes",
        "broker_reviewed": "yes",
        "costs_reviewed": "yes",
    }
    values.update(overrides)
    return values


@pytest.fixture
def guided_stack(tmp_path: Path):
    """Build the stock launcher wiring around an attached FakeMT5 terminal."""

    created = []

    def make(*, profile=None, attach: bool = True):
        profile = profile or replace(starter_profile(), mode=MT5ExecutionMode.OBSERVE_ONLY)
        fake = fake_with_rising_bars()
        stack = make_stack(tmp_path, fake=fake, profile=profile)
        old_live = stack.app.live

        def rebuild(replacement):
            stack.app.live = _build_live_workflow(stack.app, replacement, tmp_path / "mt5_settings.local.json")
            stack.app.settings = replacement
            stack.app.settings_reason = ""

        stack.app.setup_runtime_rebuilder = rebuild
        initial_live = _build_live_workflow(stack.app, profile, tmp_path / "mt5_settings.local.json")
        stack.app.live = initial_live
        if attach:
            select_and_attach(stack)
        created.append((stack, old_live, initial_live))
        return stack

    yield make
    for stack, old_live, initial_live in created:
        current = stack.app.live
        if current is not None and current is not old_live:
            current.stop_session(close=True)
            current.adapter.repository.close()
        if initial_live is not current and initial_live is not old_live:
            initial_live.stop_session(close=True)
            initial_live.adapter.repository.close()
        if old_live is not None:
            old_live.stop_session(close=True)
        stack.close()


@pytest.fixture
def starter_factory(tmp_path: Path):
    created = []

    def make(*, profile=None, fake=None, repository=None):
        profile = profile or starter_profile()
        fake = fake or fake_with_rising_bars()
        stack = make_stack(tmp_path, fake=fake, profile=profile, repository=repository)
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
        created.append((stack, worker))
        select_and_attach(stack)
        assert worker.mark_operator_reviewed()["ok"] is True
        authorize_and_arm(stack)
        start(stack)
        assert fake.send_requests == []
        return stack, worker

    yield make
    for stack, worker in created:
        worker.stop()
        stack.close()


def test_three_completed_bid_bars_drive_strict_trend_signal() -> None:
    rows = [
        {"timestamp": NOW.replace(minute=0, second=0), "duration_seconds": 60, "close": Decimal("1997.00"), "price_basis": "BID_ONLY"},
        {"timestamp": NOW.replace(minute=1, second=0), "duration_seconds": 60, "close": Decimal("1998.00"), "price_basis": "BID_ONLY"},
        {"timestamp": NOW.replace(minute=2, second=0), "duration_seconds": 60, "close": Decimal("1999.00"), "price_basis": "BID_ONLY"},
    ]
    closes, bar = completed_bid_closes(rows, NOW)
    assert closes == [Decimal("1997.00"), Decimal("1998.00"), Decimal("1999.00")]
    assert bar == NOW.replace(minute=2, second=0)
    assert signal_from_closes(closes).value == "BUY"
    assert signal_from_closes([Decimal("1999.00"), Decimal("1998.00"), Decimal("1997.00")]).value == "SELL"
    assert signal_from_closes([Decimal("1997.00"), Decimal("1999.00"), Decimal("1998.00")]) is None


def test_full_signal_order_fill_and_broker_stop_path(starter_factory) -> None:
    stack, worker = starter_factory()
    result = worker.run_once()
    assert result["state"] == "FILLED", result
    assert len(stack.fake.send_requests) == 1
    assert stack.fake.copy_ticks_from_calls
    assert stack.fake.symbol_info_tick_calls == []
    request = stack.fake.send_requests[0]
    assert request["symbol"] == "XAUUSD"
    assert request["volume"] == pytest.approx(0.01)
    assert request["type"] == stack.fake.ORDER_TYPE_BUY
    assert request["price"] == pytest.approx(2000.20)
    assert request["sl"] == pytest.approx(1997.20)
    assert request["magic"] == stack.adapter.settings.magic
    assert len(stack.fake.positions) == 1
    assert stack.fake.positions[0]["sl"] == pytest.approx(1997.20)
    assert worker.view()["performance_status"] == "UNVALIDATED"
    assert stack.fake.login_calls == []


def test_broker_rejection_is_recorded_without_a_fill(starter_factory) -> None:
    stack, worker = starter_factory()
    stack.fake.send_script = [
        {
            "retcode": stack.fake.TRADE_RETCODE_REJECT,
            "order": 0,
            "deal": 0,
            "volume": 0.01,
            "price": 2000.20,
            "bid": 2000.00,
            "ask": 2000.20,
            "comment": "broker rejected",
            "request_id": 1,
            "retcode_external": 0,
        }
    ]
    result = worker.run_once()
    assert result["state"] == "REJECTED", result
    assert result["sent"] is True
    assert len(stack.fake.send_requests) == 1
    assert stack.fake.positions == []
    assert stack.adapter.armed is True
    assert not any(
        event.get("event_type") == "MT5_ORDER_STOP_VERIFIED"
        for event in stack.audit.events
    )


def test_order_check_rejection_never_reaches_order_send(starter_factory) -> None:
    stack, worker = starter_factory()
    stack.fake.check_result = {"retcode": 10006, "comment": "check rejected", "margin": 0.0}
    result = worker.run_once()
    assert result["state"] == "REFUSED"
    assert result["reason"] == "mt5_order_check_refused"
    assert result["sent"] is False
    assert len(stack.fake.check_requests) == 1
    assert stack.fake.send_requests == []


def test_unconfirmed_stop_disarms_after_acceptance(starter_factory) -> None:
    fake = fake_with_rising_bars()
    fake.mirror_stop = False
    stack, worker = starter_factory(fake=fake)
    result = worker.run_once()
    assert result["state"] == "FILLED"
    assert result["stop_verified"] is False
    assert stack.adapter.armed is False
    assert worker.running is False
    assert len(stack.fake.send_requests) == 1
    assert worker.run_once()["sent"] is False


def test_per_trade_loss_limit_refuses_before_order_check(starter_factory) -> None:
    stack, worker = starter_factory(profile=starter_profile(max_loss_per_trade="0.50"))
    result = worker.run_once()
    assert result["state"] == "REFUSED"
    assert result["reason"] == "strategy_max_loss_per_trade_exceeded"
    assert stack.fake.check_requests == []
    assert stack.fake.send_requests == []


def test_position_limit_refuses_before_order_check(starter_factory) -> None:
    profile = starter_profile(max_open_positions="1")
    fake = fake_with_rising_bars(
        positions=[
            make_position(
                ticket=7001,
                symbol="XAUUSD",
                side="BUY",
                volume=0.01,
                price_open=2000.00,
                price_current=2000.00,
                magic=profile.magic,
                sl=1997.00,
            )
        ]
    )
    stack, worker = starter_factory(profile=profile, fake=fake)
    result = worker.run_once()
    assert result["reason"] == "strategy_max_open_positions_reached"
    assert stack.fake.check_requests == []
    assert stack.fake.send_requests == []


def test_daily_loss_latches_emergency_stop(starter_factory) -> None:
    profile = starter_profile(max_daily_loss="500")
    deal = make_history_deal(
        ticket=9001,
        order=7001,
        position_id=7001,
        symbol="XAUUSD",
        side="BUY",
        entry=1,
        volume=0.01,
        price=2000.00,
        magic=profile.magic,
        comment="daily-loss-test",
        time=NOW,
    )
    deal.update({"profit": -600.0, "swap": 0.0, "commission": 0.0})
    fake = fake_with_rising_bars(history_deals=[deal])
    stack, worker = starter_factory(profile=profile, fake=fake)
    _persist_daily_fixture(stack, profile, deal, NOW)
    result = worker.run_once()
    assert result["state"] == "EMERGENCY_STOPPED"
    assert result["reason"] == "maximum_daily_loss_reached"
    assert worker.emergency_reason == "maximum_daily_loss_reached"
    assert worker.running is False
    assert stack.adapter.armed is False
    assert stack.fake.send_requests == []


def test_account_drift_cannot_reach_order_check_or_send(starter_factory) -> None:
    stack, worker = starter_factory()
    stack.fake.account_login = ACCOUNT_LOGIN + 999
    result = worker.run_once()
    assert result["state"] == "REFUSED"
    assert result["reason"] == "mt5_account_changed_since_confirmation"
    assert stack.fake.check_requests == []
    assert stack.fake.send_requests == []
    assert stack.adapter.armed is False


def test_terminal_drift_cannot_reach_order_check_or_send(starter_factory) -> None:
    stack, worker = starter_factory()
    stack.processes.append((TERMINAL_PID + 1, TERMINAL_PATH))
    result = worker.run_once()
    assert result["state"] == "REFUSED"
    assert result["reason"] == "mt5_terminal_ambiguous"
    assert stack.fake.check_requests == []
    assert stack.fake.send_requests == []


def test_operator_emergency_stop_revokes_authority_without_closing(starter_factory) -> None:
    stack, worker = starter_factory()
    status, _, _ = stack.app.act("emergency-stop", form(stack.app))
    assert status == 303
    assert worker.emergency_reason == "operator_emergency_stop"
    assert worker.running is False
    assert stack.adapter.armed is False
    assert stack.adapter.execution_active is False
    assert stack.fake.send_requests == []
    assert worker.run_once()["sent"] is False


def test_attach_reads_and_validates_xauusd_broker_facts(starter_factory) -> None:
    stack, worker = starter_factory()
    review = worker.broker_review
    assert review.valid
    assert review.pair == "XAU/USD"
    assert review.spec is not None and review.spec.broker_reported
    assert review.spec.pip_size_decimal() is None
    assert review.facts["contract_size"] == "100.0"
    assert review.facts["volume_min_lots"] == "0.01"
    assert review.facts["volume_step_lots"] == "0.01"
    assert review.facts["volume_max_lots"] == "100.0"
    assert review.facts["minimum_stop_distance_points"] == 30
    assert review.facts["minimum_stop_distance_price"] == "0.30"
    assert review.facts["swap_long"] == "1.25"
    assert {item["item"] for item in review.costs} == {
        "commission", "spread_and_slippage", "swap_rollover", "gap_risk"
    }
    assert stack.fake.symbol_select_calls == []
    assert stack.fake.send_requests == []
    status, html = stack.app.page("/strategy")
    assert status == 200
    assert "Broker-reported XAUUSD facts" in html
    assert "NOT_RELIABLY_REPORTED" in html
    assert "order_volume" in html
    assert "instrument_spec" not in html


def test_broker_metadata_failures_block_review_without_mutation(starter_factory) -> None:
    stack, _worker = starter_factory()
    review = read_symbol_review(stack.adapter.terminal, "GOLD", expected_pair="XAU/USD")
    assert not review.valid
    assert "strategy_broker_symbol_unavailable" in {item["reason"] for item in review.blockers}
    assert stack.fake.send_requests == []
    assert stack.fake.symbol_select_calls == []

    symbols = stack.fake.symbols["XAUUSD"]
    broken = dict(symbols)
    broken["trade_contract_size"] = 0
    stack.fake.symbols["XAUUSD"] = broken
    review = read_symbol_review(stack.adapter.terminal, "XAUUSD", expected_pair="XAU/USD")
    assert not review.valid
    assert "strategy_broker_spec_invalid" in {item["reason"] for item in review.blockers}
    assert stack.fake.send_requests == []
    assert stack.fake.symbol_select_calls == []


def test_new_explicit_attach_review_accepts_changed_contract(starter_factory) -> None:
    stack, worker = starter_factory()
    assert worker.operator_review_valid is True
    original_version = worker._reviewed_spec_version
    symbols = dict(stack.fake.symbols["XAUUSD"])
    symbols["volume_max"] = 200
    stack.fake.symbols["XAUUSD"] = symbols
    changed = worker.refresh_broker_review()
    assert changed["status"] == "BLOCKED"
    assert "strategy_broker_metadata_changed" in {item["reason"] for item in changed["blockers"]}
    assert worker.operator_review_valid is False
    accepted = worker.begin_broker_review()
    assert accepted["status"] == "REVIEWED"
    assert accepted["reviewed_spec_version"] != original_version
    assert worker.broker_review.valid
    assert worker.operator_review_valid is False
    assert worker.mark_operator_reviewed()["ok"] is True
    assert worker.operator_review_valid is True
    assert stack.fake.send_requests == []


def test_missing_spread_and_stop_fields_are_not_defaulted_to_zero(starter_factory) -> None:
    stack, worker = starter_factory()
    symbols = dict(stack.fake.symbols["XAUUSD"])
    del symbols["spread"]
    del symbols["trade_stops_level"]
    stack.fake.symbols["XAUUSD"] = symbols
    review = read_symbol_review(stack.adapter.terminal, "XAUUSD", expected_pair="XAU/USD")
    assert not review.valid
    assert "strategy_broker_spec_invalid" in {item["reason"] for item in review.blockers}
    assert review.facts["spread_points"] is None
    assert review.facts["minimum_stop_distance_points"] is None
    assert review.facts["minimum_stop_distance_price"] is None
    worker.refresh_broker_review()
    status, html = stack.app.page("/strategy")
    assert status == 200
    assert "Current spread (points)" in html
    assert "NOT REPORTED" in html
    assert stack.fake.send_requests == []


@pytest.mark.parametrize("new_maximum", ["50", "200"])
def test_changed_broker_volume_rules_reblock_before_order_check(starter_factory, new_maximum: str) -> None:
    stack, worker = starter_factory()
    symbols = dict(stack.fake.symbols["XAUUSD"])
    symbols["volume_max"] = float(new_maximum)
    stack.fake.symbols["XAUUSD"] = symbols
    result = worker.run_once()
    assert result["state"] == "REFUSED", result
    assert result["reason"] == "strategy_broker_metadata_changed", result
    assert stack.fake.check_requests == []
    assert stack.fake.send_requests == []


def test_runtime_symbol_is_not_inferred_from_fixture() -> None:
    profile = starter_profile(broker_symbol="")
    config, blockers = load_starter_config(profile)
    assert config is None
    assert any(item["reason"] == "strategy_missing_broker_symbol" for item in blockers)
    document = mt5_settings_document(profile)
    assert document["broker_symbol"] == ""
    assert settings_from_document(document).broker_symbol == ""


def test_blank_risk_values_are_explicit_blockers(tmp_path: Path) -> None:
    profile = starter_profile(order_volume="")
    stack = make_stack(tmp_path, fake=fake_with_rising_bars(), profile=profile)
    try:
        worker = StarterStrategyWorker(workflow=stack.workflow, settings=profile, auto_poll=False)
        config, blockers = load_starter_config(profile)
        assert config is None
        assert any(item["reason"] == "strategy_missing_order_volume" for item in blockers)
        assert any(item["reason"] == "strategy_missing_order_volume" for item in worker.readiness_blockers())
        assert stack.fake.send_requests == []
    finally:
        stack.close()


def test_incomplete_starter_blocks_workflow_authorization(tmp_path: Path) -> None:
    profile = starter_profile(order_volume="")
    stack = make_stack(tmp_path, fake=fake_with_rising_bars(), profile=profile)
    try:
        worker = StarterStrategyWorker(workflow=stack.workflow, settings=profile, auto_poll=False)
        stack.worker = worker
        stack.workflow.session_factory = lambda: worker
        stack.workflow.session = worker
        select_and_attach(stack)
        fingerprint = stack.workflow.account_fingerprint()
        status, _, _ = stack.app.act(
            "authorize-live",
            form(stack.app, confirmation="ENABLE LIVE TRADING", account_confirmation=fingerprint),
        )
        assert status == 409
        assert stack.workflow.authorized is False
        assert stack.fake.send_requests == []
    finally:
        stack.close()


def test_real_launcher_starts_with_safe_missing_profile_blockers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, Any] = {}

    class Server:
        server_address = ("127.0.0.1", 8765)

        def serve_forever(self) -> None:
            captured["view"] = captured["app"].page("/")
            captured["strategy"] = captured["app"].page("/strategy")
            captured["live"] = captured["app"].live
            captured["session"] = captured["app"].wizard.session
            raise KeyboardInterrupt

        def shutdown(self) -> None:
            captured["shutdown"] = True

        def server_close(self) -> None:
            captured["closed"] = True

    def make_server(app: Any, **_kwargs: Any) -> Server:
        captured["app"] = app
        return Server()

    monkeypatch.setattr(launch_module, "make_server", make_server)
    result = launch_module.main(
        [
            "--allow-non-windows",
            "--no-browser",
            "--settings",
            str(tmp_path / "missing-settings.json"),
        ]
    )
    assert result == 0
    status, html = captured["view"]
    assert status == 200
    assert "Setup" in html
    assert "NOT_RELIABLY_REPORTED" in captured["strategy"][1]
    assert captured["live"] is None
    assert captured["session"].connected is False
    assert captured["shutdown"] and captured["closed"]


def test_real_launcher_exposes_missing_operator_values_as_blockers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = MT5Settings(
        terminal_path=TERMINAL_PATH,
        server=SERVER,
        account_login=ACCOUNT_LOGIN,
        broker_symbol="XAUUSD",
    )
    settings_path = tmp_path / "incomplete-settings.json"
    settings_path.write_text(json.dumps(mt5_settings_document(profile)), encoding="utf-8")
    captured: dict[str, Any] = {}

    class Server:
        server_address = ("127.0.0.1", 8765)

        def serve_forever(self) -> None:
            app = captured["app"]
            captured["worker"] = app.live.session
            captured["blockers"] = [item.reason for item in app.live.readiness()]
            captured["view"] = app.live.view()
            raise KeyboardInterrupt

        def shutdown(self) -> None:
            pass

        def server_close(self) -> None:
            pass

    def make_server(app: Any, **_kwargs: Any) -> Server:
        captured["app"] = app
        return Server()

    monkeypatch.setattr(launch_module, "make_server", make_server)
    assert launch_module.main(
        ["--allow-non-windows", "--no-browser", "--settings", str(settings_path)]
    ) == 0
    assert "strategy_missing_order_volume" in captured["blockers"]
    assert "strategy_missing_max_loss_per_trade" in captured["blockers"]
    assert "strategy_broker_review_required" in captured["blockers"]
    assert captured["worker"].running is False
    assert captured["view"]["next_signal_sends_real_order"] is False


def test_stock_launcher_injects_a_stopped_starter(tmp_path: Path) -> None:
    profile = starter_profile()
    stack = make_stack(tmp_path, fake=fake_with_rising_bars(), profile=profile)
    workflow = None
    try:
        workflow = _build_live_workflow(stack.app, profile, tmp_path / "launcher-settings.json")
        assert isinstance(workflow.session, StarterStrategyWorker)
        assert workflow.session_factory is not None
        assert workflow.view()["running"] is False
        assert stack.fake.send_requests == []
    finally:
        if workflow is not None:
            workflow.stop_session(close=True)
            workflow.adapter.repository.close()
        stack.close()


def test_stock_launcher_routes_signal_through_explicit_start(tmp_path: Path) -> None:
    profile = starter_profile()
    fake = fake_with_rising_bars()
    stack = make_stack(tmp_path, fake=fake, profile=profile)
    workflow = None
    try:
        workflow = _build_live_workflow(stack.app, profile, tmp_path / "launcher-settings.json")
        stack.app.live = workflow
        worker = workflow.session
        worker.clock = CLOCK
        worker.auto_poll = False
        workflow.clock = CLOCK
        workflow.adapter.clock = CLOCK
        select_and_attach(stack)
        assert worker.mark_operator_reviewed()["ok"] is True
        authorize_and_arm(stack)
        status, _, message = stack.app.act("start-live", form(stack.app))
        assert status == 303, (status, message, workflow.view())
        assert worker.running
        assert workflow.adapter.execution_active
        assert fake.send_requests == []
        result = worker.run_once()
        assert result["state"] == "FILLED", result
        assert len(fake.send_requests) == 1
        assert fake.login_calls == []
    finally:
        if workflow is not None:
            workflow.stop_session(close=True)
            workflow.adapter.repository.close()
        stack.close()


def test_strategy_page_shows_unvalidated_rules_and_next_action(starter_factory) -> None:
    stack, _worker = starter_factory()
    status, html = stack.app.page("/strategy")
    assert status == 200
    assert "AXIOM M1 Trend Starter" in html
    assert "UNVALIDATED" in html
    assert "NEXT CONCRETE ACTION" in html
    assert "XAUUSD" in html


def test_guided_form_shows_every_choice_and_all_missing_values(guided_stack) -> None:
    profile = replace(
        starter_profile(),
        mode=MT5ExecutionMode.OBSERVE_ONLY,
        order_volume="",
        max_loss_per_trade="",
        max_daily_loss="",
        cost_allowance="",
        max_open_positions="",
        max_symbol_volume="",
        max_quote_age_seconds="",
        emergency_stop_enabled=False,
        protective_stops={},
    )
    stack = guided_stack(profile=profile)
    status, html = stack.app.page("/strategy")
    assert status == 200
    for key in (
        "protective_stop_points", "order_volume", "max_loss_per_trade", "max_daily_loss",
        "cost_allowance", "max_open_positions", "max_symbol_volume", "max_quote_age_seconds",
        "emergency_stop_enabled", "account_reviewed", "broker_reviewed", "costs_reviewed",
        "mode", "trading_enabled",
    ):
        assert f'name="{key}"' in html
    assert "Missing or invalid values" in html
    for reason in (
        "strategy_missing_order_volume", "strategy_missing_max_loss_per_trade",
        "strategy_missing_max_daily_loss", "strategy_missing_cost_allowance",
        "strategy_missing_max_open_positions", "strategy_missing_max_symbol_volume",
        "strategy_missing_max_quote_age_seconds", "strategy_protective_stop_required",
        "strategy_emergency_stop_required",
    ):
        assert reason in html
    assert 'value="OBSERVE_ONLY" selected' in html
    assert "NO JSON EDITS" in html
    assert "UNVALIDATED" in html


def test_incomplete_guided_submission_is_consolidated_and_retains_draft(guided_stack) -> None:
    profile = replace(starter_profile(), mode=MT5ExecutionMode.OBSERVE_ONLY, order_volume="", protective_stops={})
    stack = guided_stack(profile=profile)
    status, path, message = stack.app.act(
        "save-strategy",
        form(stack.app, mode="OBSERVE_ONLY", broker_symbol="XAUUSD", order_volume="0.01"),
    )
    assert status == 409
    assert path == "/strategy"
    assert "nothing was authorized, armed, started, or sent" in message
    assert stack.app.strategy_draft["order_volume"] == "0.01"
    reasons = {item["reason"] for item in stack.app.strategy_draft_blockers}
    assert {
        "strategy_missing_max_loss_per_trade", "strategy_missing_max_daily_loss",
        "strategy_missing_cost_allowance", "strategy_missing_max_open_positions",
        "strategy_missing_max_symbol_volume", "strategy_missing_max_quote_age_seconds",
        "strategy_protective_stop_required", "strategy_account_review_required",
        "strategy_broker_review_required_by_form", "strategy_cost_review_required",
    } <= reasons
    assert stack.app.settings is profile
    assert not (Path(stack.app.settings_path)).exists()
    assert stack.app.wizard.session.connected is True
    assert stack.fake.send_requests == []
    _status, html = stack.app.page("/strategy")
    assert 'value="0.01"' in html
    assert "strategy_missing_max_daily_loss" in html


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("account_reviewed", "strategy_account_review_required"),
        ("broker_reviewed", "strategy_broker_review_required_by_form"),
        ("costs_reviewed", "strategy_cost_review_required"),
        ("trading_enabled", "strategy_trading_enablement_required"),
        ("emergency_stop_enabled", "strategy_emergency_stop_required"),
    ],
)
def test_trading_guided_save_requires_explicit_reviews_and_enablement(guided_stack, field: str, reason: str) -> None:
    stack = guided_stack()
    values = guided_values(mode="TRADING_ENABLED", trading_enabled="yes")
    values.pop(field)
    status, path, _message = stack.app.act("save-strategy", form(stack.app, **values))
    assert status == 409
    assert path == "/strategy"
    assert reason in {item["reason"] for item in stack.app.strategy_draft_blockers}
    assert stack.app.settings.mode_value == MT5ExecutionMode.OBSERVE_ONLY.value
    assert not Path(stack.app.settings_path).exists()
    assert stack.fake.send_requests == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("order_volume", "-1"),
        ("max_open_positions", "1.5"),
        ("protective_stop_points", "0"),
        ("cost_allowance", ""),
    ],
)
def test_invalid_guided_values_are_refused_without_writing(guided_stack, field: str, value: str) -> None:
    stack = guided_stack()
    values = guided_values()
    values[field] = value
    status, _path, _message = stack.app.act("save-strategy", form(stack.app, **values))
    assert status == 409
    assert stack.app.strategy_draft_blockers
    assert not Path(stack.app.settings_path).exists()
    assert stack.fake.send_requests == []


def test_guided_save_requires_attach_and_broker_review(guided_stack) -> None:
    stack = guided_stack(attach=False)
    status, path, _message = stack.app.act("save-strategy", form(stack.app, **guided_values()))
    assert status == 409
    assert path == "/strategy"
    reasons = {item["reason"] for item in stack.app.strategy_draft_blockers}
    assert "strategy_attach_required" in reasons
    assert "strategy_live_attach_required" in reasons
    assert "strategy_broker_attach_review_required" in reasons
    assert stack.fake.initialize_calls == []
    assert stack.fake.send_requests == []


def test_guided_form_rejects_manual_profile_fields(guided_stack) -> None:
    stack = guided_stack()
    values = guided_values()
    values["protective_stops"] = '{"XAU/USD":"300 points"}'
    status, path, _message = stack.app.act("save-strategy", form(stack.app, **values))
    assert status == 409
    assert path == "/strategy"
    assert "strategy_form_unknown_field" in {item["reason"] for item in stack.app.strategy_draft_blockers}
    assert not Path(stack.app.settings_path).exists()
    assert stack.fake.send_requests == []


def test_guided_save_refuses_fresh_account_drift(guided_stack) -> None:
    stack = guided_stack()
    stack.fake.account_login = ACCOUNT_LOGIN + 999
    status, _path, _message = stack.app.act("save-strategy", form(stack.app, **guided_values()))
    assert status == 409
    assert "strategy_account_identity_changed" in {item["reason"] for item in stack.app.strategy_draft_blockers}
    assert not Path(stack.app.settings_path).exists()
    assert stack.fake.send_requests == []


def test_guided_save_refuses_changed_broker_metadata(guided_stack) -> None:
    stack = guided_stack()
    symbols = dict(stack.fake.symbols[TEST_BROKER_SYMBOL])
    symbols["volume_max"] = 200.0
    stack.fake.symbols[TEST_BROKER_SYMBOL] = symbols
    status, _path, _message = stack.app.act("save-strategy", form(stack.app, **guided_values()))
    assert status == 409
    assert "strategy_broker_attach_review_required" in {item["reason"] for item in stack.app.strategy_draft_blockers}
    assert not Path(stack.app.settings_path).exists()
    assert stack.fake.send_requests == []


def test_manual_trading_profile_still_requires_guided_review(guided_stack) -> None:
    stack = guided_stack(profile=starter_profile())
    workflow = stack.app.live
    fingerprint = workflow.account_fingerprint()
    status, _path, _message = stack.app.act(
        "authorize-live",
        form(stack.app, confirmation="ENABLE LIVE TRADING", account_confirmation=fingerprint),
    )
    assert status == 409
    assert workflow.authorized is False
    assert "strategy_operator_review_required" in {
        item["reason"] for item in workflow.last_result.get("blockers", [])
    }
    assert "record operator review" in stack.app.strategy_view()["next_action"]
    assert stack.fake.send_requests == []


def test_guided_replacement_retires_existing_live_authority(guided_stack, monkeypatch) -> None:
    stack = guided_stack(profile=starter_profile())
    workflow = stack.app.live
    worker = workflow.session
    worker.clock = CLOCK
    worker.auto_poll = False
    workflow.clock = CLOCK
    workflow.adapter.clock = CLOCK
    assert worker.mark_operator_reviewed()["ok"] is True
    authorize_and_arm(stack)
    assert stack.app.act("start-live", form(stack.app))[0] == 303
    assert worker.running is True
    old_adapter = workflow.adapter
    authority_at_write = []
    original_write = workstation_app_module.write_settings_file

    def checked_write(path, candidate):
        authority_at_write.append(
            (old_adapter.armed, old_adapter.execution_active, worker.running, workflow.authorized)
        )
        return original_write(path, candidate)

    monkeypatch.setattr(workstation_app_module, "write_settings_file", checked_write)
    status, _path, message = stack.app.act("save-strategy", form(stack.app, **guided_values()))
    assert status == 303, message
    assert authority_at_write == [(False, False, False, False)]
    assert stack.app.live is not workflow
    assert old_adapter.armed is False
    assert old_adapter.execution_active is False
    assert old_adapter.connected is False
    assert worker.running is False
    assert stack.app.live.authorized is False
    assert stack.app.live.armed is False
    assert stack.app.live.view()["running"] is False
    assert stack.fake.send_requests == []


def test_observe_only_guided_save_preserves_connected_session_refusal(guided_stack) -> None:
    stack = guided_stack()
    status, path, _message = stack.app.act("save-strategy", form(stack.app, **guided_values()))
    assert status == 303
    assert path == "/strategy"
    saved = load_settings_file(stack.app.settings_path)
    assert saved is not None
    assert saved.mode_value == MT5ExecutionMode.OBSERVE_ONLY.value
    assert stack.app.live.authorized is False
    assert stack.app.live.armed is False
    assert stack.app.live.view()["running"] is False
    assert stack.fake.send_requests == []
    with pytest.raises(ConnectionRefused) as refused:
        stack.app.wizard.session.replace_source(stack.app.wizard.session.source)
    assert refused.value.reason == "mt5_terminal_already_connected"


def test_failed_post_rebuild_operator_review_disables_live(guided_stack, monkeypatch) -> None:
    stack = guided_stack()
    monkeypatch.setattr(
        StarterStrategyWorker,
        "mark_operator_reviewed",
        lambda self, *, account_fingerprint="": {"ok": False, "reason": "review_injected_failure"},
    )
    status, _path, message = stack.app.act(
        "save-strategy",
        form(stack.app, **guided_values(mode="TRADING_ENABLED", trading_enabled="yes")),
    )
    assert status == 303
    assert "LIVE wiring was disabled" in message
    assert stack.app.live is None
    assert stack.app.mode.live_effective is False
    assert stack.app.act("authorize-live", form(stack.app))[0] == 409
    assert stack.fake.send_requests == []


def test_guided_trading_setup_to_fake_order_requires_separate_live_actions(guided_stack) -> None:
    stack = guided_stack()
    values = guided_values(mode="TRADING_ENABLED", trading_enabled="yes")
    status, path, message = stack.app.act("save-strategy", form(stack.app, **values))
    assert status == 303, message
    assert path == "/strategy"
    workflow = stack.app.live
    worker = workflow.session
    worker.clock = CLOCK
    worker.auto_poll = False
    workflow.clock = CLOCK
    workflow.adapter.clock = CLOCK
    workflow.adapter.terminal.clock = CLOCK
    assert workflow.authorized is False
    assert workflow.armed is False
    assert workflow.view()["running"] is False
    assert stack.fake.send_requests == []

    authorize_and_arm(stack)
    assert workflow.authorized is True
    assert workflow.armed is True
    assert workflow.view()["running"] is False
    assert stack.fake.send_requests == []

    status, _path, message = stack.app.act("start-live", form(stack.app))
    assert status == 303, message
    assert worker.running is True
    assert workflow.adapter.execution_active is True
    assert stack.fake.send_requests == []
    result = worker.run_once()
    assert result["state"] == "FILLED", result
    assert len(stack.fake.send_requests) == 1
    assert stack.fake.send_requests[0]["symbol"] == "XAUUSD"
    assert stack.fake.login_calls == []
    assert worker.view()["performance_status"] == "UNVALIDATED"


@pytest.mark.parametrize("delta", [timedelta(hours=2), -timedelta(minutes=10)])
def test_shifted_or_stale_tick_is_refused_before_order_send(starter_factory, delta: timedelta) -> None:
    fake = fake_with_rising_bars()
    fake.symbols[TEST_BROKER_SYMBOL]["time"] = int((NOW + delta).timestamp())
    stack, worker = starter_factory(fake=fake)
    result = worker.run_once()
    assert result["state"] == "REFUSED", result
    expected = "mt5_tick_future" if delta >= timedelta(hours=1) else "mt5_tick_copy_stale"
    assert result["reason"] == expected
    assert stack.fake.send_requests == []


def test_copy_ticks_from_quote_age_uses_documented_utc_path(starter_factory) -> None:
    stack, worker = starter_factory()
    quote, side, _bar_timestamp, _closes = worker._signal()
    assert quote.metadata["timestamp_source"] == "copy_ticks_from"
    assert quote.metadata["time_basis"] == "UTC"
    assert quote.timestamp == NOW
    assert quote_age_seconds(CLOCK(), quote.timestamp) == 0
    assert side.value == "BUY"
    assert stack.fake.send_requests == []


@pytest.mark.parametrize("basis", [None, "SERVER_LOCAL"])
def test_copy_tick_basis_conflict_is_refused(starter_factory, basis) -> None:
    fake = fake_with_rising_bars()
    fake.max_daily_loss = "0"
    stack, worker = starter_factory(fake=fake)
    fake.timestamp_basis = basis
    from axiom_forex.brokers.mt5.terminal import MT5DataRefused
    with pytest.raises(MT5DataRefused) as refused:
        stack.adapter.terminal.tick(TEST_BROKER_SYMBOL)
    assert refused.value.reason == "mt5_tick_copy_time_basis_conflict"
    assert fake.send_requests == []


def _persist_daily_fixture(stack, profile, deal: dict[str, Any], sent_at: datetime) -> None:
    stack.adapter.repository.save_orders([{
        "broker_id": "mt5_terminal",
        "request_id": f"daily-fixture:{deal['ticket']}",
        "state": "FILLED",
        "provider_symbol": TEST_BROKER_SYMBOL,
        "magic": profile.magic,
        "account_fingerprint": stack.adapter.account_fingerprint(),
        "sent_at": sent_at,
        "order_ticket": deal["order"],
        "deal_ticket": deal["ticket"],
        "volume_filled": str(deal["volume"]),
        "broker_comment": deal["comment"],
    }])


def test_daily_loss_window_is_half_open_utc_day(starter_factory) -> None:
    profile = starter_profile(max_daily_loss="500")
    midnight = NOW.replace(hour=0, minute=0, second=0, microsecond=0)
    deals = []
    for ticket, when, profit in (
        (9101, midnight - timedelta(seconds=1), -600.0),
        (9102, midnight, 0.0),
        (9103, midnight + timedelta(days=1), -600.0),
    ):
        deal = make_history_deal(
            ticket=ticket,
            order=ticket,
            position_id=ticket,
            symbol=TEST_BROKER_SYMBOL,
            side="BUY",
            entry=1,
            volume=0.01,
            price=2000.00,
            magic=profile.magic,
            comment=f"utc-boundary-{ticket}",
            time=when,
        )
        deal.update({"profit": profit, "swap": 0.0, "commission": 0.0})
        deals.append(deal)
    stack, worker = starter_factory(
        profile=profile, fake=fake_with_rising_bars(history_deals=deals)
    )
    for deal in deals:
        _persist_daily_fixture(stack, profile, deal, deal["time"])
    daily = worker._daily_risk(TEST_BROKER_SYMBOL)
    assert daily["day_utc"] == "2026-03-01"
    assert daily["closed_deals"] == 1
    assert daily["daily_loss"] == "0"
    assert not daily.get("emergency_stop")
    assert stack.fake.history_deals_ticket_calls == [9102]
    assert stack.fake.send_requests == []


def test_daily_loss_uses_exact_durable_deal_identity_without_broker_time(starter_factory) -> None:
    profile = starter_profile(max_daily_loss="500")
    deal = make_history_deal(
        ticket=9201,
        order=9201,
        position_id=9201,
        symbol=TEST_BROKER_SYMBOL,
        side="BUY",
        entry=1,
        volume=0.01,
        price=2000.00,
        magic=profile.magic,
        comment="ambiguous-time-basis",
        time=NOW,
    )
    deal.update({"time_basis": None, "profit": -600.0, "swap": 0.0, "commission": 0.0})
    fake = fake_with_rising_bars(history_deals=[deal])
    stack, worker = starter_factory(profile=profile, fake=fake)
    _persist_daily_fixture(stack, profile, deal, NOW)
    result = worker.run_once()
    assert result["state"] == "EMERGENCY_STOPPED"
    assert worker.last_risk["daily_loss"] == "600.0"
    assert fake.history_deals_ticket_calls == [9201]
    assert fake.send_requests == []


def test_take_profit_policy_is_sent_and_verified(starter_factory) -> None:
    stack, worker = starter_factory()
    result = worker.run_once()
    assert result["state"] == "FILLED", result
    request = stack.fake.send_requests[0]
    assert request["tp"] == pytest.approx(2003.20)
    assert stack.fake.positions[0]["tp"] == pytest.approx(2003.20)
    record = stack.repository.list_orders()[0]
    assert record["exit_policy"] == "TAKE_PROFIT"
    assert record["protective_stop"]["take_profit_verified"] is True


def test_manual_close_policy_does_not_invent_automatic_exit(starter_factory) -> None:
    profile = replace(
        starter_profile(),
        exit_policy="MANUAL_CLOSE",
        take_profit_points="",
        exit_policy_reviewed=True,
    )
    stack, worker = starter_factory(profile=profile)
    result = worker.run_once()
    assert result["state"] == "FILLED", result
    assert "tp" not in stack.fake.send_requests[0]
    assert stack.fake.positions[0]["tp"] == 0.0
    assert stack.repository.list_orders()[0]["exit_policy"] == "MANUAL_CLOSE"


def test_first_guided_exit_policy_choice_is_saved(guided_stack) -> None:
    profile = replace(
        starter_profile(),
        mode=MT5ExecutionMode.OBSERVE_ONLY,
        exit_policy="",
        exit_policy_reviewed=False,
    )
    stack = guided_stack(profile=profile)
    status, html = stack.app.page("/strategy")
    assert status == 200
    assert '<select id="guided-exit-policy"' in html

    status, path, message = stack.app.act(
        "save-strategy", form(stack.app, **guided_values())
    )
    assert status == 303, message
    assert path == "/strategy"
    saved = load_settings_file(stack.app.settings_path)
    assert saved is not None
    assert saved.exit_policy == "TAKE_PROFIT"
    assert saved.exit_policy_reviewed is True
    assert stack.app.settings.exit_policy == "TAKE_PROFIT"
    assert stack.fake.send_requests == []


def test_saved_exit_policy_is_one_time_and_effect_is_visible(guided_stack) -> None:
    stack = guided_stack()
    status, html = stack.app.page("/strategy")
    assert status == 200
    assert "Exit policy (saved once)" in html
    assert '<input type="hidden" name="exit_policy" value="TAKE_PROFIT">' in html
    assert '<select id="guided-exit-policy"' not in html
    assert "broker-side take-profit target" in html

    status, path, _message = stack.app.act(
        "save-strategy",
        form(
            stack.app,
            **guided_values(exit_policy="MANUAL_CLOSE", take_profit_points=""),
        ),
    )
    assert status == 409
    assert path == "/strategy"
    assert "strategy_exit_policy_already_saved" in {
        item["reason"] for item in stack.app.strategy_draft_blockers
    }
    assert stack.app.settings.exit_policy == "TAKE_PROFIT"
    assert stack.fake.send_requests == []


def test_guided_form_requires_an_exit_policy_choice(guided_stack) -> None:
    stack = guided_stack()
    values = guided_values(exit_policy="", exit_policy_reviewed="")
    status, path, _message = stack.app.act("save-strategy", form(stack.app, **values))
    assert status == 409
    assert path == "/strategy"
    reasons = {item["reason"] for item in stack.app.strategy_draft_blockers}
    assert "strategy_exit_policy_required" in reasons
    assert "strategy_exit_policy_review_required" in reasons
    assert stack.fake.send_requests == []


def test_old_protective_stop_only_profile_is_not_live_ready(tmp_path: Path) -> None:
    profile = replace(
        starter_profile(), exit_policy="", take_profit_points="", exit_policy_reviewed=False
    )
    _config, blockers = load_starter_config(profile)
    reasons = {item["reason"] for item in blockers}
    assert "strategy_exit_policy_required" in reasons
    assert "strategy_exit_policy_review_required" in reasons


def test_unchanged_stale_tick_stays_blocked_across_worker_polls(starter_factory) -> None:
    """Repeated reads of the same old broker stamp never become fresh."""
    fake = fake_with_rising_bars()
    fake.symbols[TEST_BROKER_SYMBOL]["time"] = int((NOW - timedelta(minutes=10)).timestamp())
    stack, worker = starter_factory(fake=fake)
    first = worker.run_once()
    second = worker.run_once()
    assert first["state"] == second["state"] == "REFUSED"
    assert first["reason"] == second["reason"] == "mt5_tick_copy_stale"
    assert stack.fake.send_requests == []


@pytest.mark.parametrize("offset_seconds", [7200, 10800])
def test_shifted_unverified_daily_history_blocks_risk_and_entries(
    starter_factory, offset_seconds: int
) -> None:
    profile = starter_profile(max_daily_loss="500")
    utc_trade = datetime(2026, 3, 1, 22, 30, tzinfo=timezone.utc)
    deal = make_history_deal(
        ticket=9301,
        order=9301,
        position_id=9301,
        symbol=TEST_BROKER_SYMBOL,
        side="BUY",
        entry=1,
        volume=0.01,
        price=2000.0,
        magic=profile.magic,
        comment="boundary-loss",
        time=utc_trade,
    )
    deal.update({"profit": -600.0, "swap": 0.0, "commission": 0.0})
    fake = fake_with_rising_bars(
        timestamp_basis=None,
        broker_offset_seconds=offset_seconds,
        history_deals=[deal],
    )
    stack, worker = starter_factory(profile=profile, fake=fake)
    worker.clock = lambda: utc_trade
    _persist_daily_fixture(stack, profile, deal, utc_trade)
    result = worker.run_once()
    assert result["state"] == "EMERGENCY_STOPPED"
    assert worker.last_risk["day_utc"] == "2026-03-01"
    assert worker.last_risk["daily_loss"] == "600.0"
    assert fake.history_deals_ticket_calls == [9301]
    assert fake.history_deals_calls == [()]
    assert fake.send_requests == []


def test_fake_marked_stale_tick_is_rejected_by_worker_quote_gate(starter_factory) -> None:
    fake = fake_with_rising_bars(stale_ticks=True)
    stack, worker = starter_factory(fake=fake)
    result = worker.run_once()
    assert result["state"] == "REFUSED"
    assert result["reason"] == "mt5_tick_copy_stale"
    assert stack.fake.send_requests == []


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        ("missing", "mt5_tick_copy_api_unavailable"),
        ("unavailable", "mt5_tick_copy_unavailable"),
        ("raises", "mt5_tick_copy_failed"),
        ("reversed", "mt5_tick_copy_order_invalid"),
    ],
)
def test_copy_tick_failures_block_worker_before_order_send(starter_factory, failure, expected) -> None:
    fake = fake_with_rising_bars()
    if failure == "missing":
        fake.copy_ticks_from = None
    elif failure == "unavailable":
        fake.fail_ticks_from = True
    elif failure == "raises":
        fake.copy_ticks_from = lambda *_args: (_ for _ in ()).throw(RuntimeError("read failed"))
    else:
        stamp = int(NOW.timestamp())
        fake.copy_ticks_from = lambda *_args: (
            {"time": stamp, "bid": 2000.2, "ask": 2000.4},
            {"time": stamp - 1, "bid": 2000.1, "ask": 2000.3},
        )
    stack, worker = starter_factory(fake=fake)
    result = worker.run_once()
    assert result["state"] == "REFUSED"
    assert result["reason"] == expected
    assert fake.send_requests == []


def test_durable_filled_record_without_exact_broker_deal_blocks_entries(starter_factory) -> None:
    profile = starter_profile()
    fake = fake_with_rising_bars()
    stack, worker = starter_factory(profile=profile, fake=fake)
    orphan = {
        "ticket": 9401,
        "order": 8401,
        "symbol": TEST_BROKER_SYMBOL,
        "comment": "missing-exact-fill",
        "volume": 0.01,
    }
    _persist_daily_fixture(stack, profile, orphan, NOW)
    result = worker.run_once()
    assert result["state"] == "REFUSED"
    assert result["reason"] == "strategy_order_deal_unavailable"
    assert fake.send_requests == []


def test_durable_daily_sent_at_keeps_microseconds_across_repository_restart(tmp_path: Path) -> None:
    stamped = NOW.replace(microsecond=123456)
    path = tmp_path / "daily-risk.sqlite3"
    first = ForexRepository(str(path))
    first.save_orders([{
        "broker_id": "mt5_terminal",
        "request_id": "daily-restart-test",
        "state": "FILLED",
        "provider_symbol": TEST_BROKER_SYMBOL,
        "magic": 26081001,
        "account_fingerprint": "opaque-account-fingerprint",
        "sent_at": stamped,
        "deal_ticket": 9501,
    }])
    first.close()
    reopened = ForexRepository(str(path))
    try:
        record = reopened.get_order("daily-restart-test")
        assert record is not None
        persisted = record["sent_at"]
        if not isinstance(persisted, datetime):
            persisted = datetime.fromisoformat(persisted)
        assert persisted == stamped
    finally:
        reopened.close()


def test_durable_deal_identity_conflict_blocks_daily_risk(starter_factory) -> None:
    profile = starter_profile()
    deal = make_history_deal(
        ticket=9601,
        order=8601,
        position_id=8601,
        symbol=TEST_BROKER_SYMBOL,
        side="BUY",
        entry=1,
        volume=0.01,
        price=2000.0,
        magic=profile.magic,
        comment="broker-comment-does-not-match",
        time=NOW,
    )
    deal.update({"profit": -50.0, "swap": 0.0, "commission": 0.0})
    fake = fake_with_rising_bars(history_deals=[deal])
    stack, worker = starter_factory(profile=profile, fake=fake)
    ledger_copy = dict(deal, comment="expected-comment")
    _persist_daily_fixture(stack, profile, ledger_copy, NOW)
    result = worker.run_once()
    assert result["state"] == "REFUSED"
    assert result["reason"] == "strategy_order_deal_identity_conflict"
    assert fake.send_requests == []


def test_daily_loss_uses_durable_utc_order_record_after_process_restart(
    starter_factory, tmp_path: Path
) -> None:
    profile = starter_profile(max_daily_loss="500")
    when = datetime(2026, 3, 1, 22, 30, tzinfo=timezone.utc)
    deal = make_history_deal(
        ticket=9701,
        order=8701,
        position_id=8701,
        symbol=TEST_BROKER_SYMBOL,
        side="BUY",
        entry=1,
        volume=0.01,
        price=2000,
        magic=profile.magic,
        comment="restart-match",
        time=when,
    )
    deal.update({"profit": -600.0, "swap": 0.0, "commission": 0.0})
    database = tmp_path / "restart-daily.sqlite3"
    first_repository = ForexRepository(str(database))
    first_fake = fake_with_rising_bars(history_deals=[deal])
    first_stack, _first_worker = starter_factory(
        profile=profile, fake=first_fake, repository=first_repository
    )
    _persist_daily_fixture(first_stack, profile, deal, when)

    # New repository connection, adapter, terminal wrapper and worker emulate
    # an application restart. The broker deal's timestamp has been shifted +3h;
    # only the persisted AXIOM sent_at determines the UTC accounting day.
    second_repository = ForexRepository(str(database))
    shifted_fake = fake_with_rising_bars(
        timestamp_basis=None,
        broker_offset_seconds=10800,
        history_deals=[deal],
    )
    _second_stack, second_worker = starter_factory(
        profile=profile, fake=shifted_fake, repository=second_repository
    )
    second_worker.clock = lambda: when
    result = second_worker.run_once()
    assert result["state"] == "EMERGENCY_STOPPED"
    assert second_worker.last_risk["day_utc"] == "2026-03-01"
    assert second_worker.last_risk["daily_loss"] == "600.0"
    assert shifted_fake.history_deals_ticket_calls == [9701]
    assert shifted_fake.send_requests == []
