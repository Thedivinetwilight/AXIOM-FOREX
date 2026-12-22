"""Read-only XAUUSD historical import tests using only FakeMT5."""

from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from axiom_forex.brokers.mt5.history_import import (
    MANUAL_EXPORT_FALLBACK,
    HistoryImportRefused,
    import_xauusd_history,
    parse_utc_window,
)
from axiom_forex.brokers.mt5.terminal import MT5Terminal
from axiom_forex.config.mt5 import MT5Settings
from tests.fake_mt5 import DEFAULT_SYMBOL, FakeMT5, make_tick


START = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
LOGIN = 55500123


def _symbol() -> dict[str, Any]:
    return dict(
        DEFAULT_SYMBOL,
        name="XAUUSD",
        description="Gold vs US Dollar",
        currency_base="XAU",
        currency_profit="USD",
        currency_margin="USD",
    )


def _bar(minute: int, *, price: float = 4000.0, msc: bool = False) -> dict[str, Any]:
    when = START + timedelta(minutes=minute)
    row: dict[str, Any] = {
        "time": int(when.timestamp()),
        "open": price,
        "high": price + 2,
        "low": price - 2,
        "close": price + 1,
        "tick_volume": 3,
        "real_volume": 2,
        "spread": 1,
    }
    if msc:
        row["time_msc"] = int(when.timestamp() * 1000)
    return row


def _tick(minute: int, *, second: int = 0, millisecond: int | None = None) -> dict[str, Any]:
    when = START + timedelta(minutes=minute, seconds=second)
    row = make_tick(when, 4000.0 + minute, 4001.0 + minute)
    row["time"] = int(when.timestamp())
    if millisecond is not None:
        row["time_msc"] = int(when.timestamp()) * 1000 + millisecond
        row["flags"] = 6
    return row


def _stack(
    *,
    bars: list[dict[str, Any]] | None = None,
    ticks: list[dict[str, Any]] | None = None,
    symbols: dict[str, dict[str, Any]] | None = None,
    basis: str | None = None,
    broker_offset_seconds: int = 0,
    stale_ticks: bool = False,
) -> tuple[FakeMT5, MT5Terminal, Any]:
    fake = FakeMT5(
        default_symbol=False,
        symbols=symbols if symbols is not None else {"XAUUSD": _symbol()},
        rates=bars or [],
        ticks=ticks or [],
        timestamp_basis=basis,
        broker_offset_seconds=broker_offset_seconds,
        stale_ticks=stale_ticks,
        account_login=LOGIN,
    )
    terminal = MT5Terminal(
        MT5Settings(
            terminal_path="C:/Terminal/terminal64.exe",
            server="Broker-Demo",
            account_login=LOGIN,
        ),
        module=fake,
    )
    terminal._connected = True

    class AttachedSession:
        connected = True

        def market_data_source(self) -> MT5Terminal:
            return terminal

    return fake, terminal, AttachedSession()


def _import(session: Any, output: Path, start: Any = START, end: Any = START + timedelta(minutes=2)):
    return import_xauusd_history(session, output, start, end, now=lambda: START)


def test_complete_export_has_exact_rows_provenance_and_verifiable_digests(tmp_path: Path) -> None:
    fake, _terminal, session = _stack(
        bars=[_bar(0), _bar(1)], ticks=[_tick(0), _tick(1)]
    )
    result = _import(session, tmp_path / "history")
    output = Path(result["output_directory"])
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))

    assert result["status"] == "COMPLETE"
    assert result["coverage"]["complete"] is True
    assert manifest["symbol"] == "XAUUSD"
    assert manifest["source"]["symbol"]["name"] == "XAUUSD"
    assert manifest["source"]["broker"]["server"] == "Broker-Demo"
    assert manifest["source"]["connection"] == "EXISTING_SESSION_ONLY"
    assert "55500123" not in json.dumps(manifest)
    assert "C:/Terminal" not in json.dumps(manifest)
    assert manifest["limitations"][-2] == "Strategy performance is UNVALIDATED."

    bars_bytes = (output / "m1_bars.csv").read_bytes()
    ticks_bytes = (output / "ticks.csv").read_bytes()
    bars_hash = hashlib.sha256(bars_bytes).hexdigest()
    ticks_hash = hashlib.sha256(ticks_bytes).hexdigest()
    assert manifest["files"]["bars"]["sha256"] == bars_hash
    assert manifest["files"]["ticks"]["sha256"] == ticks_hash
    assert manifest["digest"]["dataset"] == hashlib.sha256(
        f"{bars_hash}:{ticks_hash}".encode("ascii")
    ).hexdigest()
    with (output / "ticks.csv").open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["bid"] for row in rows] == ["4000.0", "4001.0"]
    assert [row["ask"] for row in rows] == ["4001.0", "4002.0"]
    assert fake.initialize_calls == []
    assert fake.login_calls == []
    assert fake.shutdown_calls == 0
    assert fake.symbol_select_calls == []
    assert fake.send_requests == []
    assert fake.protection_requests == []


def test_partial_export_reports_exact_missing_minute_and_fallback(tmp_path: Path) -> None:
    _fake, _terminal, session = _stack(
        bars=[_bar(0), _bar(2)], ticks=[_tick(0), _tick(2)]
    )
    result = _import(session, tmp_path / "history", end=START + timedelta(minutes=3))
    assert result["status"] == "PARTIAL"
    assert result["coverage"]["complete"] is False
    expected = {
        "kind": "M1_BAR_MISSING",
        "start": "2026-03-01T12:01:00Z",
        "end": "2026-03-01T12:02:00Z",
        "minutes": 1,
    }
    assert expected in result["coverage"]["bars"]["gaps"]
    tick_gap = dict(expected, kind="NO_TICKS_RETURNED")
    assert tick_gap in result["coverage"]["ticks"]["gaps"]
    assert result["manual_export"] == MANUAL_EXPORT_FALLBACK
    assert Path(result["output_directory"], "m1_bars.csv").exists()
    manifest = json.loads(Path(result["output_directory"], "manifest.json").read_text())
    assert manifest["status"] == "PARTIAL"


def test_empty_response_is_partial_not_silent_complete(tmp_path: Path) -> None:
    _fake, _terminal, session = _stack()
    result = _import(session, tmp_path / "history")
    assert result["status"] == "PARTIAL"
    assert result["coverage"]["bars"]["received"] == 0
    assert result["coverage"]["ticks"]["received"] == 0
    assert result["coverage"]["bars"]["missing"] == 2
    assert result["coverage"]["ticks"]["minutes_without_ticks"] == 2
    with Path(result["output_directory"], "ticks.csv").open(newline="") as stream:
        assert list(csv.DictReader(stream)) == []


def test_exact_symbol_is_required_and_no_alias_fallback_is_attempted(tmp_path: Path) -> None:
    fake, _terminal, session = _stack(
        symbols={"XAUUSD.pro": _symbol()}, bars=[_bar(0)], ticks=[_tick(0)]
    )
    with pytest.raises(HistoryImportRefused) as refused:
        _import(session, tmp_path / "history")
    assert refused.value.reason == "mt5_symbol_not_found"
    assert fake.rate_history_calls == []
    assert fake.tick_history_calls == []
    assert not (tmp_path / "history").exists()


def test_disconnected_session_is_refused_before_any_terminal_read(tmp_path: Path) -> None:
    fake, _terminal, session = _stack(bars=[_bar(0)], ticks=[_tick(0)])
    session.connected = False
    with pytest.raises(HistoryImportRefused) as refused:
        _import(session, tmp_path / "history")
    assert refused.value.reason == "history_attached_session_required"
    assert fake.rate_history_calls == []
    assert fake.tick_history_calls == []


def test_malformed_rates_response_does_not_write_dataset(tmp_path: Path) -> None:
    fake, _terminal, session = _stack(bars=[_bar(0)], ticks=[_tick(0)])
    fake.copy_rates_range = lambda *args: None
    with pytest.raises(HistoryImportRefused) as refused:
        _import(session, tmp_path / "history")
    assert refused.value.reason == "mt5_rates_history_invalid"
    assert not (tmp_path / "history").exists()


def test_malformed_tick_row_does_not_write_dataset(tmp_path: Path) -> None:
    fake, _terminal, session = _stack(bars=[_bar(0)], ticks=[_tick(0)])
    fake.copy_ticks_range = lambda *args: (
        SimpleNamespace(time=int(START.timestamp()), bid=None, ask=4001.0),
    )
    with pytest.raises(HistoryImportRefused) as refused:
        _import(session, tmp_path / "history")
    assert refused.value.reason == "mt5_tick_history_invalid"
    assert not (tmp_path / "history").exists()


def test_ambiguous_copy_api_time_basis_is_refused(tmp_path: Path) -> None:
    _fake, _terminal, session = _stack(bars=[_bar(0)], ticks=[_tick(0)], basis="SERVER_LOCAL")
    with pytest.raises(HistoryImportRefused) as refused:
        _import(session, tmp_path / "history")
    assert refused.value.reason == "mt5_rates_time_basis_unconfirmed"
    assert not (tmp_path / "history").exists()


def test_identity_change_during_read_writes_no_dataset(tmp_path: Path) -> None:
    _fake, terminal, session = _stack(bars=[_bar(0), _bar(1)], ticks=[_tick(0), _tick(1)])
    original_status = terminal.status
    first = original_status()
    statuses = iter((first, replace(first, account_login=LOGIN + 1)))
    terminal.status = lambda: next(statuses)
    with pytest.raises(HistoryImportRefused) as refused:
        _import(session, tmp_path / "history")
    assert refused.value.reason == "history_identity_changed"
    assert not (tmp_path / "history").exists()


def test_broker_disconnected_terminal_is_refused_without_reconnect(tmp_path: Path) -> None:
    fake, terminal, session = _stack(bars=[_bar(0)], ticks=[_tick(0)])
    fake.terminal_connected = False
    with pytest.raises(HistoryImportRefused) as refused:
        _import(session, tmp_path / "history")
    assert refused.value.reason == "history_terminal_not_connected"
    assert fake.initialize_calls == []
    assert fake.login_calls == []
    assert not (tmp_path / "history").exists()


def test_window_must_be_aware_and_minute_aligned_before_reads(tmp_path: Path) -> None:
    fake, _terminal, session = _stack(bars=[_bar(0)], ticks=[_tick(0)])
    with pytest.raises(HistoryImportRefused) as naive:
        _import(session, tmp_path / "history", start=START.replace(tzinfo=None))
    assert naive.value.reason == "history_time_basis_unconfirmed"
    with pytest.raises(HistoryImportRefused) as aligned:
        _import(session, tmp_path / "history", start=START + timedelta(seconds=1))
    assert aligned.value.reason == "history_window_not_minute_aligned"
    assert fake.rate_history_calls == []
    assert fake.tick_history_calls == []
    with pytest.raises(HistoryImportRefused):
        parse_utc_window(START, START)


def test_tick_milliseconds_and_sequence_are_preserved(tmp_path: Path) -> None:
    first = _tick(0, millisecond=100)
    second = _tick(0, millisecond=900)
    _fake, _terminal, session = _stack(bars=[_bar(0, msc=True)], ticks=[second, first])
    result = _import(session, tmp_path / "history", end=START + timedelta(minutes=1))
    with Path(result["output_directory"], "ticks.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["time_msc"] for row in rows] == [
        str(int(START.timestamp()) * 1000 + 100),
        str(int(START.timestamp()) * 1000 + 900),
    ]
    assert [row["timestamp_utc"].split(".")[1] for row in rows] == ["100Z", "900Z"]
    assert [row["sequence"] for row in rows] == ["1", "2"]


def test_inclusive_mt5_end_boundary_is_filtered_from_half_open_export(tmp_path: Path) -> None:
    fake, _terminal, session = _stack(bars=[_bar(0), _bar(1)], ticks=[_tick(0), _tick(1)])
    bars = [_bar(0), _bar(1), _bar(2)]
    ticks = [_tick(0), _tick(1), _tick(2), _tick(2, millisecond=500)]
    fake.copy_rates_range = lambda *args: tuple(SimpleNamespace(**row) for row in bars)
    fake.copy_ticks_range = lambda *args: tuple(SimpleNamespace(**row) for row in ticks)
    result = _import(session, tmp_path / "history")
    assert result["status"] == "COMPLETE"
    assert result["coverage"]["bars"]["received"] == 2
    assert result["coverage"]["ticks"]["received"] == 2
    with Path(result["output_directory"], "m1_bars.csv").open(newline="") as stream:
        assert [row["timestamp_utc"] for row in csv.DictReader(stream)] == [
            "2026-03-01T12:00:00Z",
            "2026-03-01T12:01:00Z",
        ]


def test_chunked_reads_cover_half_open_range_without_duplicate_bars(tmp_path: Path) -> None:
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = start + timedelta(hours=25)
    bars = []
    cursor = start
    while cursor < end:
        bars.append(
            {
                "time": int(cursor.timestamp()),
                "open": 4000,
                "high": 4002,
                "low": 3998,
                "close": 4001,
                "tick_volume": 1,
            }
        )
        cursor += timedelta(minutes=1)
    ticks = [
        make_tick(start + timedelta(hours=hour), 4000, 4001)
        for hour in (0, 6, 12, 18, 24)
    ]
    fake, _terminal, session = _stack(bars=bars, ticks=ticks)
    result = import_xauusd_history(session, tmp_path / "history", start, end, now=lambda: start)
    assert result["coverage"]["bars"]["received"] == 1500
    assert len(fake.rate_history_calls) == 2
    assert len(fake.tick_history_calls) == 5
    assert all(call[0] == "XAUUSD" for call in fake.rate_history_calls + fake.tick_history_calls)


def test_documented_utc_copy_import_is_not_shifted_by_server_local_offset(tmp_path: Path) -> None:
    fake, _terminal, session = _stack(
        bars=[_bar(0), _bar(1)],
        ticks=[_tick(0), _tick(1)],
        broker_offset_seconds=3 * 3600,
    )
    result = _import(session, tmp_path / "history")
    manifest = json.loads(
        Path(result["output_directory"], "manifest.json").read_text(encoding="utf-8")
    )
    assert result["status"] == "COMPLETE"
    assert fake.rate_history_calls[0][2:] == (START, START + timedelta(minutes=2))
    assert fake.tick_history_calls[0][1:3] == (START, START + timedelta(minutes=2))
    assert manifest["requested_range"]["start"] == "2026-03-01T12:00:00Z"
    assert manifest["requested_range"]["end"] == "2026-03-01T12:02:00Z"
