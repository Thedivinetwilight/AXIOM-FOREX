"""Unit regressions for bounded MT5 order construction and exit prices."""

from decimal import Decimal

import pytest

from axiom_forex.brokers.mt5.orders import (
    broker_comment,
    build_market_request,
    protective_stop_price,
    take_profit_price,
)


def test_take_profit_and_stop_use_the_requested_side_and_whole_point_distance() -> None:
    target, problem = take_profit_price(
        side="BUY", reference=Decimal("2000.20"), point=Decimal("0.01"), digits=2, points=300
    )
    assert problem == ""
    assert target == Decimal("2003.20")
    target, problem = take_profit_price(
        side="SELL", reference=Decimal("2000.20"), point=Decimal("0.01"), digits=2, points=300
    )
    assert problem == ""
    assert target == Decimal("1997.20")
    stop, problem = protective_stop_price(
        side="BUY", reference=Decimal("2000.20"), point=Decimal("0.01"), digits=2, points=300
    )
    assert problem == ""
    assert stop == Decimal("1997.20")


def test_coarse_price_digits_cannot_round_target_onto_entry() -> None:
    target, problem = take_profit_price(
        side="BUY", reference=Decimal("1.10"), point=Decimal("0.00001"), digits=2, points=300
    )
    assert target is None
    assert problem == "mt5_take_profit_too_close"
    stop, problem = protective_stop_price(
        side="BUY", reference=Decimal("1.10"), point=Decimal("0.00001"), digits=2, points=300
    )
    assert stop is None
    assert problem in {"mt5_protective_stop_invalid_price", "mt5_protective_stop_too_close"}


def test_invalid_side_is_refused_instead_of_treated_as_sell() -> None:
    target, problem = take_profit_price(
        side="SIDEWAYS", reference=Decimal("1.10"), point=Decimal("0.00001"), digits=5, points=30
    )
    assert target is None
    assert problem == "mt5_take_profit_side_invalid"
    stop, problem = protective_stop_price(
        side="SIDEWAYS", reference=Decimal("1.10"), point=Decimal("0.00001"), digits=5, points=30
    )
    assert stop is None
    assert problem == "mt5_protective_stop_side_invalid"


def test_market_request_carries_target_and_rejects_oversized_comment() -> None:
    request = build_market_request(
        symbol="EURUSD.pro",
        side="BUY",
        volume=Decimal("0.01"),
        price=Decimal("1.10020"),
        deviation=10,
        magic=26081001,
        comment=broker_comment("request-with-target"),
        filling=0,
        stop_loss=Decimal("1.09000"),
        take_profit=Decimal("1.11000"),
    )
    assert request["tp"] == 1.11
    assert request["sl"] == 1.09
    with pytest.raises(ValueError):
        build_market_request(
            symbol="EURUSD.pro",
            side="BUY",
            volume=Decimal("0.01"),
            price=Decimal("1.10020"),
            deviation=10,
            magic=26081001,
            comment="x" * 32,
            filling=0,
        )


def test_long_ids_with_same_legacy_prefix_have_distinct_comments() -> None:
    first = "a" * 40
    second = "a" * 31 + "b"
    assert first[:31] == second[:31]
    assert broker_comment(first) != broker_comment(second)
    assert len(broker_comment(first)) == 31
