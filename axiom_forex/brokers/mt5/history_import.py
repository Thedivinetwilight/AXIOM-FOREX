"""Read-only, exact-XAUUSD history export from an attached MT5 terminal.

This module deliberately does not own a terminal lifecycle.  It requires the
workstation's already-connected observation session and only calls the terminal's
read methods.  It never connects, disconnects, logs in, changes settings, selects
a symbol in Market Watch, or sends/modifies/closes an order.

A successful read can produce a COMPLETE or PARTIAL local dataset.  PARTIAL is
important: the CSVs contain only rows actually returned by MT5, while the
manifest names every missing UTC interval and the manual-export fallback.  An
API, timestamp, or parse failure refuses the whole import instead of writing a
look-alike dataset.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .identity import account_fingerprint
from .terminal import MT5DataRefused, MT5Error, MT5Terminal, MT5Tick

HISTORY_SYMBOL = "XAUUSD"
HISTORY_TIMEFRAME = "1m"
HISTORY_SCHEMA_VERSION = 1
BAR_CHUNK = timedelta(days=1)
TICK_CHUNK = timedelta(hours=6)
MINUTE = timedelta(minutes=1)

BAR_COLUMNS = (
    "symbol",
    "timeframe",
    "timestamp_utc",
    "time_msc",
    "open",
    "high",
    "low",
    "close",
    "tick_volume",
    "real_volume",
    "spread_points",
    "price_basis",
    "time_basis",
    "source",
)
TICK_COLUMNS = (
    "sequence",
    "symbol",
    "timestamp_utc",
    "time_msc",
    "bid",
    "ask",
    "last",
    "volume",
    "time_basis",
    "flags",
    "source",
)

MANUAL_EXPORT_FALLBACK = (
    "In MetaTrader 5, export exact symbol XAUUSD M1 bars and bid/ask ticks "
    "for the same half-open UTC range [start, end). Do not change the account "
    "or terminal settings. Preserve time_msc where available and compare the "
    "exported row counts and UTC intervals with this manifest."
)


class HistoryImportRefused(Exception):
    """A safe, operator-readable import refusal with no raw broker exception."""

    def __init__(self, reason: str, detail: str = "", hint: str = "") -> None:
        self.reason = str(reason or "history_import_refused")
        self.detail = str(detail or "")[:300]
        self.hint = str(hint or "")[:500]
        super().__init__(self.reason if not self.detail else f"{self.reason}: {self.detail}")

    def view(self) -> dict[str, Any]:
        return {
            "ok": False,
            "status": "REFUSED",
            "reason": self.reason,
            "detail": self.detail,
            "hint": self.hint,
            "manual_export": MANUAL_EXPORT_FALLBACK,
        }


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc(value: datetime | str, name: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise HistoryImportRefused(
                "history_window_invalid", f"{name} is not an ISO-8601 datetime"
            ) from exc
    else:
        raise HistoryImportRefused("history_window_invalid", f"{name} is not a datetime")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HistoryImportRefused(
            "history_time_basis_unconfirmed", f"{name} must include a UTC offset"
        )
    try:
        parsed = parsed.astimezone(timezone.utc)
    except (OverflowError, ValueError) as exc:
        raise HistoryImportRefused("history_window_invalid", f"{name} is invalid") from exc
    if parsed.second or parsed.microsecond:
        raise HistoryImportRefused(
            "history_window_not_minute_aligned", f"{name} must be aligned to a whole UTC minute"
        )
    return parsed


def parse_utc_window(start: datetime | str, end: datetime | str) -> tuple[datetime, datetime]:
    """Parse an aware, whole-minute, half-open UTC interval."""

    first = _parse_utc(start, "start")
    last = _parse_utc(end, "end")
    if first >= last:
        raise HistoryImportRefused("history_window_invalid", "start must be before end")
    return first, last


def _iso(value: datetime) -> str:
    value = value.astimezone(timezone.utc)
    if value.microsecond:
        return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def _decimal_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    number = Decimal(str(value))
    if not number.is_finite():
        raise HistoryImportRefused("history_export_invalid", "non-finite numeric value")
    return format(number, "f")


def _csv_bytes(columns: Iterable[str], rows: Iterable[Mapping[str, Any]]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(tuple(columns))
    for row in rows:
        writer.writerow([row.get(column, "") for column in columns])
    return stream.getvalue().encode("utf-8")


def _chunks(start: datetime, end: datetime, size: timedelta) -> Iterable[tuple[datetime, datetime]]:
    cursor = start
    while cursor < end:
        following = min(cursor + size, end)
        yield cursor, following
        cursor = following


def _gap_intervals(missing: Iterable[datetime], end: datetime, kind: str) -> list[dict[str, Any]]:
    """Compress consecutive missing minute starts into half-open intervals."""

    ordered = sorted(set(missing))
    if not ordered:
        return []
    gaps: list[dict[str, Any]] = []
    group_start = ordered[0]
    previous = group_start
    for current in ordered[1:]:
        if current - previous != MINUTE:
            gaps.append(
                {
                    "kind": kind,
                    "start": _iso(group_start),
                    "end": _iso(previous + MINUTE),
                    "minutes": int((previous + MINUTE - group_start).total_seconds() // 60),
                }
            )
            group_start = current
        previous = current
    gaps.append(
        {
            "kind": kind,
            "start": _iso(group_start),
            "end": _iso(min(previous + MINUTE, end)),
            "minutes": int((min(previous + MINUTE, end) - group_start).total_seconds() // 60),
        }
    )
    return gaps


def _expected_minutes(start: datetime, end: datetime) -> list[datetime]:
    result: list[datetime] = []
    cursor = start
    while cursor < end:
        result.append(cursor)
        cursor += MINUTE
    return result


def _status_identity(status: Any) -> dict[str, Any]:
    """Build provenance without copying the raw account login or terminal path."""

    login = int(getattr(status, "account_login", 0) or 0)
    server = str(getattr(status, "account_server", "") or "").strip()
    if not bool(getattr(status, "terminal_connected", False)):
        raise HistoryImportRefused(
            "history_terminal_not_connected",
            "the attached MT5 terminal is not connected to its broker",
            "Reconnect inside MetaTrader 5, then use the existing Setup attach flow; this importer will not reconnect.",
        )
    if login <= 0 or not server or not bool(getattr(status, "connected", False)):
        raise HistoryImportRefused(
            "history_provenance_incomplete",
            "the attached terminal did not report a usable account/server identity",
            "Reconfirm the existing terminal identity in Setup; AXIOM will not switch accounts.",
        )
    return {
        "type": "ATTACHED_MT5_TERMINAL",
        "connection": "EXISTING_SESSION_ONLY",
        "broker": {
            "company": str(getattr(status, "company", "") or ""),
            "server": server,
            "account_fingerprint": account_fingerprint(login),
            "account_currency": str(getattr(status, "account_currency", "") or ""),
        },
        "terminal": {
            "name": str(getattr(status, "terminal_name", "") or ""),
            "build": int(getattr(status, "build", 0) or 0),
            "pid": int(getattr(status, "terminal_pid", 0) or 0),
        },
        "module_version": str(getattr(status, "module_version", "") or ""),
    }


def _identity_token(status: Any) -> tuple[int, str, int, str]:
    # Raw login/path stay in this in-memory comparison only.  They are never
    # copied into the export or an operator-facing error.
    return (
        int(getattr(status, "account_login", 0) or 0),
        str(getattr(status, "account_server", "") or ""),
        int(getattr(status, "terminal_pid", 0) or 0),
        str(getattr(status, "path", "") or ""),
    )


def _symbol_provenance(terminal: MT5Terminal) -> dict[str, Any]:
    names = terminal.symbol_names()
    if HISTORY_SYMBOL not in names:
        raise HistoryImportRefused(
            "mt5_symbol_not_found",
            "exact XAUUSD is not present; aliases and suffixed symbols are not accepted",
            "Open the intended terminal/account in MT5 and confirm its exact XAUUSD symbol.",
        )
    info = terminal.symbol_info(HISTORY_SYMBOL)
    if info.name != HISTORY_SYMBOL:
        raise HistoryImportRefused("history_symbol_mismatch", "MT5 returned a different symbol identity")
    view = info.audit_view()
    keys = (
        "description",
        "digits",
        "point",
        "currency_base",
        "currency_profit",
        "currency_margin",
        "trade_mode",
        "calculation",
        "sector",
        "time_basis",
        "source",
    )
    result: dict[str, Any] = {"name": info.name}
    for key in keys:
        value = view.get(key)
        if value is None:
            continue
        if isinstance(value, Decimal):
            value = _decimal_text(value)
        elif isinstance(value, datetime):
            value = _iso(value)
        result[key] = value
    return result


def _read_history(
    terminal: MT5Terminal, start: datetime, end: datetime
) -> tuple[list[dict[str, Any]], list[MT5Tick]]:
    bars: list[dict[str, Any]] = []
    for chunk_start, chunk_end in _chunks(start, end, BAR_CHUNK):
        try:
            chunk_bars = terminal.rates(
                HISTORY_SYMBOL,
                HISTORY_TIMEFRAME,
                start=chunk_start,
                end=chunk_end,
                strict=True,
            )
            # MT5's date_to is inclusive.  AXIOM's requested range and each
            # chunk are half-open, so discard the boundary here; the next chunk
            # will read it as its inclusive start when appropriate.
            bars.extend(row for row in chunk_bars if row["timestamp"] < chunk_end)
        except MT5DataRefused as exc:
            raise HistoryImportRefused(
                exc.reason,
                f"M1 read failed for [{_iso(chunk_start)}, {_iso(chunk_end)}) UTC",
                "Use the manual export fallback or retry after the terminal history is available.",
            ) from exc
    ticks: list[MT5Tick] = []
    for chunk_start, chunk_end in _chunks(start, end, TICK_CHUNK):
        try:
            chunk_ticks = terminal.ticks(
                HISTORY_SYMBOL, chunk_start, chunk_end, strict=True
            )
            ticks.extend(tick for tick in chunk_ticks if tick.time < chunk_end)
        except MT5DataRefused as exc:
            raise HistoryImportRefused(
                exc.reason,
                f"tick read failed for [{_iso(chunk_start)}, {_iso(chunk_end)}) UTC",
                "Use the manual export fallback or retry after the terminal history is available.",
            ) from exc
    bars.sort(key=lambda row: row["timestamp"])
    ticks.sort(key=lambda tick: tick.time)
    return bars, ticks


def _validate_rows(
    bars: list[dict[str, Any]], ticks: list[MT5Tick], start: datetime, end: datetime
) -> None:
    seen: set[datetime] = set()
    for row in bars:
        when = row.get("timestamp")
        if (
            row.get("symbol") != HISTORY_SYMBOL
            or row.get("timeframe") != HISTORY_TIMEFRAME
            or row.get("duration_seconds") != 60
            or row.get("price_basis") != "BID_ONLY"
            or not isinstance(when, datetime)
            or when.tzinfo is None
            or when.utcoffset() != timedelta(0)
            or when.second or when.microsecond
            or when < start
            or when >= end
            or when in seen
        ):
            raise HistoryImportRefused("history_bar_validation_failed")
        seen.add(when)
    previous: datetime | None = None
    for tick in ticks:
        if (
            tick.symbol != HISTORY_SYMBOL
            or tick.time_basis != "UTC"
            or tick.time.tzinfo is None
            or tick.time.utcoffset() != timedelta(0)
            or tick.time < start
            or tick.time >= end
            or tick.bid <= 0
            or tick.ask <= 0
            or tick.ask < tick.bid
            or (previous is not None and tick.time < previous)
        ):
            raise HistoryImportRefused("history_tick_validation_failed")
        previous = tick.time


def _coverage(
    bars: list[dict[str, Any]], ticks: list[MT5Tick], start: datetime, end: datetime
) -> tuple[dict[str, Any], bool]:
    expected = _expected_minutes(start, end)
    bar_times = {row["timestamp"] for row in bars}
    missing_bars = [when for when in expected if when not in bar_times]
    bar_gaps = _gap_intervals(missing_bars, end, "M1_BAR_MISSING")
    tick_minutes = {tick.time.replace(second=0, microsecond=0) for tick in ticks}
    missing_tick_minutes = [when for when in expected if when not in tick_minutes]
    tick_gaps = _gap_intervals(missing_tick_minutes, end, "NO_TICKS_RETURNED")
    complete = not bar_gaps and not tick_gaps
    return {
        "requested_start": _iso(start),
        "requested_end": _iso(end),
        "range_convention": "HALF_OPEN_START_INCLUSIVE_END_EXCLUSIVE",
        "requested_minutes": len(expected),
        "bars": {
            "expected": len(expected),
            "received": len(bars),
            "missing": len(missing_bars),
            "first": _iso(min(bar_times)) if bar_times else None,
            "last": _iso(max(bar_times)) if bar_times else None,
            "complete": not bar_gaps,
            "gaps": bar_gaps,
        },
        "ticks": {
            "received": len(ticks),
            "first": _iso(min(tick.time for tick in ticks)) if ticks else None,
            "last": _iso(max(tick.time for tick in ticks)) if ticks else None,
            "minutes_with_ticks": len(tick_minutes),
            "minutes_without_ticks": len(missing_tick_minutes),
            # No-tick minutes are reported as observed absence, not asserted to
            # be a broker outage or a market-calendar closure.
            "complete": not tick_gaps,
            "gaps": tick_gaps,
            "interpretation": "NO_TICKS_RETURNED does not prove a broker outage or market closure.",
        },
        "complete": complete,
    }, complete


def _write_dataset(
    output_root: Path,
    *,
    bars: list[dict[str, Any]],
    ticks: list[MT5Tick],
    provenance: Mapping[str, Any],
    symbol: Mapping[str, Any],
    start: datetime,
    end: datetime,
    coverage: Mapping[str, Any],
    complete: bool,
    imported_at: datetime,
) -> dict[str, Any]:
    bar_rows: list[dict[str, Any]] = []
    for row in bars:
        bar_rows.append(
            {
                "symbol": HISTORY_SYMBOL,
                "timeframe": HISTORY_TIMEFRAME,
                "timestamp_utc": _iso(row["timestamp"]),
                "time_msc": row.get("time_msc") or "",
                "open": _decimal_text(row.get("open")),
                "high": _decimal_text(row.get("high")),
                "low": _decimal_text(row.get("low")),
                "close": _decimal_text(row.get("close")),
                "tick_volume": _decimal_text(row.get("tick_volume")),
                "real_volume": _decimal_text(row.get("real_volume")),
                "spread_points": _decimal_text(row.get("spread_points")),
                "price_basis": "BID_ONLY",
                "time_basis": "UTC",
                "source": "mt5_copy_rates_range",
            }
        )
    tick_rows: list[dict[str, Any]] = []
    for sequence, tick in enumerate(ticks, start=1):
        tick_rows.append(
            {
                "sequence": sequence,
                "symbol": HISTORY_SYMBOL,
                "timestamp_utc": _iso(tick.time),
                "time_msc": tick.time_msc or "",
                "bid": _decimal_text(tick.bid),
                "ask": _decimal_text(tick.ask),
                "last": _decimal_text(tick.last),
                "volume": _decimal_text(tick.volume),
                "time_basis": "UTC",
                "flags": tick.flags if tick.flags is not None else "",
                "source": "mt5_copy_ticks_range",
            }
        )
    bars_bytes = _csv_bytes(BAR_COLUMNS, bar_rows)
    ticks_bytes = _csv_bytes(TICK_COLUMNS, tick_rows)
    bars_digest = hashlib.sha256(bars_bytes).hexdigest()
    ticks_digest = hashlib.sha256(ticks_bytes).hexdigest()
    dataset_digest = hashlib.sha256(f"{bars_digest}:{ticks_digest}".encode("ascii")).hexdigest()
    run_id = imported_at.strftime("%Y%m%dT%H%M%SZ") + "-" + dataset_digest[:12]
    output_root.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".history-import-", dir=str(output_root)))
    final = output_root / run_id
    suffix = 2
    while final.exists():
        final = output_root / f"{run_id}-{suffix}"
        suffix += 1
    try:
        (temporary / "m1_bars.csv").write_bytes(bars_bytes)
        (temporary / "ticks.csv").write_bytes(ticks_bytes)
        manifest: dict[str, Any] = {
            "schema_version": HISTORY_SCHEMA_VERSION,
            "ok": True,
            "status": "COMPLETE" if complete else "PARTIAL",
            "symbol": HISTORY_SYMBOL,
            "timeframe": "M1",
            "price_basis": {"bars": "BID_ONLY", "ticks": "BID_ASK"},
            "requested_range": {
                "start": _iso(start),
                "end": _iso(end),
                "convention": "HALF_OPEN_START_INCLUSIVE_END_EXCLUSIVE",
            },
            "imported_at": _iso(imported_at),
            "source": {**dict(provenance), "symbol": dict(symbol)},
            "coverage": dict(coverage),
            "files": {
                "bars": {
                    "path": "m1_bars.csv",
                    "rows": len(bar_rows),
                    "sha256": bars_digest,
                },
                "ticks": {
                    "path": "ticks.csv",
                    "rows": len(tick_rows),
                    "sha256": ticks_digest,
                },
            },
            "digest": {
                "algorithm": "SHA-256",
                "bars": bars_digest,
                "ticks": ticks_digest,
                "dataset": dataset_digest,
                "dataset_input": "ASCII bars_sha256 + ':' + ticks_sha256",
            },
            "manual_export": MANUAL_EXPORT_FALLBACK,
            "limitations": [
                "Only rows returned by the attached MT5 terminal are included.",
                "M1 bars are BID_ONLY; ticks retain separate bid and ask values.",
                "Strategy performance is UNVALIDATED.",
                "No real-terminal, real-account, profitability, or order-submission verification is claimed.",
            ],
        }
        (temporary / "manifest.json").write_text(
            json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        temporary.replace(final)
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    manifest["output_directory"] = str(final)
    manifest["manifest_sha256"] = hashlib.sha256(
        (final / "manifest.json").read_bytes()
    ).hexdigest()
    manifest["files_written"] = ["m1_bars.csv", "ticks.csv", "manifest.json"]
    return manifest


def import_xauusd_history(
    session: Any,
    output_root: str | Path,
    start: datetime | str,
    end: datetime | str,
    *,
    now: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """Export exact XAUUSD history from an existing attached observation session.

    The caller must not pass a disconnected session or a new connection profile.
    No method on ``session`` that connects or changes lifecycle state is called.
    """

    first, last = parse_utc_window(start, end)
    if not bool(getattr(session, "connected", False)):
        raise HistoryImportRefused(
            "history_attached_session_required",
            "the MT5 observation session is not connected",
            "Use the existing Setup attach flow; this importer will not connect or log in.",
        )
    reader = getattr(session, "market_data_source", None)
    if not callable(reader):
        raise HistoryImportRefused("history_attached_session_required")
    terminal = reader()
    if not isinstance(terminal, MT5Terminal) or not terminal.connected:
        raise HistoryImportRefused(
            "history_attached_session_required",
            "no read-only attached MT5 terminal is available",
        )
    try:
        before = terminal.status()
        provenance = _status_identity(before)
        symbol = _symbol_provenance(terminal)
        bars, ticks = _read_history(terminal, first, last)
        _validate_rows(bars, ticks, first, last)
        after = terminal.status()
        if (
            _identity_token(before) != _identity_token(after)
            or not after.connected
            or not bool(getattr(after, "terminal_connected", False))
        ):
            raise HistoryImportRefused(
                "history_identity_changed",
                "the attached terminal identity changed during the read",
                "No dataset was written. Reconfirm the existing terminal in Setup.",
            )
        coverage, complete = _coverage(bars, ticks, first, last)
        imported_at = (now or _utc_now)()
        if imported_at.tzinfo is None or imported_at.utcoffset() is None:
            raise HistoryImportRefused("history_clock_invalid", "import clock must include UTC offset")
        imported_at = imported_at.astimezone(timezone.utc)
        return _write_dataset(
            Path(output_root),
            bars=bars,
            ticks=ticks,
            provenance=provenance,
            symbol=symbol,
            start=first,
            end=last,
            coverage=coverage,
            complete=complete,
            imported_at=imported_at,
        )
    except HistoryImportRefused:
        raise
    except MT5Error as exc:
        raise HistoryImportRefused(
            exc.reason,
            "the attached terminal refused a read-only history operation",
            MANUAL_EXPORT_FALLBACK,
        ) from exc
    except Exception as exc:
        # Do not expose raw terminal exception text or account values.
        raise HistoryImportRefused(
            "history_import_failed",
            type(exc).__name__,
            MANUAL_EXPORT_FALLBACK,
        ) from exc


__all__ = [
    "BAR_CHUNK",
    "HISTORY_SYMBOL",
    "HISTORY_TIMEFRAME",
    "MANUAL_EXPORT_FALLBACK",
    "TICK_CHUNK",
    "HistoryImportRefused",
    "import_xauusd_history",
    "parse_utc_window",
]
