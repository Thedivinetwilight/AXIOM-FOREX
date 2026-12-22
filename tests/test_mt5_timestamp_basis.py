"""FakeMT5 wrapper regressions for explicit timestamp-domain evidence."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from axiom_forex.brokers.mt5.reconcile import (
    MT5ReconciliationError,
    history_deals,
)
from axiom_forex.brokers.mt5.terminal import MT5DataRefused, MT5Terminal
from axiom_forex.config.mt5 import MT5Settings
from tests.fake_mt5 import FakeMT5, make_history_deal


NOW = datetime(2026, 3, 1, 12, 0, 0, tzinfo=timezone.utc)
SYMBOL = "EURUSD.pro"


def terminal_for(fake: FakeMT5) -> MT5Terminal:
    fake.symbols[SYMBOL]["time"] = int(NOW.timestamp())
    settings = MT5Settings(
        terminal_path="C:/Terminal/terminal64.exe",
        server="Broker-Demo",
        account_login=1,
    )
    terminal = MT5Terminal(settings, module=fake, clock=lambda: NOW)
    # These are read-only wrapper tests; lifecycle connection is not the
    # behavior under test and no real terminal is involved.
    terminal._connected = True
    return terminal


def test_fresh_live_quote_uses_documented_utc_copy_ticks_from() -> None:
    fake = FakeMT5(timestamp_basis=None)
    terminal = terminal_for(fake)
    tick = terminal.tick(SYMBOL)
    assert tick.time_basis == "UTC"
    assert tick.time == NOW
    assert fake.copy_ticks_from_calls
    assert fake.copy_ticks_from_calls[-1][1].tzinfo is timezone.utc


def test_copy_rates_retain_documented_utc_without_module_declaration() -> None:
    fake = FakeMT5(
        timestamp_basis=None,
        rates=[{
            "time": int(NOW.timestamp()),
            "open": 1.1,
            "high": 1.2,
            "low": 1.0,
            "close": 1.15,
            "tick_volume": 1,
        }],
    )
    # No attribute at all models the official module's lack of a basis
    # declaration; copy_rates_range has its own documented UTC behavior.
    rows = terminal_for(fake).rates(
        SYMBOL,
        "1m",
        start=NOW - timedelta(minutes=1),
        end=NOW + timedelta(minutes=1),
    )
    assert len(rows) == 1
    assert rows[0]["time_basis"] == "UTC"
    assert rows[0]["timestamp"] == NOW


def test_conflicting_basis_on_documented_utc_copy_response_is_refused() -> None:
    fake = FakeMT5(timestamp_basis="SERVER_LOCAL")
    with pytest.raises(MT5DataRefused) as refused:
        terminal_for(fake).tick(SYMBOL)
    assert refused.value.reason == "mt5_tick_copy_time_basis_conflict"


def test_broken_module_basis_metadata_fails_closed() -> None:
    class BrokenBasisModule:
        def __init__(self, delegate: FakeMT5) -> None:
            self._delegate = delegate

        @property
        def timestamp_basis(self) -> str:
            raise RuntimeError("metadata unavailable")

        def __getattr__(self, name: str) -> Any:
            return getattr(self._delegate, name)

    fake = FakeMT5()
    terminal = terminal_for(fake)
    terminal.module = BrokenBasisModule(fake)
    with pytest.raises(MT5DataRefused) as refused:
        terminal.tick(SYMBOL)
    assert refused.value.reason == "mt5_tick_copy_time_basis_conflict"


def test_strict_history_accepts_explicit_record_utc() -> None:
    deal = make_history_deal(
        ticket=1,
        order=2,
        position_id=3,
        symbol=SYMBOL,
        side="BUY",
        entry=0,
        volume=0.01,
        price=1.1,
        magic=1,
        comment="utc-fixture",
        time=NOW,
    )
    fake = FakeMT5(history_deals=[deal], timestamp_basis=None)
    original = fake.history_deals_get

    def explicit_utc(*args: Any, **kwargs: Any):
        rows = original(*args, **kwargs)
        return tuple(
            SimpleNamespace(**dict(vars(row), time_basis="UTC"))
            for row in rows or ()
        )

    fake.history_deals_get = explicit_utc
    deals = history_deals(
        terminal_for(fake),
        start=NOW - timedelta(minutes=1),
        end=NOW + timedelta(minutes=1),
        strict=True,
    )
    assert len(deals) == 1
    assert deals[0].time == NOW
    assert deals[0].time_basis == "UTC"


def test_empty_strict_history_without_response_evidence_is_refused() -> None:
    fake = FakeMT5(history_deals=[], timestamp_basis=None)
    with pytest.raises(MT5ReconciliationError) as refused:
        history_deals(
            terminal_for(fake),
            start=NOW - timedelta(minutes=1),
            end=NOW + timedelta(minutes=1),
            strict=True,
        )
    assert refused.value.reason == "mt5_deal_time_basis_unconfirmed"


def test_malformed_strict_history_is_not_an_empty_result() -> None:
    fake = FakeMT5(timestamp_basis="UTC")
    fake.history_deals_get = lambda *args, **kwargs: 0
    with pytest.raises(MT5ReconciliationError) as refused:
        history_deals(
            terminal_for(fake),
            start=NOW - timedelta(minutes=1),
            end=NOW + timedelta(minutes=1),
            strict=True,
        )
    assert refused.value.reason == "mt5_deal_history_invalid"


def test_strict_history_rejects_naive_window_before_calling_broker() -> None:
    fake = FakeMT5(timestamp_basis="UTC")
    with pytest.raises(MT5ReconciliationError) as refused:
        history_deals(
            terminal_for(fake),
            start=NOW.replace(tzinfo=None),
            end=NOW + timedelta(minutes=1),
            strict=True,
        )
    assert refused.value.reason == "mt5_deal_history_window_invalid"
    assert fake.history_deals_calls == []


@pytest.mark.parametrize("offset_seconds", [0, 7200, 10800])
def test_documented_utc_copy_ticks_are_independent_of_server_offset(offset_seconds: int) -> None:
    fake = FakeMT5(timestamp_basis=None, broker_offset_seconds=offset_seconds)
    tick = terminal_for(fake).tick(SYMBOL)
    assert tick.time == NOW
    assert tick.time_basis == "UTC"


def test_fake_offset_change_affects_undocumented_live_api_not_copy_utc() -> None:
    fake = FakeMT5(timestamp_basis=None, broker_offset_seconds=7200)
    fake.symbols[SYMBOL]["time"] = int(NOW.timestamp())
    first_server_stamp = fake.symbol_info_tick(SYMBOL).time
    first_copy_quote = terminal_for(fake).tick(SYMBOL)
    fake.broker_offset_seconds = 10800
    second_server_stamp = fake.symbol_info_tick(SYMBOL).time
    second_copy_quote = terminal_for(fake).tick(SYMBOL)
    assert second_server_stamp - first_server_stamp == 3600
    assert first_copy_quote.time == second_copy_quote.time == NOW


def test_stale_copy_tick_is_refused_by_terminal_wrapper() -> None:
    fake = FakeMT5(timestamp_basis=None, stale_ticks=True)
    with pytest.raises(MT5DataRefused) as refused:
        terminal_for(fake).tick(SYMBOL)
    assert refused.value.reason == "mt5_tick_copy_stale"
