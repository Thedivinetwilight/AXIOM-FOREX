"""Clock evidence arithmetic; integration behavior is tested through MT5 paths."""
from datetime import datetime, timedelta, timezone

from axiom_forex.brokers.mt5.clock import (
    BrokerClock,
    OffsetMeasurement,
    STATE_MEASURED,
    STATE_UNMEASURED,
    evaluate_stamp,
    quote_age,
)

UTC = timezone.utc


def test_offsets_round_to_quarter_hour_and_require_small_residual():
    now = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    for hours in (0, 2, 3, -5):
        offset, residual, problem = evaluate_stamp(
            (now + timedelta(hours=hours, seconds=60)).timestamp(), now
        )
        assert offset == hours * 3600
        assert residual == 60
        assert problem == ""
    _, _, problem = evaluate_stamp((now + timedelta(hours=3, seconds=91)).timestamp(), now)
    assert problem == "residual_too_large"


def test_advancing_tick_without_independent_utc_crosscheck_is_not_measurement():
    now = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    clock = BrokerClock(now=lambda: now)
    status = clock.measure(lambda: (now.timestamp() + 2 * 3600, ""), symbol="XAUUSD", baseline=True)
    assert status.state == STATE_UNMEASURED
    assert status.reason == "offset_unmeasured"
    assert status.detail == "independent_utc_crosscheck_unavailable"


def test_matching_documented_utc_crosscheck_can_measure_offset_and_detect_change():
    now = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    pair = [now.timestamp() + 7200, now.timestamp()]
    clock = BrokerClock(now=lambda: now)
    status = clock.measure(
        symbol="XAUUSD",
        baseline=True,
        utc_crosscheck=lambda: (pair[0], pair[1], True),
    )
    assert status.state == STATE_MEASURED
    assert status.measurement.offset_seconds == 7200
    pair[0] += 3600
    status = clock.measure(
        symbol="XAUUSD", utc_crosscheck=lambda: (pair[0], pair[1], True)
    )
    assert status.state == "CHANGED"
    assert status.entry_blocker == "offset_changed"


def test_unmatched_or_stale_crosscheck_is_refused():
    now = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    clock = BrokerClock(now=lambda: now)
    unmatched = clock.measure(
        symbol="XAUUSD", utc_crosscheck=lambda: (now.timestamp() + 7200, now.timestamp(), False)
    )
    assert unmatched.state == STATE_UNMEASURED
    assert unmatched.detail == "utc_crosscheck_unmatched"
    stale = clock.measure(
        symbol="XAUUSD",
        utc_crosscheck=lambda: (
            now.timestamp() + 7200,
            (now - timedelta(minutes=5)).timestamp(),
            True,
        ),
    )
    assert stale.state == STATE_UNMEASURED
    assert stale.detail == "utc_crosscheck_stale"


def test_quote_age_and_conversion_primitives():
    now = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    assert quote_age(now, now + timedelta(seconds=20), 20) == 0
    assert quote_age(now, now - timedelta(seconds=20), 20) == 40
    measurement = OffsetMeasurement(10800, 0, now, "XAUUSD")
    assert measurement.to_utc((now + timedelta(hours=3)).timestamp()) == now
    assert measurement.to_broker(now).timestamp() == now.timestamp() + 10800
