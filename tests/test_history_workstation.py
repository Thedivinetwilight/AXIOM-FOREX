"""Workstation transport/action regressions for read-only history import."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from pathlib import Path

import pytest

from tests.fake_mt5 import DEFAULT_SYMBOL, make_tick
from tests.test_live_workstation import Stack, form, make_stack, select_and_attach


START = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def stack(tmp_path: Path):
    result = make_stack(tmp_path)
    try:
        yield result
    finally:
        result.close()


def _add_xauusd(stack: Stack) -> None:
    stack.fake.symbols["XAUUSD"] = dict(
        DEFAULT_SYMBOL,
        name="XAUUSD",
        description="Gold vs US Dollar",
        currency_base="XAU",
        currency_profit="USD",
        currency_margin="USD",
    )
    stack.fake.rates = [
        {
            "time": int((START + timedelta(minutes=minute)).timestamp()),
            "open": 4000,
            "high": 4002,
            "low": 3998,
            "close": 4001,
            "tick_volume": 1,
        }
        for minute in (0, 1)
    ]
    stack.fake.ticks = [
        make_tick(START + timedelta(minutes=minute), 4000, 4001)
        for minute in (0, 1)
    ]


def test_history_get_and_disconnected_post_do_not_attach(stack: Stack) -> None:
    status, html = stack.app.page("/history")
    assert status == HTTPStatus.OK
    assert "Import XAUUSD history" in html
    assert stack.fake.rate_history_calls == []
    assert stack.fake.tick_history_calls == []

    status, path, _message = stack.app.act(
        "import-history",
        form(stack.app, start="2026-03-01T12:00:00Z", end="2026-03-01T12:02:00Z"),
    )
    assert status == HTTPStatus.CONFLICT
    assert path == "/history"
    assert stack.app.history_report["reason"] == "history_attached_session_required"
    assert stack.fake.initialize_calls == []
    assert stack.fake.login_calls == []
    assert stack.fake.send_requests == []


def test_history_action_rejects_browser_controlled_fields(stack: Stack) -> None:
    status, path, _message = stack.app.act(
        "import-history",
        form(
            stack.app,
            start="2026-03-01T12:00:00Z",
            end="2026-03-01T12:02:00Z",
            symbol="EURUSD",
        ),
    )
    assert status == HTTPStatus.BAD_REQUEST
    assert path == "/history"
    assert stack.fake.rate_history_calls == []
    assert stack.fake.tick_history_calls == []


def test_history_action_exports_from_existing_session_without_new_lifecycle_or_orders(
    stack: Stack,
) -> None:
    select_and_attach(stack)
    _add_xauusd(stack)
    initialize_count = len(stack.fake.initialize_calls)
    login_count = len(stack.fake.login_calls)
    symbol_select_count = len(stack.fake.symbol_select_calls)

    status, path, message = stack.app.act(
        "import-history",
        form(stack.app, start="2026-03-01T12:00:00Z", end="2026-03-01T12:02:00Z"),
    )
    assert status == HTTPStatus.SEE_OTHER
    assert path == "/history"
    assert "COMPLETE" in message
    report = stack.app.history_report
    assert report["status"] == "COMPLETE"
    assert report["symbol"] == "XAUUSD"
    assert len(stack.fake.rate_history_calls) == 1
    assert len(stack.fake.tick_history_calls) == 1
    assert len(stack.fake.initialize_calls) == initialize_count
    assert len(stack.fake.login_calls) == login_count
    assert len(stack.fake.symbol_select_calls) == symbol_select_count
    assert stack.fake.send_requests == []
    assert stack.fake.protection_requests == []

    status, html = stack.app.page("/history")
    assert status == HTTPStatus.OK
    assert "Complete requested coverage" in html
    assert "m1_bars.csv" in html
    assert str(stack.app.settings.account_login) not in html
    assert "C:/Terminal/terminal64.exe" not in html
