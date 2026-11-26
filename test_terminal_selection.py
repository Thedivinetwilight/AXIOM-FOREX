"""Tests for the terminal-selection feature.

The official MetaTrader5 package keeps one process-wide connection, selected by
executable path.  AXIOM therefore discovers the running processes, lets the
operator choose one, and refuses any connection or order that would attach to
another process.
"""

from __future__ import annotations

import pytest

from axiom_forex.brokers.mt5.identity import account_fingerprint
from axiom_forex.brokers.mt5.terminals import (
    MT5TerminalChoiceRefused,
    TerminalCandidate,
    TerminalChoice,
    attach_path_problem,
    build_candidates,
    discover_running_terminals,
    discovery_report,
    normalise_terminal_path,
    resolve,
)
from axiom_forex.config.mt5 import MT5ExecutionMode, MT5Settings
from axiom_forex.workstation.session import MT5ObservationSource
from tests.fake_mt5 import FakeMT5


# ---------------------------------------------------------------------------
# discovery and candidate building
# ---------------------------------------------------------------------------


def test_normalise_terminal_path_is_case_insensitive():
    assert normalise_terminal_path("C:/Program Files/MT5/terminal64.exe") == (
        "c:/program files/mt5/terminal64.exe"
    )
    assert normalise_terminal_path("C:\\Program Files\\MT5\\terminal64.exe") == (
        "c:/program files/mt5/terminal64.exe"
    )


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


def test_build_candidates_groups_and_flags_ambiguity():
    running = (
        # distinct path
        type("RT", (), {"pid": 1, "executable_path": "C:/MT5/terminal64.exe", "path_key": "c:/mt5/terminal64.exe", "label": "MT5 1"})(),
        # duplicate path
        type("RT", (), {"pid": 2, "executable_path": "C:/Pepperstone/terminal64.exe", "path_key": "c:/pepperstone/terminal64.exe", "label": "MT5 2"})(),
        type("RT", (), {"pid": 3, "executable_path": "C:/Pepperstone/terminal64.exe", "path_key": "c:/pepperstone/terminal64.exe", "label": "MT5 3"})(),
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
    fake = FakeMT5()
    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    source = MT5ObservationSource(settings=settings, module=fake)
    # connect first
    source.connect()
    assert source.connected
    # selection is refused
    with pytest.raises(Exception) as exc:
        source.select_terminal("c:/mt5/terminal64.exe#1")
    assert "mt5_terminal_already_connected" in str(exc.value)
    source.disconnect()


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
    payload = source.terminals()
    ambiguous_key = payload["candidates"][0]["key"]
    with pytest.raises(Exception) as exc:
        source.select_terminal(ambiguous_key)
    assert exc.value.reason == "mt5_terminal_ambiguous"


def test_session_selection_reaches_adapter_binding():
    fake = FakeMT5()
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
    payload = source.terminals()
    choice_key = payload["candidates"][0]["key"]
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


def test_session_selection_clear_restores_configured():
    fake = FakeMT5()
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
    payload = source.terminals()
    choice_key = payload["candidates"][0]["key"]
    source.select_terminal(choice_key)
    assert source.selection_binding() is not None
    source.clear_terminal_choice()
    assert source.selection_binding() is None
    # connect still works with configured path
    source.connect()
    source.disconnect()


# ---------------------------------------------------------------------------
# adapter binding and order submission
# ---------------------------------------------------------------------------


def test_adapter_refuses_mismatched_terminal_on_connect():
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
    audit = InMemoryAuditLog()
    store = MT5PasswordStore(settings=settings, vault=None, audit_log=audit)

    # the session selected a different terminal (pid 102)
    selection_binding = {"executable_path": "C:/MT5/terminal64.exe", "pid": 102, "label": "MT5 102"}

    adapter = MT5TradingAdapter(
        settings=settings,
        password_store=store,
        repository=repo,
        audit_log=audit,
        module=fake,
        terminal_selection_factory=lambda: selection_binding,
    )
    # connect adopts the terminal, but the adapter refuses because pid/path mismatch
    with pytest.raises(Exception) as exc:
        adapter.connect()
    assert "mt5_terminal_path_mismatch" in str(exc.value)
    repo.close()


def test_adapter_refuses_mismatched_terminal_on_submit():
    from axiom_forex.brokers.mt5.adapter import MT5TradingAdapter, MT5PasswordStore
    from axiom_forex.database.repository import ForexRepository
    from app.audit.log import InMemoryAuditLog
    from app.execution.broker import TradingBlocked
    from app.risk.models import ApprovedOrderIntent
    from app.risk.pretrade import GateDecision, RejectionReason
    from app.universe.specs import CurrencyPairSpec, InstrumentStatus, QuantityUnit
    from axiom_forex.brokers.mt5 import MT5SubmitRefused
    from decimal import Decimal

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

    # selection binding matches initially
    selection_binding = {"executable_path": "C:/MT5/terminal64.exe", "pid": 101, "label": "MT5 101"}
    adapter = MT5TradingAdapter(
        settings=settings,
        password_store=store,
        repository=repo,
        audit_log=audit,
        module=fake,
        terminal_selection_factory=lambda: selection_binding,
    )
    adapter.connect()
    adapter.arm_trading(
        account_login=55500123, server="Broker-Demo", confirm="ENABLE LIVE TRADING 55500123"
    )
    # simulate the terminal reporting a different path after the connection (or
    # the selection binding changing underneath): the adapter must refuse.
    selection_binding["pid"] = 9999
    with pytest.raises(MT5SubmitRefused) as exc:
        # a dummy intent; the refusal happens before the order is built
        intent = ApprovedOrderIntent(
            strategy_id="trend",
            symbol_id="EUR/USD",
            quantity=Decimal("1"),
            side="BUY",
            limit_price=None,
            stop_price=None,
            expiration=None,
            account_login=55500123,
            server="Broker-Demo",
            risk_profile="standard",
            execution_mode="LIVE",
        )
        decision = GateDecision(allowed=True, code=RejectionReason.NONE, detail="")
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
        adapter.submit(decision, intent, spec=spec)
    assert exc.value.reason == "mt5_terminal_path_mismatch"
    repo.close()


# ---------------------------------------------------------------------------
# UI page rendering (in-place control)
# ---------------------------------------------------------------------------


def test_setup_page_renders_chooser_and_actions():
    from axiom_forex.workstation.app import WorkstationApp
    from axiom_forex.workstation.setup import SetupWizard
    from axiom_forex.workstation.probes import windows_report
    from axiom_forex.workstation.session import MT5ObservationSource

    fake = FakeMT5()
    settings = MT5Settings(
        terminal_path="C:/MT5/terminal64.exe",
        server="Broker-Demo",
        account_login=55500123,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )
    rows = [(101, "C:/MT5/terminal64.exe"), (102, "C:/Pepperstone/terminal64.exe")]
    source = MT5ObservationSource(settings=settings, module=fake, process_lister=lambda: rows)
    wizard = SetupWizard(environment=windows_report(settings), session=source)
    app = WorkstationApp(wizard=wizard, platform=None, settings=settings, mode_path=None)

    # the setup page renders the chooser
    ctx = app._context("setup", "Setup")
    page_html = app.page("/setup")[1]
    assert "Running MetaTrader 5 terminal" in page_html
    assert "MT5 101 — MetaTrader 5" in page_html
    assert "MT5 102 — Pepperstone MetaTrader 5" in page_html
    assert "more than one process shares" in page_html
    assert "select-terminal" in page_html
    assert "clear-terminal" not in page_html  # nothing selected yet

    # select the unambiguous terminal
    act = app.act
    status, location, message = act(app, "select-terminal", terminal_key=payload["candidates"][0]["key"])
    assert status == 303
    assert "Terminal selected" in message
    assert app.wizard.session.selected_terminal_key() == payload["candidates"][0]["key"]

    # now clear
    status, location, message = act(app, "clear-terminal")
    assert status == 303
    assert "Choice cleared" in message
    assert app.wizard.session.selected_terminal_key() == ""

    # ambiguous selection is refused
    ambiguous_key = payload["candidates"][1]["key"]
    status, location, message = act(app, "select-terminal", terminal_key=ambiguous_key)
    assert status == 409
    assert "mt5_terminal_ambiguous" in message
