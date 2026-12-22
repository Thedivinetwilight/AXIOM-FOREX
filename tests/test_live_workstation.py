"""Focused safety tests for the remaining attach-only LIVE workstation.

Every terminal interaction in this module uses ``FakeMT5``.  The tests exercise
the same selected-process Setup path and workflow path used by the product, then
inspect the fake's call history to prove that attaching, authorizing, and arming
cannot submit a broker request.
"""

from __future__ import annotations

import http.client
import inspect
import json
import sqlite3
import threading
from dataclasses import dataclass, replace
from types import SimpleNamespace
from datetime import datetime, timezone
from decimal import Decimal
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest

from axiom_forex import cli
from axiom_forex.brokers.mt5 import MT5SubmitRefused, make_mt5_adapter
from axiom_forex.brokers.mt5.adapter import PROFILE_AUTHORITY_EPOCH_ID
from axiom_forex.brokers.mt5.terminal import MT5Terminal
from axiom_forex.config.mt5 import MT5ExecutionMode, MT5Settings, MT5SettingsFileError, load_settings_file
from axiom_forex.database.repository import ForexRepository
from axiom_forex.execution.mode_router import LiveRouteRefused
from axiom_forex.live import CurrencyPairSpec, LiveExecutionWorkflow, LiveOrderIntent
from axiom_forex.live.approval import LiveApprovalDecision
from axiom_forex.live.audit import InMemoryAuditLog, sanitize_audit_value
from axiom_forex.workstation.app import GET_ROUTES, POST_ACTIONS, WorkstationApp, csp_header, make_server
from axiom_forex.workstation.launch import _build_live_workflow
from axiom_forex.workstation.probes import probe_environment
from axiom_forex.workstation.session import locked_session, session_from_settings
from axiom_forex.workstation.setup import SetupWizard
from tests.fake_mt5 import FakeMT5, make_position


TERMINAL_PATH = "C:/Terminal/terminal64.exe"
TERMINAL_PID = 4200
ACCOUNT_LOGIN = 55500123
SERVER = "Broker-Demo"
PHRASE = "ENABLE LIVE TRADING"


class ApprovedLifecycle:
    stage = "APPROVED"

    def approve_active(self) -> bool:
        return True


@dataclass
class FakeExecutionSession:
    running: bool = False
    starts: int = 0
    stops: int = 0

    def start(self) -> dict[str, bool]:
        self.starts += 1
        self.running = True
        return {"started": True}

    def stop(self) -> None:
        self.stops += 1
        self.running = False

    def view(self) -> dict[str, Any]:
        return {"running": self.running, "starts": self.starts, "stops": self.stops}


@dataclass
class NeverRunningExecutionSession:
    """A malformed injected worker that acknowledges Start without a live fact."""

    starts: int = 0
    stops: int = 0

    def start(self) -> dict[str, bool]:
        self.starts += 1
        return {"started": True}

    def stop(self) -> None:
        self.stops += 1

    def view(self) -> dict[str, Any]:
        return {"running": False, "starts": self.starts, "stops": self.stops}


@dataclass
class Stack:
    app: WorkstationApp
    adapter: Any
    audit: InMemoryAuditLog
    fake: FakeMT5
    repository: ForexRepository
    worker: FakeExecutionSession
    processes: list[tuple[int, str]]

    @property
    def workflow(self) -> LiveExecutionWorkflow:
        assert isinstance(self.app.live, LiveExecutionWorkflow)
        return self.app.live

    def close(self) -> None:
        self.repository.close()


def settings(*, account_login: int = ACCOUNT_LOGIN, server: str = SERVER) -> MT5Settings:
    return MT5Settings(
        terminal_path=TERMINAL_PATH,
        server=server,
        account_login=account_login,
        mode=MT5ExecutionMode.TRADING_ENABLED,
        symbol_suffix=".pro",
        protective_stops={"EUR/USD": "30 points"},
        max_quote_age_seconds="5",
        max_price_drift_points=20,
    )


def approved_spec() -> CurrencyPairSpec:
    return CurrencyPairSpec(
        pair="EUR/USD",
        pip_size=Decimal("0.0001"),
        price_tick_size=Decimal("0.00001"),
        quote_precision=5,
        contract_size=Decimal("100000"),
        min_quantity=Decimal("0.01"),
        quantity_step=Decimal("0.01"),
        max_quantity=Decimal("100"),
        quantity_unit="LOTS",
        margin_multiplier=Decimal("1"),
        correlation_group="FX_MAJOR",
        trading_calendar_id="broker-calendar",
        trading_calendar_version="1",
        status="ACTIVE",
        spec_version="reviewed-v1",
        source="operator-reviewed",
        provider_aliases={"mt5": "EURUSD.pro"},
    )


def order_intent(request_id: str = "live-request-1") -> LiveOrderIntent:
    return LiveOrderIntent(
        request_id=request_id,
        pair="EUR/USD",
        side="BUY",
        quantity=Decimal("0.01"),
        executable_price=Decimal("1.10020"),
        account_currency="USD",
        evaluated_at=datetime.now(timezone.utc),
        strategy_id="approved-injected-strategy",
        spec_version="reviewed-v1",
    )


def environment(profile: MT5Settings | None) -> Any:
    return probe_environment(
        settings=profile,
        settings_path=None,
        system="Windows",
        release="test",
        python=(3, 11, 0),
        finder=lambda _name: object(),
        version_of=lambda _name: "test",
        exists=lambda candidate: str(candidate) == TERMINAL_PATH,
        which=lambda _name: None,
        extra_candidates=(TERMINAL_PATH,),
    )


def make_stack(
    tmp_path: Path,
    *,
    fake: FakeMT5 | None = None,
    profile: MT5Settings | None = None,
    repository: ForexRepository | None = None,
) -> Stack:
    if fake is None:
        fake = FakeMT5(
            account_login=ACCOUNT_LOGIN,
            account_server=SERVER,
            terminal_path=TERMINAL_PATH,
            terminal_pid=TERMINAL_PID,
            timestamp_basis="UTC",  # explicit synthetic evidence for this test stack
        )
        # Generic adapter tests must not rely on an old fixture timestamp when
        # the production freshness gate is mandatory.
        fake.symbols["EURUSD.pro"]["time"] = int(datetime.now(timezone.utc).timestamp())
    processes = [(TERMINAL_PID, TERMINAL_PATH)]

    def process_lister() -> tuple[tuple[int, str], ...]:
        return tuple(processes)

    profile = profile or settings()
    observation = session_from_settings(
        profile,
        module=fake,
        process_lister=process_lister,
        title_lookup=lambda _pid: "MT5 terminal",
    )
    audit = InMemoryAuditLog()
    app = WorkstationApp(
        wizard=SetupWizard(environment=environment(profile), session=observation),
        settings=profile,
        settings_path=tmp_path / "mt5_settings.local.json",
        mt5_module=fake,
        terminal_process_lister=process_lister,
        terminal_title_lookup=lambda _pid: "MT5 terminal",
        audit_sink=audit,
    )
    repository = repository or ForexRepository(":memory:")
    adapter = make_mt5_adapter(
        settings=profile,
        repository=repository,
        audit_log=audit,
        lifecycle_lookup=lambda strategy_id: ApprovedLifecycle()
        if strategy_id == "approved-injected-strategy"
        else None,
        terminal_factory=lambda: app.wizard.session.market_data_source(),
        terminal_selection_factory=lambda: app.wizard.session.source.selection_binding(),
    )
    worker = FakeExecutionSession()
    app.live = LiveExecutionWorkflow(
        adapter=adapter,
        mode=app.mode,
        session_factory=lambda: worker,
        audit_log=audit,
    )
    return Stack(app, adapter, audit, fake, repository, worker, processes)


def form(app: WorkstationApp, **values: str) -> dict[str, list[str]]:
    return {"nonce": [app.nonce], **{key: [value] for key, value in values.items()}}


def select_and_attach(stack: Stack) -> None:
    app = stack.app
    choices = app.terminal_choice_view()
    candidates = list(choices["candidates"])
    assert len(candidates) == 1
    token = str(candidates[0]["key"])
    status, _, _ = app.act("select-terminal", form(app, terminal_key=token))
    assert status == HTTPStatus.SEE_OTHER
    status, _, _ = app.act("connect", form(app, setup_intent="attach"))
    assert status == HTTPStatus.SEE_OTHER
    assert app.mt5_setup_view()["confirmation_required"] is True
    status, _, _ = app.act(
        "connect", form(app, setup_intent="confirm", attach_confirmation="1")
    )
    assert status == HTTPStatus.SEE_OTHER
    assert app.wizard.session.connected is True
    assert stack.workflow.view()["connected"] is True


def authorize_and_arm(stack: Stack) -> str:
    app = stack.app
    fingerprint = stack.workflow.account_fingerprint()
    assert fingerprint
    status, _, _ = app.act(
        "authorize-live",
        form(app, confirmation=PHRASE, account_confirmation=fingerprint),
    )
    assert status == HTTPStatus.SEE_OTHER
    status, _, _ = app.act(
        "arm-live",
        form(
            app,
            confirmation=PHRASE,
            account_confirmation=fingerprint,
            reviewed="yes",
        ),
    )
    assert status == HTTPStatus.SEE_OTHER
    return fingerprint


def start(stack: Stack) -> None:
    status, _, _ = stack.app.act("start-live", form(stack.app))
    assert status == HTTPStatus.SEE_OTHER
    assert stack.worker.running is True
    assert stack.adapter.execution_active is True


@pytest.fixture
def stack(tmp_path: Path):
    result = make_stack(tmp_path)
    try:
        yield result
    finally:
        result.close()


def test_cli_forwards_only_the_live_workstation_launch_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[str] = []

    def fake_launch(arguments: list[str]) -> int:
        captured[:] = arguments
        return 7

    monkeypatch.setattr("axiom_forex.workstation.launch.main", fake_launch)
    assert cli.main(["workstation", "--", "--no-browser"]) == 7
    assert captured == ["--no-browser"]
    assert cli.main(["workstation", "--no-browser"]) == 7
    assert captured == ["--no-browser"]
    assert "simulate" not in cli.build_parser().format_help().lower()


def test_review_hook_failure_keeps_observation_attach_but_blocks_live(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_review() -> None:
        raise RuntimeError("metadata review failed")

    monkeypatch.setattr(stack.worker, "refresh_broker_review", fail_review, raising=False)
    stack.workflow.session = stack.worker
    select_and_attach(stack)
    view = stack.workflow.view()
    assert view["connected"] is True
    assert "execution_session_broker_review_failed" in {
        item["reason"] for item in view["blockers"]
    }
    assert stack.fake.send_requests == []


def test_mt5_boundary_has_no_password_or_account_switch_api() -> None:
    assert "password" not in inspect.signature(MT5Terminal.connect).parameters
    assert not hasattr(MT5Terminal, "connect_for_explicit_account_switch")
    assert not hasattr(MT5Terminal, "login")


def test_adapter_refuses_path_only_attachment_without_selected_observation(tmp_path: Path) -> None:
    fake = FakeMT5(
        account_login=ACCOUNT_LOGIN,
        account_server=SERVER,
        terminal_path=TERMINAL_PATH,
        terminal_pid=TERMINAL_PID,
    )
    repository = ForexRepository(":memory:")
    adapter = make_mt5_adapter(
        settings=settings(),
        repository=repository,
        audit_log=InMemoryAuditLog(),
        lifecycle_lookup=lambda _strategy_id: ApprovedLifecycle(),
    )
    try:
        with pytest.raises(MT5SubmitRefused) as refused:
            adapter.connect()
        assert refused.value.reason == "mt5_selected_terminal_required"
        assert fake.initialize_calls == []
        assert fake.login_calls == []
        assert fake.check_requests == []
        assert fake.send_requests == []
    finally:
        repository.close()


def test_workstation_transport_is_loopback_only_and_non_framable(stack: Stack) -> None:
    assert "frame-ancestors 'none'" in csp_header()
    with pytest.raises(ValueError, match="remote_bind_refused"):
        make_server(stack.app, host="0.0.0.0")


def test_only_live_routes_and_actions_remain_and_all_pages_render(stack: Stack) -> None:
    assert set(GET_ROUTES) == {"/", "/setup", "/live", "/strategy", "/history", "/activity"}
    assert set(POST_ACTIONS) == {
        "select-terminal",
        "clear-terminal",
        "connect",
        "disconnect",
        "save-strategy",
        "import-history",
        "authorize-live",
        "revoke-live",
        "arm-live",
        "start-live",
        "stop-live",
        "emergency-stop",
    }
    for route in GET_ROUTES:
        status, html = stack.app.page(route)
        assert status == HTTPStatus.OK
        assert "AXIOM" in html
    for removed in ("/paper", "/runner", "/command-center", "/autopilot", "/simulate"):
        assert stack.app.page(removed)[0] == HTTPStatus.NOT_FOUND
    for removed in ("paper-start", "simulate", "runner-start", "submit-order"):
        assert stack.app.act(removed, form(stack.app))[0] == HTTPStatus.NOT_FOUND


def test_setup_attachment_is_selected_process_only_and_sends_nothing(stack: Stack) -> None:
    select_and_attach(stack)
    assert stack.fake.login_calls == []
    assert stack.fake.send_requests == []
    assert stack.fake.check_requests == []
    assert stack.adapter.armed is False
    assert stack.adapter.execution_active is False
    assert stack.worker.starts == 0
    assert len(stack.fake.initialize_calls) >= 2


def test_connect_without_a_selected_terminal_refuses_before_mt5_initialize(stack: Stack) -> None:
    status, _, message = stack.app.act("connect", form(stack.app, setup_intent="attach"))
    assert status == HTTPStatus.CONFLICT
    assert "selected" in message.lower()
    assert stack.fake.initialize_calls == []
    assert stack.fake.login_calls == []
    assert stack.fake.send_requests == []


def test_observation_session_requires_selected_pid_before_initialize(stack: Stack) -> None:
    view = stack.app.wizard.session.connect()
    assert view["connected"] is False
    assert view["error"]["reason"] == "mt5_terminal_selection_required"
    assert "detail" not in view["error"]
    assert stack.fake.initialize_calls == []
    assert stack.fake.login_calls == []
    assert stack.fake.send_requests == []


def test_clear_selection_is_explicit_and_cannot_connect_or_trade(stack: Stack) -> None:
    token = stack.app.terminal_choice_view()["candidates"][0]["key"]
    assert stack.app.act("select-terminal", form(stack.app, terminal_key=str(token)))[0] == HTTPStatus.SEE_OTHER
    assert stack.app.act("clear-terminal", form(stack.app))[0] == HTTPStatus.SEE_OTHER
    assert not stack.app.terminal_choice_view()["selected_key"]
    assert stack.fake.initialize_calls == []
    assert stack.fake.login_calls == []
    assert stack.fake.send_requests == []


def test_setup_rejects_browser_credentials_and_never_calls_login(stack: Stack) -> None:
    status, _, message = stack.app.act(
        "connect",
        {"nonce": [stack.app.nonce], "password": ["not-a-real-secret"]},
    )
    assert status == HTTPStatus.BAD_REQUEST
    assert "never accepts" in message.lower()
    assert stack.fake.login_calls == []
    assert stack.fake.send_requests == []


def test_saved_profile_mismatch_requires_a_change_inside_mt5(tmp_path: Path) -> None:
    fake = FakeMT5(
        account_login=99900123,
        account_server="Different-Server",
        terminal_path=TERMINAL_PATH,
        terminal_pid=TERMINAL_PID,
    )
    stack = make_stack(tmp_path, fake=fake)
    try:
        token = stack.app.terminal_choice_view()["candidates"][0]["key"]
        assert stack.app.act("select-terminal", form(stack.app, terminal_key=str(token)))[0] == HTTPStatus.SEE_OTHER
        status, _, message = stack.app.act("connect", form(stack.app, setup_intent="attach"))
        assert status == HTTPStatus.CONFLICT
        assert "inside metatrader 5" in message.lower()
        assert stack.app.wizard.session.connected is False
        assert stack.fake.login_calls == []
        assert stack.fake.send_requests == []
    finally:
        stack.close()


def test_authorization_and_arming_do_not_open_the_execution_gate(stack: Stack) -> None:
    select_and_attach(stack)
    intent = order_intent()
    before = stack.workflow.approve_intent(intent)
    assert before.allowed is False
    assert before.reason == "live_authorization_required"

    fingerprint = authorize_and_arm(stack)
    after_arm = stack.workflow.approve_intent(intent)
    assert after_arm.allowed is False
    assert after_arm.reason == "live_execution_not_started"
    assert stack.workflow.authorized is True
    assert stack.adapter.armed is True
    assert stack.adapter.execution_active is False
    assert stack.fake.send_requests == []
    assert stack.fake.check_requests == []
    assert stack.fake.login_calls == []
    assert fingerprint == stack.workflow.account_fingerprint()
    # Protection amendments are broker mutations too; arming alone cannot route
    # one to MT5 before the separately explicit Start transition.
    with pytest.raises(LiveRouteRefused) as protection:
        stack.workflow.amend_protection()
    assert protection.value.reason == "live_execution_not_started"
    assert stack.fake.send_requests == []


def test_no_direct_adapter_submit_can_bypass_authorization_or_start(stack: Stack) -> None:
    select_and_attach(stack)
    intent = order_intent()
    allowed_looking = LiveApprovalDecision(True, "forged", intent, "fake-fingerprint")
    with pytest.raises(MT5SubmitRefused) as refused:
        stack.adapter.submit(allowed_looking, intent, spec=approved_spec())
    assert refused.value.reason == "mt5_execution_not_started"
    assert stack.fake.send_requests == []

    authorize_and_arm(stack)
    with pytest.raises(MT5SubmitRefused) as refused:
        stack.adapter.submit(allowed_looking, intent, spec=approved_spec())
    assert refused.value.reason == "mt5_execution_not_started"
    assert stack.fake.send_requests == []


def test_start_is_the_only_transition_that_permits_routed_order_submission(stack: Stack) -> None:
    select_and_attach(stack)
    authorize_and_arm(stack)
    intent = order_intent()
    start(stack)

    decision = stack.workflow.approve_intent(intent)
    assert decision.allowed is True
    # Even after Start, the adapter only accepts the workflow-owned router.
    with pytest.raises(MT5SubmitRefused) as refused:
        stack.adapter.submit(decision, intent, spec=approved_spec())
    assert refused.value.reason == "mt5_execution_route_required"
    assert stack.fake.send_requests == []

    receipt = stack.workflow.submit_approved(decision, intent, spec=approved_spec())
    assert receipt.state == "FILLED"
    assert receipt.live is True
    assert receipt.account_fingerprint == stack.workflow.account_fingerprint()
    assert len(stack.fake.send_requests) == 1
    assert len(stack.fake.check_requests) == 1
    assert stack.fake.login_calls == []


def test_start_requires_an_injected_execution_session_and_never_invents_one(stack: Stack) -> None:
    select_and_attach(stack)
    authorize_and_arm(stack)
    stack.workflow.session_factory = None

    status, _, message = stack.app.act("start-live", form(stack.app))
    assert status == HTTPStatus.CONFLICT
    assert "no approved live execution session" in message.lower()
    assert stack.adapter.execution_active is False
    assert stack.fake.check_requests == []
    assert stack.fake.send_requests == []


def test_start_closes_authority_when_worker_never_reports_running(stack: Stack) -> None:
    select_and_attach(stack)
    authorize_and_arm(stack)
    malformed = NeverRunningExecutionSession()
    stack.workflow.session_factory = lambda: malformed

    status, _, message = stack.app.act("start-live", form(stack.app))
    assert status == HTTPStatus.CONFLICT
    assert "did not report a running state" in message.lower()
    assert malformed.starts == 1
    assert stack.adapter.execution_active is False
    assert stack.fake.check_requests == []
    assert stack.fake.send_requests == []


def test_stopped_worker_cannot_retain_the_router_capability(stack: Stack) -> None:
    select_and_attach(stack)
    authorize_and_arm(stack)
    start(stack)
    intent = order_intent()
    decision = stack.workflow.approve_intent(intent)
    assert decision.allowed is True

    # A worker that stops independently loses the dispatch path immediately;
    # no stale route reference can turn a past Start click into a send.
    stack.worker.stop()
    refused = stack.workflow.approve_intent(intent)
    assert refused.allowed is False
    assert refused.reason == "live_execution_session_not_running"
    with pytest.raises(LiveRouteRefused) as error:
        stack.workflow.submit_approved(decision, intent, spec=approved_spec())
    assert error.value.reason == "live_execution_session_not_running"
    with pytest.raises(LiveRouteRefused) as error:
        assert stack.workflow.router is not None
        stack.workflow.router.route_live(decision, intent, spec=approved_spec())
    assert error.value.reason == "live_execution_session_not_running"
    assert stack.fake.check_requests == []
    assert stack.fake.send_requests == []


def test_stop_revoke_and_disconnect_each_remove_broker_authority(stack: Stack) -> None:
    select_and_attach(stack)
    authorize_and_arm(stack)
    start(stack)

    status, _, _ = stack.app.act("stop-live", form(stack.app))
    assert status == HTTPStatus.SEE_OTHER
    assert stack.adapter.armed is False
    assert stack.adapter.execution_active is False
    assert stack.workflow.authorized is False
    assert stack.worker.running is False
    assert stack.fake.send_requests == []

    # A fresh authorization can be explicitly revoked, which also disarms.
    fingerprint = stack.workflow.account_fingerprint()
    assert stack.app.act(
        "authorize-live", form(stack.app, confirmation=PHRASE, account_confirmation=fingerprint)
    )[0] == HTTPStatus.SEE_OTHER
    assert stack.app.act("revoke-live", form(stack.app))[0] == HTTPStatus.SEE_OTHER
    assert stack.workflow.authorized is False
    assert stack.adapter.armed is False
    assert stack.adapter.execution_active is False

    status, _, _ = stack.app.act("disconnect", form(stack.app))
    assert status == HTTPStatus.SEE_OTHER
    assert stack.app.wizard.session.connected is False
    assert stack.adapter.connected is False
    assert stack.fake.send_requests == []


def test_pid_binding_drift_refuses_before_order_check_or_send(stack: Stack) -> None:
    select_and_attach(stack)
    authorize_and_arm(stack)
    start(stack)
    # A second process at the selected path makes the official path-only API
    # ambiguous. AXIOM must not guess which terminal would receive an order.
    stack.processes.append((4201, TERMINAL_PATH))
    decision = stack.workflow.approve_intent(order_intent())
    assert decision.allowed is True
    with pytest.raises(MT5SubmitRefused) as refused:
        stack.workflow.submit_approved(decision, decision.order_intent, spec=approved_spec())
    assert refused.value.reason == "mt5_terminal_ambiguous"
    assert stack.fake.check_requests == []
    assert stack.fake.send_requests == []


def test_selected_pid_replacement_refuses_before_order_check_or_send(stack: Stack) -> None:
    select_and_attach(stack)
    authorize_and_arm(stack)
    start(stack)
    # Same executable path is not enough: a replacement PID is a different
    # terminal process and must be selected/attached again explicitly.
    stack.processes[:] = [(4201, TERMINAL_PATH)]
    intent = order_intent()
    decision = stack.workflow.approve_intent(intent)
    assert decision.allowed is True
    with pytest.raises(MT5SubmitRefused) as refused:
        stack.workflow.submit_approved(decision, intent, spec=approved_spec())
    assert refused.value.reason == "mt5_terminal_not_running"
    assert stack.fake.check_requests == []
    assert stack.fake.send_requests == []


def test_account_drift_disarms_and_refuses_before_broker_send(stack: Stack) -> None:
    select_and_attach(stack)
    authorize_and_arm(stack)
    start(stack)
    stack.fake.account_login = 77700123
    intent = order_intent()
    decision = stack.workflow.approve_intent(intent)
    assert decision.allowed is True
    with pytest.raises(MT5SubmitRefused) as refused:
        stack.workflow.submit_approved(decision, intent, spec=approved_spec())
    assert refused.value.reason == "mt5_account_changed_since_confirmation"
    assert stack.adapter.armed is False
    assert stack.adapter.execution_active is False
    assert stack.fake.check_requests == []
    assert stack.fake.send_requests == []


def test_profile_invalidation_is_durable_and_disarms_before_replacement(stack: Stack) -> None:
    select_and_attach(stack)
    authorize_and_arm(stack)
    assert stack.workflow.invalidate_for_profile_replacement() is True
    assert stack.adapter.armed is False
    assert stack.adapter.execution_active is False
    assert stack.adapter.connected is False
    epoch = stack.repository.get_snapshot(PROFILE_AUTHORITY_EPOCH_ID)
    assert epoch is not None
    assert epoch["snapshot_id"] == PROFILE_AUTHORITY_EPOCH_ID
    assert stack.fake.send_requests == []


class RefusingProfileRetirement:
    profile_retirement_reason = "mt5_profile_authority_epoch_write_unavailable"

    def view(self) -> dict[str, Any]:
        return {"armed": False, "running": False, "next_signal_sends_real_order": False}

    def invalidate_for_profile_replacement(self) -> bool:
        return False


def test_profile_write_is_refused_when_authority_invalidation_fails(tmp_path: Path) -> None:
    fake = FakeMT5(terminal_path=TERMINAL_PATH, terminal_pid=TERMINAL_PID)
    processes = [(TERMINAL_PID, TERMINAL_PATH)]

    def process_lister() -> tuple[tuple[int, str], ...]:
        return tuple(processes)

    path = tmp_path / "mt5_settings.local.json"
    app = WorkstationApp(
        wizard=SetupWizard(environment=environment(None), session=locked_session()),
        settings=None,
        settings_path=path,
        mt5_module=fake,
        terminal_process_lister=process_lister,
        terminal_title_lookup=lambda _pid: "MT5 terminal",
        live=RefusingProfileRetirement(),
    )
    token = app.terminal_choice_view()["candidates"][0]["key"]
    assert app.act("select-terminal", form(app, terminal_key=str(token)))[0] == HTTPStatus.SEE_OTHER
    assert app.act("connect", form(app, setup_intent="attach"))[0] == HTTPStatus.SEE_OTHER
    status, _, message = app.act(
        "connect", form(app, setup_intent="confirm", attach_confirmation="1")
    )
    assert status == HTTPStatus.CONFLICT
    assert "could not be retired safely" in message
    assert path.exists() is False
    assert fake.login_calls == []
    assert fake.send_requests == []


def test_profile_rebuild_replaces_live_wiring_and_settings_authority(stack: Stack, tmp_path: Path) -> None:
    select_and_attach(stack)
    old_live = stack.app.live
    replacement = settings(account_login=ACCOUNT_LOGIN + 1, server="Replacement-Server")
    stack.app.settings_reason = "mt5_settings_invalid"
    stack.app.setup_runtime_rebuilder = lambda profile: setattr(
        stack.app, "live", _build_live_workflow(stack.app, profile, tmp_path / "mt5_settings.local.json")
    )

    stack.app.setup_runtime_rebuilder(replacement)
    stack.app.settings = replacement
    stack.app.settings_reason = ""

    assert stack.app.live is not old_live
    assert stack.app.settings is replacement
    assert stack.app.settings_reason == ""
    assert stack.app.live is not None
    assert stack.app.live.adapter.settings is replacement
    assert stack.app.live.adapter.connected is False
    assert stack.fake.login_calls == []
    assert stack.fake.send_requests == []


def test_opening_an_existing_database_is_additive_and_preserves_legacy_rows(tmp_path: Path) -> None:
    path = tmp_path / "operator-owned.sqlite3"
    legacy = sqlite3.connect(path)
    try:
        legacy.execute("CREATE TABLE legacy_journal (entry_id INTEGER PRIMARY KEY, note TEXT NOT NULL)")
        legacy.execute("INSERT INTO legacy_journal(entry_id, note) VALUES (1, 'operator record')")
        legacy.execute("CREATE TABLE schema_meta (version INTEGER NOT NULL)")
        legacy.execute("INSERT INTO schema_meta(version) VALUES (2)")
        legacy.execute("CREATE TABLE audit_events (id INTEGER PRIMARY KEY, event_type TEXT, payload TEXT, recorded_at TEXT)")
        legacy.execute("CREATE TABLE snapshots (snapshot_id TEXT PRIMARY KEY, kind TEXT, payload TEXT, recorded_at TEXT)")
        legacy.commit()
    finally:
        legacy.close()

    repository = ForexRepository(str(path))
    try:
        assert repository.schema_version == 3
        assert repository.connection.execute("SELECT note FROM legacy_journal WHERE entry_id = 1").fetchone()[0] == "operator record"
        assert repository.connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'live_orders'").fetchone() is not None
        assert repository.health()["database_path"] == "<local-database-file>"
    finally:
        repository.close()

    reopened = sqlite3.connect(path)
    try:
        assert reopened.execute("SELECT note FROM legacy_journal WHERE entry_id = 1").fetchone()[0] == "operator record"
        assert reopened.execute("SELECT version FROM schema_meta").fetchone()[0] == 3
    finally:
        reopened.close()


def test_settings_with_secret_is_refused_without_mutating_the_user_document(tmp_path: Path) -> None:
    path = tmp_path / "mt5_settings.local.json"
    original = {
        "terminal_path": TERMINAL_PATH,
        "server": SERVER,
        "account_login": ACCOUNT_LOGIN,
        "password": "do-not-read",
    }
    path.write_text(json.dumps(original), encoding="utf-8")
    with pytest.raises(MT5SettingsFileError) as refused:
        load_settings_file(path)
    assert refused.value.reason == "mt5_settings_file_contains_secret"
    assert json.loads(path.read_text(encoding="utf-8")) == original


def test_browser_views_and_audit_records_do_not_leak_raw_paths_or_full_accounts(stack: Stack) -> None:
    select_and_attach(stack)
    for route in GET_ROUTES:
        html = stack.app.page(route)[1]
        assert TERMINAL_PATH not in html
        assert str(ACCOUNT_LOGIN) not in html
    event = sanitize_audit_value(
        {
            "terminal_path": TERMINAL_PATH,
            "account_login": ACCOUNT_LOGIN,
            "password": "unsafe",
            "exception": "C:/secret/trace.txt account 55500123",
        }
    )
    assert event["terminal_path"] == "<local-path>"
    assert event["account_login"] == "••••0123"
    assert event["password"] == "[REDACTED]"
    assert TERMINAL_PATH not in event["exception"]
    assert str(ACCOUNT_LOGIN) not in event["exception"]


def test_removed_product_terms_do_not_exist_in_runtime_source() -> None:
    root = Path(__file__).resolve().parents[1]
    runtime = root / "axiom_forex"
    forbidden = ("paper", "--simulate", "simulated")
    for source in runtime.rglob("*.py"):
        text = source.read_text(encoding="utf-8").lower()
        assert not any(term in text for term in forbidden), source


def test_real_and_unconfirmed_accounts_are_refused(tmp_path: Path) -> None:
    for trade_mode, expected in (
        (2, "real_account_forbidden"),
        (99, "account_mode_not_confirmed_demo"),
        (None, "account_mode_not_confirmed_demo"),
        (True, "account_mode_not_confirmed_demo"),
        (False, "account_mode_not_confirmed_demo"),
        (0.0, "account_mode_not_confirmed_demo"),
        (0.5, "account_mode_not_confirmed_demo"),
        ("not-a-mode", "account_mode_not_confirmed_demo"),
    ):
        fake = FakeMT5(
            account_login=ACCOUNT_LOGIN,
            account_server=SERVER,
            terminal_path=TERMINAL_PATH,
            terminal_pid=TERMINAL_PID,
            trade_mode=trade_mode,
        )
        stack = make_stack(tmp_path, fake=fake)
        try:
            select_and_attach(stack)
            terms = stack.adapter.validate_account_terms()
            assert terms["valid"] is False
            assert expected in terms["problems"]
            assert fake.send_requests == []
        finally:
            stack.close()


def test_integer_string_account_enums_are_explicitly_parsed(tmp_path: Path) -> None:
    fake = FakeMT5(
        account_login=ACCOUNT_LOGIN,
        account_server=SERVER,
        terminal_path=TERMINAL_PATH,
        terminal_pid=TERMINAL_PID,
        trade_mode="0",
        margin_mode="2",
    )
    stack = make_stack(tmp_path, fake=fake)
    try:
        select_and_attach(stack)
        status = stack.adapter._status
        assert status is not None
        assert status.trade_mode == 0
        assert status.account_mode == "DEMO"
        assert status.account_mode_confirmed is True
        assert status.margin_mode == 2
        assert stack.adapter.account_is_demo is True
        assert fake.send_requests == []
    finally:
        stack.close()


def test_null_margin_mode_is_not_retail_netting(tmp_path: Path) -> None:
    fake = FakeMT5(
        account_login=ACCOUNT_LOGIN,
        account_server=SERVER,
        terminal_path=TERMINAL_PATH,
        terminal_pid=TERMINAL_PID,
        margin_mode=None,
    )
    stack = make_stack(tmp_path, fake=fake)
    try:
        select_and_attach(stack)
        status = stack.adapter._status
        assert status is not None
        assert status.margin_mode == -1
        assert status.margin_mode_name == "UNKNOWN_-1"
        assert fake.send_requests == []
    finally:
        stack.close()


def test_missing_account_trade_mode_is_unconfirmed_and_blocks_demo_gate(tmp_path: Path) -> None:
    fake = FakeMT5(
        account_login=ACCOUNT_LOGIN,
        account_server=SERVER,
        terminal_path=TERMINAL_PATH,
        terminal_pid=TERMINAL_PID,
    )
    original = fake.account_info

    def without_trade_mode() -> SimpleNamespace:
        values = dict(vars(original()))
        values.pop("trade_mode")
        return SimpleNamespace(**values)

    fake.account_info = without_trade_mode
    stack = make_stack(tmp_path, fake=fake)
    try:
        select_and_attach(stack)
        status = stack.adapter._status
        assert status is not None
        assert status.trade_mode == -1
        assert status.account_mode == "UNCONFIRMED"
        assert status.account_mode_confirmed is False
        assert stack.adapter.account_is_demo is False
        terms = stack.adapter.validate_account_terms()
        assert terms["valid"] is False
        assert "account_mode_not_confirmed_demo" in terms["problems"]
        assert "demo_account_required" in {item.reason for item in stack.workflow.readiness()}
        assert fake.send_requests == []
    finally:
        stack.close()


def test_workstation_rejects_non_loopback_host_before_routing(stack: Stack) -> None:
    httpd = make_server(stack.app, host="127.0.0.1", port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=2)
        connection.request("GET", "/", headers={"Host": "attacker.invalid"})
        response = connection.getresponse()
        body = response.read().decode()
        assert response.status == 403
        assert "Host" in body
        connection.close()

        connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=2)
        connection.request("GET", "/", headers={"Host": f"127.0.0.1:{httpd.server_port}"})
        response = connection.getresponse()
        response.read()
        assert response.status == 200
        connection.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def test_guarded_protection_and_close_routes_use_start_gate(stack: Stack) -> None:
    select_and_attach(stack)
    authorize_and_arm(stack)
    start(stack)
    position = make_position(
        ticket=7001,
        symbol="EURUSD.pro",
        side="BUY",
        volume=0.01,
        price_open=1.1,
        price_current=1.1,
        magic=settings().magic,
        sl=1.09,
        tp=None,
    )
    stack.fake.positions = [position]
    result = stack.workflow.amend_protection(
        request_id="test-protection-1",
        ticket=7001,
        symbol="EURUSD.pro",
        spec=approved_spec(),
        strategy_id="approved-injected-strategy",
        stop_price=Decimal("1.095"),
        target_price=Decimal("1.11"),
        expected_position={
            "ticket": "7001",
            "symbol": "EURUSD.pro",
            "side": "BUY",
            "volume": "0.01",
            "entry_price": "1.10",
            "stop_price": "1.09",
            "target_price": "",
            "magic": str(settings().magic),
        },
    )
    assert result["state"] == "CONFIRMED", result
    assert result["verified"] is True
    assert stack.fake.positions[0]["sl"] == pytest.approx(1.095)
    assert stack.fake.positions[0]["tp"] == pytest.approx(1.11)
    intent = LiveOrderIntent(
        request_id="test-close-1",
        pair="EUR/USD",
        side="SELL",
        quantity=Decimal("0.01"),
        executable_price=Decimal("1.10000"),
        account_currency="USD",
        evaluated_at=datetime.now(timezone.utc),
        strategy_id="approved-injected-strategy",
        spec_version="reviewed-v1",
        close_position_id="7001",
    )
    decision = stack.workflow.approve_intent(intent)
    assert decision.allowed is True, decision
    receipt = stack.workflow.submit_approved(decision, intent, spec=approved_spec())
    assert receipt.state == "FILLED"
    assert stack.fake.send_requests[-1]["position"] == 7001


def test_quote_age_blank_is_refused_on_generic_order_route(stack: Stack) -> None:
    profile = replace(stack.adapter.settings, max_quote_age_seconds="")
    stack.adapter.settings = profile
    select_and_attach(stack)
    authorize_and_arm(stack)
    start(stack)
    intent = LiveOrderIntent(
        request_id="test-stale-quote-1",
        pair="EUR/USD",
        side="BUY",
        quantity=Decimal("0.01"),
        executable_price=Decimal("1.10000"),
        account_currency="USD",
        evaluated_at=datetime.now(timezone.utc),
        strategy_id="approved-injected-strategy",
        spec_version="reviewed-v1",
    )
    decision = stack.workflow.approve_intent(intent)
    with pytest.raises(MT5SubmitRefused) as refused:
        stack.workflow.submit_approved(decision, intent, spec=approved_spec())
    assert refused.value.reason == "mt5_quote_age_required"
    assert stack.fake.send_requests == []


@pytest.mark.parametrize("limit", [Decimal("NaN"), Decimal("Infinity"), Decimal("-1")])
def test_non_finite_or_negative_caller_quote_age_is_refused(stack: Stack, limit: Decimal) -> None:
    select_and_attach(stack)
    authorize_and_arm(stack)
    start(stack)
    intent = order_intent("test-invalid-quote-age")
    decision = stack.workflow.approve_intent(intent)
    with pytest.raises(MT5SubmitRefused) as refused:
        stack.adapter.submit(
            decision,
            intent,
            spec=approved_spec(),
            route=stack.workflow.router,
            max_quote_age_seconds=limit,
        )
    assert refused.value.reason == "mt5_quote_age_invalid"
    assert stack.fake.send_requests == []


@pytest.mark.parametrize(
    "bad_id",
    ["has whitespace", "C:/terminal/request", "https://example.invalid/request", "55500123", "line\nbreak"],
)
def test_unsafe_request_ids_are_rejected_before_approval(stack: Stack, bad_id: str) -> None:
    intent = order_intent(bad_id)
    validation = intent.validate()
    assert validation.valid is False
    assert "invalid_request_id" in validation.errors
    decision = stack.workflow.approve_intent(intent)
    assert decision.allowed is False
    assert decision.reason == "live_intent_invalid"
    assert stack.fake.send_requests == []


def test_starter_close_cannot_bypass_missing_exit_policy(stack: Stack) -> None:
    select_and_attach(stack)
    authorize_and_arm(stack)
    start(stack)
    stack.fake.positions = [
        make_position(
            ticket=7001,
            symbol="EURUSD.pro",
            side="BUY",
            volume=0.01,
            price_open=1.1,
            price_current=1.1,
            magic=settings().magic,
            sl=1.09,
        )
    ]
    intent = replace(
        order_intent("starter-close-missing-policy"),
        strategy_id="axiom_m1_trend_starter_v1",
        close_position_id="7001",
    )
    decision = stack.workflow.approve_intent(intent)
    assert decision.allowed is True
    with pytest.raises(MT5SubmitRefused) as refused:
        stack.workflow.submit_approved(decision, intent, spec=approved_spec())
    assert refused.value.reason == "mt5_exit_policy_required"
    assert stack.fake.send_requests == []


def test_incomplete_starter_profile_cannot_open_start_gate(tmp_path: Path) -> None:
    profile = replace(
        settings(), order_volume="0.01", exit_policy="", exit_policy_reviewed=False
    )
    stack = make_stack(tmp_path, profile=profile)
    try:
        select_and_attach(stack)
        authorize_and_arm(stack)
        status, _path, _message = stack.app.act("start-live", form(stack.app))
        assert status == 409
        assert stack.worker.running is False
        assert stack.adapter.execution_active is False
        assert stack.fake.send_requests == []
    finally:
        stack.close()


def test_manual_close_policy_rejects_target_on_protection_route(tmp_path: Path) -> None:
    profile = replace(
        settings(),
        exit_policy="MANUAL_CLOSE",
        take_profit_points="",
        exit_policy_reviewed=True,
    )
    stack = make_stack(tmp_path, profile=profile)
    try:
        select_and_attach(stack)
        authorize_and_arm(stack)
        start(stack)
        stack.fake.positions = [
            make_position(
                ticket=7001,
                symbol="EURUSD.pro",
                side="BUY",
                volume=0.01,
                price_open=1.1,
                price_current=1.1,
                magic=profile.magic,
                sl=1.09,
            )
        ]
        result = stack.workflow.amend_protection(
            request_id="manual-close-target-attempt",
            ticket=7001,
            symbol="EURUSD.pro",
            spec=approved_spec(),
            strategy_id="axiom_m1_trend_starter_v1",
            stop_price=Decimal("1.095"),
            target_price=Decimal("1.11"),
            expected_position={
                "ticket": "7001",
                "symbol": "EURUSD.pro",
                "side": "BUY",
                "volume": "0.01",
                "entry_price": "1.10",
                "stop_price": "1.09",
                "target_price": "",
                "magic": str(profile.magic),
            },
        )
        assert result["state"] == "REFUSED"
        assert result["reason"] == "mt5_exit_policy_conflict"
        assert stack.fake.send_requests == []
    finally:
        stack.close()


def test_exact_starter_identity_with_blank_risk_fields_cannot_open_start(tmp_path: Path) -> None:
    profile = replace(
        settings(),
        order_volume="",
        max_loss_per_trade="",
        max_daily_loss="",
        max_symbol_volume="",
        max_open_positions="",
        exit_policy="",
        exit_policy_reviewed=False,
        take_profit_points="",
    )
    stack = make_stack(tmp_path, profile=profile)
    try:
        stack.worker.strategy_id = "axiom_m1_trend_starter_v1"
        select_and_attach(stack)
        authorize_and_arm(stack)
        status, _path, _message = stack.app.act("start-live", form(stack.app))
        assert status == 409
        assert stack.worker.running is False
        assert stack.adapter.execution_active is False
        assert stack.fake.send_requests == []
    finally:
        stack.close()


def test_protection_modification_journal_survives_restart(tmp_path: Path) -> None:
    database = tmp_path / "protection-recovery.db"
    fake = FakeMT5(
        account_login=ACCOUNT_LOGIN,
        account_server=SERVER,
        terminal_path=TERMINAL_PATH,
        terminal_pid=TERMINAL_PID,
        timestamp_basis="UTC",  # explicit synthetic evidence
    )
    fake.symbols["EURUSD.pro"]["time"] = int(datetime.now(timezone.utc).timestamp())
    first = make_stack(tmp_path, fake=fake, repository=ForexRepository(str(database)))
    second_repository: ForexRepository | None = None
    try:
        select_and_attach(first)
        authorize_and_arm(first)
        start(first)
        first.fake.positions = [
            make_position(
                ticket=7001,
                symbol="EURUSD.pro",
                side="BUY",
                volume=0.01,
                price_open=1.1,
                price_current=1.1,
                magic=settings().magic,
                sl=1.09,
                tp=None,
            )
        ]
        # An unknown transport result with no exact readback must remain pending.
        first.fake.protection_script = [None]
        result = first.workflow.amend_protection(
            request_id="protection-restart-1",
            ticket=7001,
            symbol="EURUSD.pro",
            spec=approved_spec(),
            strategy_id="approved-injected-strategy",
            stop_price=Decimal("1.095"),
            target_price=Decimal("1.11"),
            expected_position={
                "ticket": "7001",
                "symbol": "EURUSD.pro",
                "side": "BUY",
                "volume": "0.01",
                "entry_price": "1.10",
                "stop_price": "1.09",
                "target_price": "",
                "magic": str(settings().magic),
            },
        )
        assert result["state"] == "UNRESOLVED"
        assert first.adapter.unresolved_protection_modification_ids() == ["protection-restart-1"]
        snapshots = first.repository.list_snapshots(kind="mt5_protection_modification")
        assert len(snapshots) == 1
        assert snapshots[0]["identity"]["expected_position"]["magic"] == settings().magic

        first.repository.close()
        terminal = first.app.wizard.session.market_data_source()
        second_repository = ForexRepository(str(database))
        second = make_mt5_adapter(
            settings=settings(),
            repository=second_repository,
            audit_log=InMemoryAuditLog(),
            lifecycle_lookup=lambda _strategy_id: ApprovedLifecycle(),
            terminal_factory=lambda: terminal,
            terminal_selection_factory=lambda: first.app.wizard.session.source.selection_binding(),
        )
        assert second.unresolved_protection_modification_ids() == ["protection-restart-1"]
        second.connect()
        assert second.unresolved_protection_modification_ids() == ["protection-restart-1"]

        # Only the exact requested SL/TP pair can clear the durable blocker.
        fake.positions[0]["sl"] = 1.095
        fake.positions[0]["tp"] = 1.11
        reconciled = second.reconcile_protection_modifications()
        assert reconciled["resolved"] == ["protection-restart-1"]
        assert second.unresolved_protection_modification_ids() == []
    finally:
        if second_repository is not None:
            second_repository.close()
        first.repository.close()


def test_protection_journal_write_failure_refuses_before_send(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    select_and_attach(stack)
    authorize_and_arm(stack)
    start(stack)
    stack.fake.positions = [
        make_position(
            ticket=7001,
            symbol="EURUSD.pro",
            side="BUY",
            volume=0.01,
            price_open=1.1,
            price_current=1.1,
            magic=settings().magic,
            sl=1.09,
            tp=None,
        )
    ]

    def fail_journal(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("journal unavailable")

    monkeypatch.setattr(stack.repository, "save_snapshot", fail_journal)
    result = stack.workflow.amend_protection(
        request_id="protection-journal-failure",
        ticket=7001,
        symbol="EURUSD.pro",
        spec=approved_spec(),
        strategy_id="approved-injected-strategy",
        stop_price=Decimal("1.095"),
        target_price=Decimal("1.11"),
        expected_position={
            "ticket": "7001",
            "symbol": "EURUSD.pro",
            "side": "BUY",
            "volume": "0.01",
            "entry_price": "1.10",
            "stop_price": "1.09",
            "target_price": "",
            "magic": str(settings().magic),
        },
    )
    assert result["state"] == "REFUSED"
    assert result["reason"] == "mt5_protection_journal_unavailable"
    assert stack.fake.send_requests == []
    assert stack.adapter.unresolved_protection_modification_ids() == [
        "__protection_journal_unavailable__"
    ]


def test_unknown_durable_order_state_blocks_instead_of_being_ignored(stack: Stack) -> None:
    select_and_attach(stack)
    fingerprint = stack.workflow.account_fingerprint()
    stack.repository.save_orders(
        [
            {
                "broker_id": "mt5_terminal",
                "request_id": "unknown-state-1",
                "state": "NOT_A_KNOWN_STATE",
                "account_fingerprint": fingerprint,
                "provider_symbol": "EURUSD.pro",
                "magic": settings().magic,
                "sent_at": datetime.now(timezone.utc),
            }
        ]
    )
    assert stack.adapter.unresolved_request_ids() == ["unknown-state-1"]
    stack.adapter.recover()
    assert stack.adapter.unresolved_request_ids() == ["unknown-state-1"]
    assert stack.repository.get_order("unknown-state-1")["state"] == "NOT_A_KNOWN_STATE"
    assert stack.fake.send_requests == []
