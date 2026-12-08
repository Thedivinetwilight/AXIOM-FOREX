"""Tests for the terminal-selection feature.

The official MetaTrader5 package keeps one process-wide connection, selected by
executable path.  AXIOM therefore discovers the running processes, lets the
operator choose one, and refuses any connection or order that would attach to
another process.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from axiom_forex.brokers.mt5.terminals import (
    MT5TerminalChoiceRefused,
    RunningTerminal,
    TerminalCandidate,
    TerminalChoice,
    attach_path_problem,
    build_candidates,
    discover_running_terminals,
    normalise_terminal_path,
    resolve,
)
from axiom_forex.config.mt5 import MT5ExecutionMode, MT5Settings
from axiom_forex.workstation.session import MT5ObservationSource, ObservationSession
from tests.fake_mt5 import FakeMT5
from axiom_forex.brokers.mt5.terminal import MT5Error


# ---------------------------------------------------------------------------
# discovery and candidate building
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "spelling",
    (
        "C:/Program Files/MT5/terminal64.exe",
        r"c:\Program Files\MT5\terminal64.exe",
        r"C:\\Program Files\\MT5\\.\\terminal64.exe",
    ),
)
def test_normalise_terminal_path_is_windows_stable(spelling):
    """Windows executable keys never depend on the host running the tests."""

    assert normalise_terminal_path(spelling) == "c:/program files/mt5/terminal64.exe"


def test_windows_slash_and_backslash_spellings_group_one_terminal():
    candidates = build_candidates(
        (
            RunningTerminal(
                pid=101,
                executable_path=r"C:\MT5\terminal64.exe",
            ),
        ),
        configured_path="C:/MT5/terminal64.exe",
    )

    assert len(candidates) == 1
    assert candidates[0].path_key == "c:/mt5/terminal64.exe"
    assert candidates[0].selectable
    assert resolve(candidates, r"c:\mt5\terminal64.exe#101").pid == 101


def test_discover_running_terminals_filters_non_terminals():
    rows = [
        (1, "C:/Program Files/MetaTrader 5/terminal64.exe"),
        (2, "C:/Program Files/Chrome/chrome.exe"),
        (3, "C:/Program Files/Pepperstone MetaTrader 5/terminal64.exe"),
    ]
    found = discover_running_terminals(process_lister=lambda: rows)
    assert len(found) == 2
    assert found[0].pid == 1
    assert found[1].pid == 3


def test_unknown_process_path_is_visible_but_not_selectable():
    found = discover_running_terminals(
        process_lister=lambda: [(44, "terminal64.exe", False)],
        title_lookup=lambda _pid: "12345678 - Broker MetaTrader 5",
    )
    assert len(found) == 1
    assert "12345678" not in found[0].label
    assert "<redacted>" in found[0].label
    candidates = build_candidates(found)
    assert candidates[0].state == "path_unavailable"
    assert not candidates[0].selectable
    with pytest.raises(MT5TerminalChoiceRefused) as exc:
        resolve(candidates, candidates[0].key)
    assert exc.value.reason == "mt5_terminal_path_unavailable"


def test_build_candidates_groups_and_flags_ambiguity():
    running = (
        # distinct path
        RunningTerminal(pid=1, executable_path="C:/MT5/terminal64.exe"),
        # duplicate path, intentionally using the alternate Windows spelling
        RunningTerminal(pid=2, executable_path=r"C:\Pepperstone\terminal64.exe"),
        RunningTerminal(pid=3, executable_path="C:/Pepperstone/terminal64.exe"),
    )
    candidates = build_candidates(
        running, configured_path="C:/MT5/terminal64.exe"
    )
    assert len(candidates) == 2
    # MT5 (configured, unambiguous)
    assert candidates[0].path_key == "c:/mt5/terminal64.exe"
    assert candidates[0].state == "running"
    assert not candidates[0].ambiguous
    assert candidates[0].selectable
    # Pepperstone (ambiguous)
    assert candidates[1].path_key == "c:/pepperstone/terminal64.exe"
    assert candidates[1].state == "ambiguous"
    assert candidates[1].ambiguous
    assert not candidates[1].selectable


def test_terminal_selection_audit_views_never_include_local_paths():
    path = "C:/Private Broker/terminal64.exe"
    candidate = TerminalCandidate(
        executable_path=path,
        state="running",
        processes=(RunningTerminal(pid=71, executable_path=path),),
    )
    choice = TerminalChoice.from_candidate(candidate)

    candidate_view = candidate.audit_view()
    process_view = candidate.processes[0].audit_view()
    choice_view = choice.audit_view()
    for view in (candidate_view, process_view, choice_view):
        assert path not in repr(view)
        assert "c:/private broker" not in repr(view).lower()
    assert "key" not in candidate_view
    assert "executable_path" not in choice_view


def test_resolve_choice_refuses_ambiguity():
    candidates = (
        TerminalCandidate(executable_path="C:/MT5/terminal64.exe", state="running", processes=(
            type("RT", (), {"pid": 1, "executable_path": "C:/MT5/terminal64.exe", "path_key": "c:/mt5/terminal64.exe", "label": "MT5 1"})(),
        )),
        TerminalCandidate(executable_path="C:/Pepperstone/terminal64.exe", state="ambiguous", processes=(
            type("RT", (), {"pid": 2, "executable_path": "C:/Pepperstone/terminal64.exe", "path_key": "c:/pepperstone/terminal64.exe", "label": "MT5 2"})(),
            type("RT", (), {"pid": 3, "executable_path": "C:/Pepperstone/terminal64.exe", "path_key": "c:/pepperstone/terminal64.exe", "label": "MT5 3"})(),
        )),
    )
    # unambiguous resolves
    choice = resolve(candidates, candidates[0].key)
    assert isinstance(choice, TerminalChoice)
    assert choice.pid == 1
    # ambiguous refuses
    with pytest.raises(MT5TerminalChoiceRefused) as exc:
        resolve(candidates, candidates[1].key)
    assert exc.value.reason == "mt5_terminal_ambiguous"


def test_attach_path_problem_detects_mismatch():
    selection = TerminalChoice(
        configured_path="",
        executable_path="C:/MT5/terminal64.exe",
        pid=1,
        label="MT5 1",
    )
    # match
    class StatusMatch:
        path = "C:/MT5/terminal64.exe"
    assert attach_path_problem(selection, StatusMatch()) is None
    # mismatch
    class StatusMismatch:
        path = "C:/Pepperstone/terminal64.exe"
    problem = attach_path_problem(selection, StatusMismatch())
    assert problem is not None
    assert problem.reason == "mt5_terminal_path_mismatch"


# ---------------------------------------------------------------------------
# observation session integration
# ---------------------------------------------------------------------------


def test_session_selection_refuses_while_connected():
    fake = FakeMT5(terminal_path="C:/MT5/terminal64.exe", terminal_pid=101)
    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    source = MT5ObservationSource(
        settings=settings, module=fake, process_lister=lambda: [(101, "C:/MT5/terminal64.exe")]
    )
    # connect first
    source.connect()
    assert source.connected
    # selection is refused
    with pytest.raises(Exception) as exc:
        source.select_terminal("c:/mt5/terminal64.exe#1")
    assert "mt5_terminal_already_connected" in str(exc.value)
    with pytest.raises(Exception) as clear_exc:
        source.clear_terminal_choice()
    assert "mt5_terminal_already_connected" in str(clear_exc.value)
    source.disconnect()


def test_terminal_wrapper_refuses_absent_terminal_before_initialize():
    """The central wrapper protects callers outside the workstation too."""

    from axiom_forex.brokers.mt5.terminal import MT5Terminal, MT5TerminalUnavailable

    fake = FakeMT5(terminal_path="C:/MT5/terminal64.exe", terminal_pid=101)
    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    terminal = MT5Terminal(settings, module=fake, process_lister=lambda: [])

    with pytest.raises(MT5TerminalUnavailable) as exc:
        terminal.connect()

    assert exc.value.reason == "mt5_terminal_not_running"
    assert fake.initialize_calls == []


def test_session_refuses_absent_terminal_before_initialize():
    """The UI path also refuses before the official API can launch anything."""

    fake = FakeMT5(terminal_path="C:/MT5/terminal64.exe", terminal_pid=101)
    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    source = MT5ObservationSource(
        settings=settings, module=fake, process_lister=lambda: []
    )

    with pytest.raises(Exception) as exc:
        source.connect()

    assert getattr(exc.value, "reason", "") == "mt5_terminal_not_running"
    assert fake.initialize_calls == []


def test_session_refuses_pid_mismatch_after_connect():
    """A reported pid disagreement closes the session rather than trusting it."""

    fake = FakeMT5(terminal_path="C:/MT5/terminal64.exe", terminal_pid=102)
    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    source = MT5ObservationSource(
        settings=settings,
        module=fake,
        process_lister=lambda: [(101, "C:/MT5/terminal64.exe")],
    )

    with pytest.raises(Exception) as exc:
        source.connect()

    assert getattr(exc.value, "reason", "") == "mt5_terminal_pid_mismatch"
    assert len(fake.initialize_calls) == 1
    assert fake.shutdown_calls == 1
    assert not source.connected


def test_session_selection_refuses_ambiguity():
    fake = FakeMT5()
    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    # two processes share the configured path
    rows = [
        (101, "C:/MT5/terminal64.exe"),
        (102, "C:/MT5/terminal64.exe"),
    ]
    source = MT5ObservationSource(
        settings=settings, module=fake, process_lister=lambda: rows
    )
    source.terminals()
    ambiguous_key = source._candidates[0].key
    with pytest.raises(Exception) as exc:
        source.select_terminal(ambiguous_key)
    assert exc.value.reason == "mt5_terminal_ambiguous"


def test_session_selection_reaches_adapter_binding():
    fake = FakeMT5(terminal_path="C:/MT5/terminal64.exe", terminal_pid=101)
    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    rows = [(101, "C:/MT5/terminal64.exe")]
    source = MT5ObservationSource(
        settings=settings, module=fake, process_lister=lambda: rows
    )
    source.terminals()
    choice_key = source._candidates[0].key
    chosen = source.select_terminal(choice_key)
    assert chosen["pid"] == 101
    binding = source.selection_binding()
    assert binding["pid"] == 101
    assert binding["executable_path"] == "C:/MT5/terminal64.exe"
    # connect uses the selection
    source.connect()
    assert source.selected_terminal_running()
    assert source.selected_terminal_key() == choice_key
    source.disconnect()


def test_adapter_fails_closed_when_selected_process_evidence_is_unreadable():
    """A process-table exception cannot degrade into unbound terminal adoption."""

    from app.audit.log import InMemoryAuditLog
    from axiom_forex.brokers.mt5.adapter import MT5PasswordStore, MT5TradingAdapter
    from axiom_forex.brokers.mt5.terminal import MT5Error, MT5Terminal
    from axiom_forex.database.repository import ForexRepository

    fake = FakeMT5(terminal_path="C:/MT5/terminal64.exe", terminal_pid=101)
    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    shared = MT5Terminal(settings, module=fake)
    shared.connect()
    repository = ForexRepository(":memory:")
    adapter = MT5TradingAdapter(
        settings=settings,
        password_store=MT5PasswordStore(settings=settings, vault=None),
        repository=repository,
        audit_log=InMemoryAuditLog(),
        module=fake,
        terminal_factory=lambda: shared,
        terminal_selection_factory=lambda: (_ for _ in ()).throw(RuntimeError("probe")),
    )
    try:
        with pytest.raises(MT5Error) as excinfo:
            adapter.connect()
        assert getattr(excinfo.value, "reason", "") == "mt5_terminal_probe_failed"
        assert adapter.connected is False
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        shared.disconnect()
        repository.close()


def test_selected_session_and_live_adapter_share_one_terminal():
    """The selected observation terminal is the adapter's only execution route."""

    from app.audit.log import InMemoryAuditLog
    from axiom_forex.brokers.mt5.adapter import MT5PasswordStore, MT5TradingAdapter
    from axiom_forex.database.repository import ForexRepository

    configured_path = "C:/MT5/terminal64.exe"
    selected_path = "C:/Pepperstone/terminal64.exe"
    fake = FakeMT5(terminal_path=selected_path, terminal_pid=202)
    settings = MT5Settings(
        terminal_path=configured_path,
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    source = MT5ObservationSource(
        settings=settings,
        module=fake,
        process_lister=lambda: [(101, configured_path), (202, selected_path)],
    )
    source.terminals()
    alternate = next(
        item.key for item in source._candidates if item.executable_path == selected_path
    )
    source.select_terminal(alternate)
    source.connect()

    repo = ForexRepository(":memory:")
    adapter = MT5TradingAdapter(
        settings=settings,
        password_store=MT5PasswordStore(settings=settings, vault=None),
        repository=repo,
        audit_log=InMemoryAuditLog(),
        module=fake,
        terminal_factory=lambda: source.terminal,
        terminal_selection_factory=source.selection_binding,
    )
    adapter.connect()

    assert fake.initialize_calls == [(selected_path, {"timeout": settings.timeout_ms})]
    assert adapter.terminal is source.terminal
    selection_view = adapter.status()["terminal_selection"]
    assert selection_view["pid"] == 202
    assert selection_view["label"] == "MT5 202 — Pepperstone MetaTrader 5"
    assert selected_path not in str(selection_view)

    adapter.disconnect()
    repo.close()


def test_selected_terminal_account_mismatch_is_not_adopted_or_claimed():
    """Choosing a process never bypasses the configured account identity."""

    configured_path = "C:/MT5/terminal64.exe"
    selected_path = "C:/Other Broker/terminal64.exe"
    fake = FakeMT5(
        account_login=44556677,
        account_server="Other-Broker",
        terminal_path=selected_path,
        terminal_pid=202,
    )
    settings = MT5Settings(
        terminal_path=configured_path,
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    source = MT5ObservationSource(
        settings=settings,
        module=fake,
        process_lister=lambda: [(101, configured_path), (202, selected_path)],
    )
    source.terminals()
    selected_key = next(
        item.key for item in source._candidates if item.executable_path == selected_path
    )
    source.select_terminal(selected_key)

    with pytest.raises(Exception) as exc:
        source.connect()

    assert getattr(exc.value, "reason", "") == "mt5_account_mismatch"
    assert str(settings.account_login) not in getattr(exc.value, "detail", "")
    assert str(fake.account_login) not in getattr(exc.value, "detail", "")
    assert fake.initialize_calls == [(selected_path, {"timeout": settings.timeout_ms})]
    assert fake.shutdown_calls == 1
    assert fake.login_calls == []
    assert fake.send_requests == []
    assert source.terminal is None
    assert source.snapshot() == {"connected": False}


def test_session_selection_clear_restores_configured():
    fake = FakeMT5(terminal_path="C:/MT5/terminal64.exe", terminal_pid=101)
    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    rows = [(101, "C:/MT5/terminal64.exe")]
    source = MT5ObservationSource(
        settings=settings, module=fake, process_lister=lambda: rows
    )
    source.terminals()
    choice_key = source._candidates[0].key
    source.select_terminal(choice_key)
    assert source.selection_binding() is not None
    source.clear_terminal_choice()
    assert source.selection_binding() is None
    # connect still works with configured path
    source.connect()
    source.disconnect()


def test_selection_binding_reports_lost_process_without_mutating_choice():
    fake = FakeMT5(terminal_path="C:/MT5/terminal64.exe", terminal_pid=101)
    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    rows = [(101, "C:/MT5/terminal64.exe")]
    source = MT5ObservationSource(
        settings=settings, module=fake, process_lister=lambda: rows
    )
    source.terminals()
    choice_key = source._candidates[0].key
    source.select_terminal(choice_key)
    assert source.selection_binding() is not None
    rows.clear()

    binding = source.selection_binding()

    assert source.selected_terminal_key() == choice_key
    assert binding is not None
    assert binding["pid"] == 101
    assert binding["problem"] == "mt5_terminal_not_running"


# ---------------------------------------------------------------------------
# adapter binding and order submission
# ---------------------------------------------------------------------------


def test_adapter_refuses_mismatched_terminal_on_connect():
    from axiom_forex.brokers.mt5.adapter import MT5TradingAdapter, MT5PasswordStore
    from axiom_forex.brokers.mt5.terminal import MT5Error, MT5Terminal
    from axiom_forex.database.repository import ForexRepository
    from app.audit.log import InMemoryAuditLog

    fake = FakeMT5(terminal_path="C:/MT5/terminal64.exe", terminal_pid=101)
    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    repo = ForexRepository(":memory:")
    audit = InMemoryAuditLog()
    store = MT5PasswordStore(settings=settings, vault=None, audit_log=audit)

    # The session selected a different terminal (pid 102).  The adapter must
    # reject the actual read-only terminal it was asked to share.
    shared_terminal = MT5Terminal(settings, module=fake)
    shared_terminal.connect()
    selection_binding = {"executable_path": "C:/MT5/terminal64.exe", "pid": 102, "label": "MT5 102"}

    adapter = MT5TradingAdapter(
        settings=settings,
        password_store=store,
        repository=repo,
        audit_log=audit,
        module=fake,
        # The live adapter must adopt the exact read-only session the observation
        # source opened; otherwise it would create a new API connection.
        terminal_factory=lambda: shared_terminal,
        terminal_selection_factory=lambda: selection_binding,
    )
    # connect adopts the terminal, but the adapter refuses because pid/path mismatch
    # Note: adapter.connect() calls _adoptable_terminal() which checks _selection_problem
    # and raises MT5SubmitRefused.
    with pytest.raises(MT5Error) as exc:
        adapter.connect()
    assert "mt5_terminal_pid_mismatch" in str(exc.value)
    shared_terminal.disconnect()
    repo.close()


def test_adapter_does_not_fallback_to_a_new_terminal_for_a_selection():
    from axiom_forex.brokers.mt5.adapter import MT5TradingAdapter, MT5PasswordStore
    from axiom_forex.database.repository import ForexRepository
    from app.audit.log import InMemoryAuditLog

    fake = FakeMT5(terminal_path="C:/MT5/terminal64.exe", terminal_pid=101)
    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    repo = ForexRepository(":memory:")
    adapter = MT5TradingAdapter(
        settings=settings,
        password_store=MT5PasswordStore(settings=settings, vault=None),
        repository=repo,
        audit_log=InMemoryAuditLog(),
        module=fake,
        terminal_selection_factory=lambda: {
            "executable_path": "C:/MT5/terminal64.exe",
            "pid": 101,
            "label": "MT5 101",
        },
    )

    with pytest.raises(MT5Error) as exc:
        adapter.connect()

    assert exc.value.reason == "mt5_selected_terminal_not_connected"
    assert fake.initialize_calls == []
    repo.close()


def test_adapter_reports_changed_server_but_never_adopts_it_for_execution():
    """A same-login server change is still a different account identity."""

    from app.audit.log import InMemoryAuditLog
    from axiom_forex.brokers.mt5.adapter import MT5PasswordStore, MT5TradingAdapter
    from axiom_forex.database.repository import ForexRepository

    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    fake = FakeMT5(
        terminal_path=settings.terminal_path,
        terminal_pid=101,
        account_login=settings.account_login,
        account_server=settings.server,
    )
    source = MT5ObservationSource(
        settings=settings,
        module=fake,
        process_lister=lambda: [(101, settings.terminal_path)],
    )
    source.connect()
    repo = ForexRepository(":memory:")
    adapter = MT5TradingAdapter(
        settings=settings,
        password_store=MT5PasswordStore(settings=settings, vault=None),
        repository=repo,
        audit_log=InMemoryAuditLog(),
        module=fake,
        terminal_factory=lambda: source.terminal,
        terminal_selection_factory=source.selection_binding,
    )
    adapter.connect()
    adapter.arm_trading(confirm="ENABLE LIVE TRADING")
    assert adapter.armed

    # Model the operator changing the account in the terminal itself.  AXIOM
    # reads the new identity but cannot route an order to it or re-arm it.
    fake.account_server = "Broker-Other"
    reported = adapter.refresh_account()

    assert reported["server"] == "Broker-Other"
    assert adapter.armed is False
    assert adapter.status()["switch_identity_verified"] is False
    assert adapter.status()["execution_authorised"] is False
    with pytest.raises(MT5Error) as exc:
        adapter.arm_trading(confirm="ENABLE LIVE TRADING")
    assert exc.value.reason == "mt5_switched_identity_unverified"
    assert fake.login_calls == []
    assert fake.send_requests == []

    adapter.disconnect()
    repo.close()


def test_account_refresh_refuses_lost_selected_process_binding():
    """Account readback cannot silently continue after the selected path is ambiguous."""

    from app.audit.log import InMemoryAuditLog
    from axiom_forex.brokers.mt5.adapter import MT5PasswordStore, MT5TradingAdapter
    from axiom_forex.database.repository import ForexRepository

    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    rows = [(101, settings.terminal_path)]
    fake = FakeMT5(
        terminal_path=settings.terminal_path,
        terminal_pid=101,
        account_login=settings.account_login,
        account_server=settings.server,
    )
    source = MT5ObservationSource(
        settings=settings,
        module=fake,
        process_lister=lambda: rows,
    )
    source.terminals()
    source.select_terminal(source._candidates[0].key)
    source.connect()
    repo = ForexRepository(":memory:")
    adapter = MT5TradingAdapter(
        settings=settings,
        password_store=MT5PasswordStore(settings=settings, vault=None),
        repository=repo,
        audit_log=InMemoryAuditLog(),
        module=fake,
        terminal_factory=lambda: source.terminal,
        terminal_selection_factory=source.selection_binding,
    )
    try:
        adapter.connect()
        adapter.arm_trading(confirm="ENABLE LIVE TRADING")
        rows.append((202, settings.terminal_path))

        with pytest.raises(MT5Error) as exc:
            adapter.refresh_account()

        assert exc.value.reason == "mt5_terminal_ambiguous"
        # The old local arm remains visible for audit, but it is never reported
        # as executable while the selected process cannot be proven.
        status = adapter.status()
        assert status["armed"] is True
        assert status["armed_account_matches_current"] is False
        assert status["execution_authorised"] is False
        assert status["terminal_selection_problem"]["reason"] == "mt5_terminal_ambiguous"
        assert fake.login_calls == []
        assert fake.send_requests == []
    finally:
        adapter.disconnect()
        repo.close()


def test_adapter_refuses_new_same_path_process_before_submit():
    from axiom_forex.brokers.mt5.adapter import MT5TradingAdapter, MT5PasswordStore
    from axiom_forex.database.repository import ForexRepository
    from app.audit.log import InMemoryAuditLog
    from app.risk.pretrade import GateDecision, RejectionReason
    from app.universe.specs import CurrencyPairSpec, InstrumentStatus, QuantityUnit
    from axiom_forex.brokers.mt5.terminal import MT5Error
    from app.risk.models import ApprovedOrderIntent, OrderSide
    from app.risk.pretrade import RiskCalculation
    from app.risk.calculations import CostEstimate

    # Intent stub matching ApprovedOrderIntent signature
    intent = ApprovedOrderIntent(
        request_id="req-1",
        pair="EUR/USD",
        side=OrderSide.BUY,
        quantity=Decimal("1.0"),
        quantity_unit="LOTS",
        base_units=Decimal("100000"),
        executable_price=Decimal("1.1000"),
        quote_currency="USD",
        account_currency="USD",
        evaluated_at=datetime.now(),
        strategy_id="strat-1",
        spec_version="spec-mt5-v1",
        calendar_signature="sig",
        cost_model_version="v1",
        rollover_schedule_version="v1",
        risk_limits_version="v1",
        risk_calculation=RiskCalculation(
            side_sign=1,
            base_units=Decimal("100000"),
            executable_price=Decimal("1.1000"),
            notional_quote=Decimal("110000"),
            quote_to_account_rate=Decimal("1"),
            base_to_account_rate=Decimal("1"),
            notional_account=Decimal("110000"),
            pip_value_account=Decimal("10"),
            required_margin_account=Decimal("1000"),
            projected_gross_exposure_account=Decimal("110000"),
            projected_equity_account=Decimal("100000"),
            effective_leverage=Decimal("1"),
            projected_currency_exposures_account={"USD": Decimal("110000")},
            max_abs_currency_exposure_account=Decimal("110000"),
            correlation_group="EUR",
            projected_correlation_group_exposure_account=Decimal("110000"),
            estimated_costs=CostEstimate(
                commission_account=Decimal("0"),
                slippage_account=Decimal("0"),
                financing_account=Decimal("0"),
                total_account=Decimal("0"),
            ),
            exposure_reducing=False,
            close_position_id=None,
            closed_base_units=Decimal("0"),
            margin_released_account=Decimal("0"),
        ),
        close_position_id=None,
        closed_base_units=Decimal("0"),
        exposure_reducing=False,
    )

    fake = FakeMT5(terminal_path="C:/MT5/terminal64.exe", terminal_pid=101)
    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    repo = ForexRepository(":memory:")
    audit = InMemoryAuditLog()
    store = MT5PasswordStore(settings=settings, vault=None, audit_log=audit)

    # The adapter adopts the same connected read-only terminal as the
    # observation session; a selected terminal is never opened a second time.
    # The mutable process listing also models a second copy of the executable
    # appearing after Connect, which makes the official path-only API unsafe.
    rows = [(101, "C:/MT5/terminal64.exe")]
    source = MT5ObservationSource(
        settings=settings, module=fake, process_lister=lambda: rows
    )
    source.terminals()
    source.select_terminal(source._candidates[0].key)
    source.connect()
    adapter = MT5TradingAdapter(
        settings=settings,
        password_store=store,
        repository=repo,
        audit_log=audit,
        module=fake,
        terminal_factory=lambda: source.terminal,
        terminal_selection_factory=source.selection_binding,
    )
    adapter.connect()
    adapter.arm_trading(
        account_login=55500123, server="Broker-Demo", confirm="ENABLE LIVE TRADING 55500123"
    )
    # A same-path second process is not PID-targetable by MetaTrader5.  Submit
    # must stop before an order check or order_send can reach either process.
    rows.append((102, "C:/MT5/terminal64.exe"))
    decision = GateDecision(
        allowed=True,
        code=RejectionReason.ALLOWED,
        reason="",
        details={},
        audit_event={},
        order_intent=intent,
        risk_calculation=intent.risk_calculation,
        calendar_state=None,
        freshness=None,
        quote_rate=None,
        base_rate=None,
    )
    spec = CurrencyPairSpec(
        pair="EUR/USD",
        pip_size=Decimal("0.0001"),
        price_tick_size=Decimal("0.00001"),
        quote_precision=5,
        contract_size=Decimal("100000"),
        min_quantity=Decimal("0.01"),
        quantity_step=Decimal("0.01"),
        max_quantity=Decimal("100"),
        quantity_unit=QuantityUnit.LOTS,
        margin_multiplier=Decimal("1"),
        correlation_group="EUR",
        trading_calendar_id="CAL-MT5",
        trading_calendar_version="cal-1",
        status=InstrumentStatus.ACTIVE,
        spec_version="spec-mt5-v1",
        source="TEST_BROKER_CATALOG",
        provider_aliases={"mt5": "EURUSD.pro"},
    )
    with pytest.raises(MT5Error) as exc:
        adapter.submit(decision, intent, spec=spec)
    assert "mt5_terminal_ambiguous" in str(exc.value)
    assert fake.check_requests == []
    assert fake.send_requests == []
    source.disconnect()
    repo.close()


# ---------------------------------------------------------------------------
# UI page rendering (in-place control)
# ---------------------------------------------------------------------------


def test_setup_page_renders_chooser_and_actions():
    from axiom_forex.workstation.app import WorkstationApp
    from axiom_forex.workstation.setup import SetupWizard
    from axiom_forex.workstation.probes import EnvironmentReport, PackageCheck
    from axiom_forex.workstation.session import MT5ObservationSource, ObservationSession

    fake = FakeMT5()
    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    rows = [
        (101, "C:/MT5/terminal64.exe"),
        (102, "C:/Pepperstone/terminal64.exe"),
        # Same executable path must render but remain non-selectable.
        (103, "C:/Ambiguous/terminal64.exe"),
        (104, "C:/Ambiguous/terminal64.exe"),
    ]
    source = MT5ObservationSource(settings=settings, module=fake, process_lister=lambda: rows)
    session = ObservationSession(source=source)
    wizard = SetupWizard(environment=EnvironmentReport(
        os_name="Windows",
        os_version="10.0",
        is_windows=True,
        python_version="3.11.0",
        python_ok=True,
        packages=(PackageCheck(name="MetaTrader5", purpose="mt5", required=True, installed=True, version="5.0"),),
        terminal_candidates=(),
        settings_present=True,
        settings_error="",
        settings_server="",
        settings_login_present=False,
        settings_path="",
        settings_has_secret=False,
        checked_at=datetime.now(),
        zone_database_ok=True,
    ), session=session)
    app = WorkstationApp(wizard=wizard, platform=None, settings=settings, mode_path=None)

    # the setup page renders the chooser
    page_html = app.page("/setup")[1]
    assert "Running MetaTrader 5 terminal" in page_html
    assert "MT5 101 — MT5 MetaTrader 5" in page_html
    assert "MT5 102 — Pepperstone MetaTrader 5" in page_html
    assert "more than one process shares" in page_html
    assert "select-terminal" in page_html
    assert "clear-terminal" not in page_html  # nothing selected yet
    assert "Switch to configured account" not in page_html
    assert "switch_confirmation" not in page_html
    assert "mt5_password" not in page_html

    # The retired route cannot fall back to a terminal login or expose a
    # credential/account-switch surface.
    status, _location, message = app.act(
        "switch-configured-account",
        {
            "nonce": [app.nonce],
            "switch_confirmation": ["SWITCH TO CONFIGURED MT5 ACCOUNT"],
        },
    )
    assert status == 409
    assert "inside metatrader 5" in message.lower()
    assert fake.login_calls == []

    payload = source.terminals()
    browser_choices = app.terminal_choice_view()["candidates"]
    # The browser receives opaque selection tokens; the source retains private
    # pid/path keys for its process-binding proof.
    selected_token = browser_choices[0]["key"]
    selected_key = source._candidates[0].key
    status, location, message = app.act(
        "select-terminal", {"nonce": [app.nonce], "terminal_key": [selected_token]}
    )
    assert status == 303
    assert "Terminal selected" in message
    assert app.wizard.session.source.selected_terminal_key() == selected_key

    # now clear
    status, location, message = app.act("clear-terminal", {"nonce": [app.nonce]})
    assert status == 303
    assert "Choice cleared" in message
    assert app.wizard.session.source.selected_terminal_key() == ""

    # ambiguous selection is refused
    ambiguous_token = next(item["key"] for item in browser_choices if item["ambiguous"])
    status, location, message = app.act(
        "select-terminal", {"nonce": [app.nonce], "terminal_key": [ambiguous_token]}
    )
    assert status == 409
    assert "mt5_terminal_ambiguous" in message
