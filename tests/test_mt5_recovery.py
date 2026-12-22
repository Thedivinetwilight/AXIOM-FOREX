"""Focused MT5 recovery tests using only the injected FakeMT5 terminal."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from axiom_forex.brokers.mt5.adapter import make_mt5_adapter
from axiom_forex.brokers.mt5.orders import broker_comment
from axiom_forex.brokers.mt5.reconcile import reconcile_record
from axiom_forex.brokers.mt5.terminal import MT5Terminal
from axiom_forex.database.repository import ForexRepository
from axiom_forex.live.audit import InMemoryAuditLog
from tests.fake_mt5 import FakeMT5, make_history_deal, make_history_order
from tests.test_live_workstation import (
    ACCOUNT_LOGIN,
    SERVER,
    TERMINAL_PATH,
    TERMINAL_PID,
    ApprovedLifecycle,
    authorize_and_arm,
    approved_spec,
    make_stack,
    order_intent,
    select_and_attach,
    settings,
    start,
)

NOW = datetime(2026, 3, 1, 12, 0, 0, tzinfo=timezone.utc)
REQUEST_ID = "timeout-restart-request-with-a-long-opaque-id"
MAGIC = 26081001
SYMBOL = "EURUSD.pro"


def recovery_record(request_id: str = REQUEST_ID) -> dict[str, Any]:
    comment = broker_comment(request_id)
    return {
        "request_id": request_id,
        "state": "UNRESOLVED",
        "magic": MAGIC,
        "provider_symbol": SYMBOL,
        "side": "BUY",
        "volume": "0.01",
        "sent_at": NOW,
        "order_ticket": 0,
        "comment": comment,
        "broker_comment": comment,
    }


def terminal_for(fake: FakeMT5) -> MT5Terminal:
    # These recovery fixtures describe broker stamps explicitly as UTC unless a
    # test overrides one record to prove the fail-closed path. FakeMT5 itself
    # has no implicit UTC default.
    if not hasattr(fake, "timestamp_basis"):
        fake.timestamp_basis = "UTC"
    terminal = MT5Terminal(settings(), module=fake)
    # The reconciliation functions are read-only and deliberately do not require
    # a lifecycle transition; this is the same connected wrapper used by the adapter.
    terminal._connected = True
    return terminal


def deal_for(
    comment: str, *, volume: float = 0.01, order: int = 7001, time: datetime | None = None
) -> dict[str, Any]:
    return make_history_deal(
        ticket=8001 if order == 7001 else 8002,
        order=order,
        position_id=order,
        symbol=SYMBOL,
        side="BUY",
        entry=0,
        volume=volume,
        price=1.10020,
        magic=MAGIC,
        comment=comment,
        time=time or NOW,
    )


def test_exact_comment_recovers_a_timeout_fill() -> None:
    fake = FakeMT5(history_deals=[deal_for(broker_comment(REQUEST_ID))])
    result = reconcile_record(terminal_for(fake), recovery_record(), now=NOW + timedelta(seconds=5))
    assert result.state == "FILLED"
    assert result.resolved is True
    assert result.evidence == "deal_history"
    assert result.volume_matched == Decimal("0.01")
    assert result.resend_allowed is False


def test_different_comment_cannot_prove_request_was_not_placed() -> None:
    fake = FakeMT5(history_deals=[deal_for("broker-rewritten-comment")])
    result = reconcile_record(terminal_for(fake), recovery_record(), now=NOW + timedelta(seconds=5))
    assert result.state == "UNRESOLVED"
    assert result.resolved is False
    assert result.evidence == "history_comment_mismatch"


def test_overfilled_deal_history_is_not_resolved_as_filled() -> None:
    fake = FakeMT5(history_deals=[deal_for(broker_comment(REQUEST_ID), volume=0.02)])
    result = reconcile_record(terminal_for(fake), recovery_record(), now=NOW + timedelta(seconds=5))
    assert result.state == "UNRESOLVED"
    assert result.evidence == "recovery_volume_mismatch"


def test_filled_order_without_deal_volume_stays_unresolved() -> None:
    order = make_history_order(
        ticket=7001,
        symbol=SYMBOL,
        side="BUY",
        volume=0.01,
        state=4,
        magic=MAGIC,
        comment=broker_comment(REQUEST_ID),
        time=NOW,
    )
    fake = FakeMT5(history_orders=[order])
    result = reconcile_record(terminal_for(fake), recovery_record(), now=NOW + timedelta(seconds=5))
    assert result.state == "UNRESOLVED"
    assert result.evidence == "recovery_fill_volume_unavailable"


def test_ambiguous_exact_comment_history_stays_unresolved() -> None:
    fake = FakeMT5(
        history_deals=[
            deal_for(broker_comment(REQUEST_ID), order=7001),
            deal_for(broker_comment(REQUEST_ID), order=7002),
        ]
    )
    result = reconcile_record(terminal_for(fake), recovery_record(), now=NOW + timedelta(seconds=5))
    assert result.state == "UNRESOLVED"
    assert result.evidence == "ambiguous_deal_history"


def test_timeout_record_recovers_through_a_fresh_adapter_and_database(tmp_path: Path) -> None:
    database = tmp_path / "recovery.db"
    fake = FakeMT5(
        account_login=ACCOUNT_LOGIN,
        account_server=SERVER,
        terminal_path=TERMINAL_PATH,
        terminal_pid=TERMINAL_PID,
        timestamp_basis="UTC",  # explicit synthetic evidence
    )
    fake.symbols[SYMBOL]["time"] = int(datetime.now(timezone.utc).timestamp())
    first = make_stack(
        tmp_path,
        fake=fake,
        profile=settings(),
        repository=ForexRepository(str(database)),
    )
    second_repository: ForexRepository | None = None
    try:
        select_and_attach(first)
        authorize_and_arm(first)
        start(first)
        intent = order_intent(REQUEST_ID)

        def timeout_after_broker_fill(request: dict[str, Any]) -> None:
            assert request["comment"] == broker_comment(REQUEST_ID)
            fake.history_deals.append(
                deal_for(request["comment"], time=datetime.now(timezone.utc))
            )
            raise RuntimeError("simulated timeout after broker accepted the deal")

        fake.send_script = [timeout_after_broker_fill]
        decision = first.workflow.approve_intent(intent)
        receipt = first.workflow.submit_approved(decision, intent, spec=approved_spec())
        assert receipt.state == "UNRESOLVED"
        stored = first.repository.get_order(REQUEST_ID)
        assert stored is not None
        assert stored["state"] == "UNRESOLVED"
        assert stored["broker_comment"] == broker_comment(REQUEST_ID)
        assert first.adapter.unresolved_request_ids() == [REQUEST_ID]

        # Close the first SQLite connection, then attach a new adapter to the
        # same terminal and reopen the durable write-ahead record from disk.
        first.repository.close()
        terminal = first.app.wizard.session.market_data_source()
        assert terminal is not None
        second_repository = ForexRepository(str(database))
        second = make_mt5_adapter(
            settings=settings(),
            repository=second_repository,
            audit_log=InMemoryAuditLog(),
            lifecycle_lookup=lambda _strategy_id: ApprovedLifecycle(),
            terminal_factory=lambda: terminal,
            terminal_selection_factory=lambda: first.app.wizard.session.source.selection_binding(),
        )
        second.connect()
        recovered = second.account_orders()
        assert len(recovered) == 1
        assert recovered[0]["state"] == "FILLED"
        assert recovered[0]["recovery"]["evidence"] == "deal_history"
        assert second.unresolved_request_ids() == []
        assert len(fake.send_requests) == 1  # recovery never resubmits
    finally:
        if second_repository is not None:
            second_repository.close()
        first.repository.close()


def test_stored_comment_from_another_request_is_rejected() -> None:
    record = recovery_record()
    record["broker_comment"] = broker_comment("another-request")
    fake = FakeMT5(history_deals=[deal_for(record["broker_comment"])])
    result = reconcile_record(terminal_for(fake), record, now=NOW + timedelta(seconds=5))
    assert result.state == "UNRESOLVED"
    assert result.evidence == "request_comment_mismatch"


def test_long_legacy_prefix_without_ticket_is_not_exact_evidence() -> None:
    record = recovery_record()
    legacy_comment = REQUEST_ID[:31]
    record["comment"] = legacy_comment
    record.pop("broker_comment")
    fake = FakeMT5(history_deals=[deal_for(legacy_comment)])
    result = reconcile_record(terminal_for(fake), record, now=NOW + timedelta(seconds=5))
    assert result.state == "UNRESOLVED"
    assert result.evidence == "legacy_comment_ambiguous"


def test_short_legacy_id_can_recover_by_full_exact_comment() -> None:
    request_id = "short-legacy-id"
    record = recovery_record(request_id)
    record["comment"] = request_id
    record.pop("broker_comment")
    fake = FakeMT5(history_deals=[deal_for(request_id)])
    result = reconcile_record(terminal_for(fake), record, now=NOW + timedelta(seconds=5))
    assert result.state == "FILLED"
    assert result.resolved is True


def test_malformed_history_timestamp_keeps_recovery_unresolved() -> None:
    deal = deal_for(broker_comment(REQUEST_ID))
    deal["time"] = "not-a-timestamp"
    fake = FakeMT5(history_deals=[deal])
    result = reconcile_record(terminal_for(fake), recovery_record(), now=NOW + timedelta(seconds=5))
    assert result.state == "UNRESOLVED"
    assert result.evidence == "history_unavailable"
    assert result.detail == "mt5_deal_history_invalid"


def test_future_recovery_window_is_refused() -> None:
    record = recovery_record()
    record["sent_at"] = NOW + timedelta(days=1)
    result = reconcile_record(terminal_for(FakeMT5()), record, now=NOW)
    assert result.state == "UNRESOLVED"
    assert result.evidence == "history_unavailable"
    assert result.detail == "mt5_recovery_window_future"


def filled_order_for(comment: str) -> dict[str, Any]:
    return make_history_order(
        ticket=7001,
        symbol=SYMBOL,
        side="BUY",
        volume=0.01,
        state=4,  # FILLED
        magic=MAGIC,
        comment=comment,
        time=NOW,
        price_open=1.10020,
    )


def test_malformed_final_order_timestamp_does_not_resolve_fill() -> None:
    row = filled_order_for(broker_comment(REQUEST_ID))
    row["time_done"] = "not-a-time"
    fake = FakeMT5(history_orders=[row], history_deals=[deal_for(broker_comment(REQUEST_ID))])
    result = reconcile_record(terminal_for(fake), recovery_record(), now=NOW + timedelta(seconds=5))
    assert result.state == "UNRESOLVED"
    assert result.evidence == "history_unavailable"
    assert result.resend_allowed is False


def test_completion_timestamp_outside_window_is_refused() -> None:
    row = filled_order_for(broker_comment(REQUEST_ID))
    row["time_done"] = NOW - timedelta(hours=1)
    fake = FakeMT5(history_orders=[row])
    result = reconcile_record(terminal_for(fake), recovery_record(), now=NOW + timedelta(seconds=5))
    assert result.state == "UNRESOLVED"
    assert result.resend_allowed is False


def test_unrelated_history_deal_conflicts_with_unfilled_order() -> None:
    row = filled_order_for("another-request")
    row["state"] = 1  # PLACED, not filled
    row["volume_current"] = 0.01
    fake = FakeMT5(history_deals=[deal_for("another-request")], history_orders=[row])
    result = reconcile_record(terminal_for(fake), recovery_record(), now=NOW + timedelta(seconds=5))
    assert result.state == "UNRESOLVED"
    assert result.resend_allowed is False


def test_malformed_open_position_cannot_be_discarded_during_recovery() -> None:
    fake = FakeMT5(
        positions=[
            {
                "ticket": "not-a-ticket",
                "symbol": SYMBOL,
                "type": 0,
                "volume": 0.01,
                "price_open": 1.1,
                "magic": MAGIC,
                "comment": "",
            }
        ]
    )
    result = reconcile_record(terminal_for(fake), recovery_record(), now=NOW + timedelta(seconds=5))
    assert result.state == "UNRESOLVED"
    assert result.evidence in {"malformed_positions", "history_unavailable"}
    assert result.resend_allowed is False


def test_ticket_does_not_override_a_conflicting_broker_comment() -> None:
    record = recovery_record()
    record["order_ticket"] = 7001
    fake = FakeMT5(history_deals=[deal_for("broker-rewritten-comment", order=7001)])
    result = reconcile_record(terminal_for(fake), record, now=NOW + timedelta(seconds=5))
    assert result.state == "UNRESOLVED"
    assert result.resend_allowed is False


def test_legacy_prefix_with_ticket_still_requires_the_same_legacy_comment() -> None:
    record = recovery_record()
    legacy_comment = REQUEST_ID[:31]
    record["comment"] = legacy_comment
    record.pop("broker_comment")
    record["order_ticket"] = 7001
    fake = FakeMT5(history_deals=[deal_for(legacy_comment, order=7001)])
    result = reconcile_record(terminal_for(fake), record, now=NOW + timedelta(seconds=5))
    assert result.state == "FILLED"
    assert result.resolved is True


def test_malformed_numeric_history_field_is_a_typed_unresolved_result() -> None:
    deal = deal_for(broker_comment(REQUEST_ID))
    deal["ticket"] = "not-an-integer"
    result = reconcile_record(
        terminal_for(FakeMT5(history_deals=[deal])),
        recovery_record(),
        now=NOW + timedelta(seconds=5),
    )
    assert result.state == "UNRESOLVED"
    assert result.evidence == "history_unavailable"
    assert result.detail == "mt5_history_invalid"
    assert result.resend_allowed is False


def test_recovery_conflicting_deal_time_basis_stays_unresolved() -> None:
    deal = deal_for(broker_comment(REQUEST_ID))
    deal["time_basis"] = "SERVER_LOCAL"
    fake = FakeMT5(timestamp_basis="UTC", history_deals=[deal])
    result = reconcile_record(
        terminal_for(fake), recovery_record(), now=NOW + timedelta(seconds=5)
    )
    assert result.state == "UNRESOLVED"
    assert result.resolved is False
    assert result.resend_allowed is False
    assert result.evidence == "history_unavailable"
    assert result.detail == "mt5_deal_time_basis_unconfirmed"


@pytest.mark.parametrize("offset_seconds", [7200, 10800])
def test_unverified_shifted_history_cannot_resolve_restart_recovery(offset_seconds: int) -> None:
    deal = deal_for(broker_comment(REQUEST_ID))
    fake = FakeMT5(
        timestamp_basis=None,
        broker_offset_seconds=offset_seconds,
        history_deals=[deal],
    )
    # Do not promote the fake's missing response label to evidence here.
    terminal = MT5Terminal(settings(), module=fake)
    terminal._connected = True
    result = reconcile_record(
        terminal, recovery_record(), now=NOW + timedelta(seconds=5)
    )
    assert result.state == "UNRESOLVED"
    assert result.resolved is False
    assert result.resend_allowed is False
    assert result.detail in {
        "mt5_order_time_basis_unconfirmed",
        "mt5_deal_time_basis_unconfirmed",
    }
