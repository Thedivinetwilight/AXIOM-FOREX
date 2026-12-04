"""Guarded explicit MT5 configured-account switching with FakeMT5 only.

The browser never supplies account values or a password.  These tests exercise
only the selected-terminal, existing-process path and a fake vault accessor; no
real terminal, credential vault, settings file, order, or recovery file is used.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
from types import SimpleNamespace

from app.audit.log import InMemoryAuditLog
from axiom_forex.database.audit import DurableAuditLog
from axiom_forex.brokers.mt5.adapter import (
    ACCOUNT_SWITCH_APPROVAL_EPOCH_ID,
    ACCOUNT_SWITCH_APPROVAL_EPOCH_KIND,
    MT5TradingAdapter,
)
from axiom_forex.config.mt5 import MT5ExecutionMode, MT5Settings
from axiom_forex.database.repository import ForexRepository
from axiom_forex.paper_runner.live_assembly import build_live_workflow
from axiom_forex.scalper.live_autonomous import RUN_STATE_SCHEMA
from axiom_forex.brokers.mt5.identity import account_fingerprint
from axiom_forex.workstation.app import WorkstationApp
from axiom_forex.workstation.session import MT5ObservationSource, ObservationSession
from axiom_forex.workstation.setup import SetupWizard
from tests.fake_mt5 import FakeMT5


NOW = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
TARGET_LOGIN = 55500123
TARGET_SERVER = "Broker-Demo"
TERMINAL_PATH = "C:/MT5/terminal64.exe"


@dataclass
class CredentialSpy:
    """A fake vault accessor that never exposes its value through call history."""

    configured: bool = True
    reads: int = 0

    def secret_for_login(self) -> str:
        self.reads += 1
        if not self.configured:
            from axiom_forex.config.mt5 import MT5SettingsError

            raise MT5SettingsError("mt5_password_not_configured")
        return "fake-switch-credential-only"

    def status(self):
        return {"configured": self.configured, "display": "********"}


@dataclass
class AssemblyVault:
    """Tiny in-memory credential-vault protocol for assembly-only fake tests."""

    values: dict[str, str]

    def __init__(self):
        self.values = {}

    def describe(self):
        return {"backend": "fake_os_vault", "secure": True, "plaintext_fallback": False}

    def available(self) -> bool:
        return True

    def read(self, entry: str) -> str | None:
        return self.values.get(entry)

    def write(self, entry: str, value: str) -> None:
        self.values[entry] = value

    def erase(self, entry: str) -> bool:
        return self.values.pop(entry, None) is not None


class AssemblyMode:
    """The small mode surface the guarded workflow may use in this fake test."""

    def __init__(self):
        self.mode = "LIVE"
        self.live_effective = True
        self.session_account = "old-account-fingerprint"
        self.paper_reasons: list[str] = []

    def set_paper(self, *, reason: str = "", detail: str = ""):
        del detail
        self.paper_reasons.append(reason)
        self.mode = "PAPER"
        self.live_effective = False
        self.session_account = ""


def settings() -> MT5Settings:
    return MT5Settings(
        terminal_path=TERMINAL_PATH,
        server=TARGET_SERVER,
        account_login=TARGET_LOGIN,
        mode=MT5ExecutionMode.TRADING_ENABLED,
    )


def test_profile_authority_invalidation_writes_the_durable_approval_epoch():
    _config, _fake, _source, repository, audit, _credential, adapter = switch_world()
    adapter._selection_binding = {"pid": 101, "path": TERMINAL_PATH}

    assert adapter.invalidate_profile_authority() is True

    epoch = repository.get_snapshot(ACCOUNT_SWITCH_APPROVAL_EPOCH_ID)
    assert epoch["kind"] == ACCOUNT_SWITCH_APPROVAL_EPOCH_KIND
    assert adapter._selection_binding is None
    assert any(event.get("event_type") == "MT5_PROFILE_APPROVALS_INVALIDATED" for event in audit.events)


def _run_in_request_thread(callback):
    """Exercise the ThreadingHTTPServer request-thread boundary without a server."""

    result: list[object] = []

    def request() -> None:
        try:
            result.append(callback())
        except BaseException as exc:  # assertion reports unexpected raw failure
            result.append(exc)

    thread = threading.Thread(target=request, name="fake-browser-request")
    thread.start()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert len(result) == 1
    assert not isinstance(result[0], BaseException)
    return result[0]


def test_profile_retirement_uses_live_threadlocal_audit_on_request_thread(tmp_path):
    """A launcher-thread durable audit must not poison Setup request retirement.

    This reproduces the Windows browser path using FakeMT5 only.  The foreign
    audit log deliberately owns a normal SQLite connection created here; prior
    wiring passed it into ``build_live_workflow``, so the profile epoch write
    succeeded and its following audit raised a SQLite ProgrammingError in the
    request thread.  The assembly must replace that incompatible durable sink
    with one over the live ThreadLocalRepository.
    """

    fake = FakeMT5(
        account_login=TARGET_LOGIN,
        account_server=TARGET_SERVER,
        terminal_path=TERMINAL_PATH,
        terminal_pid=101,
    )
    launcher_repository = ForexRepository(str(tmp_path / "launcher.sqlite3"))
    launcher_audit = DurableAuditLog(repository=launcher_repository)
    live = build_live_workflow(
        settings=settings(),
        mode=AssemblyMode(),
        project_root=Path(tmp_path),
        db_path=str(tmp_path / "live.sqlite3"),
        platform_factory=lambda _pair: None,
        feed_factory=lambda _platform: None,
        terminal_getter=lambda: fake,
        provider_setup_path=None,
        audit_log=launcher_audit,
        vault=AssemblyVault(),
    )
    assert live is not None
    try:
        assert isinstance(live.audit_log, DurableAuditLog)
        assert live.audit_log is not launcher_audit
        assert live.audit_log.repository is live.adapter.repository

        assert _run_in_request_thread(live.invalidate_for_profile_replacement) is True
        assert live.profile_retirement_reason == ""
        epoch = live.adapter.repository.get_snapshot(ACCOUNT_SWITCH_APPROVAL_EPOCH_ID)
        assert epoch is not None
        assert epoch["kind"] == ACCOUNT_SWITCH_APPROVAL_EPOCH_KIND
        assert launcher_audit.events == []
        assert fake.initialize_calls == []
        assert fake.login_calls == []
        assert fake.send_requests == []
    finally:
        launcher_repository.close()
        live.adapter.repository.close()


def test_profile_retirement_names_the_post_epoch_audit_request_thread_failure(tmp_path):
    """The legacy request-thread failure is the audit after the epoch, not the epoch.

    This intentionally reattaches the launcher-thread sink after assembly to
    emulate the old ``launch._wire_live`` handoff.  The FakeMT5 adapter is idle
    and disconnected, so no disarm audit is emitted; the one attempted foreign
    audit is precisely ``MT5_PROFILE_APPROVALS_INVALIDATED`` after the local
    ThreadLocalRepository has committed its authority epoch.
    """

    foreign_repository = ForexRepository(str(tmp_path / "launcher.sqlite3"))
    foreign_audit = DurableAuditLog(repository=foreign_repository)
    attempted: list[str] = []

    class RecordingForeignAudit:
        repository = foreign_repository

        def record(self, event):
            attempted.append(str(event.get("event_type") or ""))
            return foreign_audit.record(event)

    _fake, _source, _session, _mode, live = assembled_switch_world(tmp_path)
    repository = live.adapter.repository
    live.adapter.audit_log = RecordingForeignAudit()

    def retire_from_browser_request():
        try:
            return live.invalidate_for_profile_replacement()
        finally:
            # ThreadLocalRepository owns this request thread's SQLite handle.
            repository.close()

    try:
        assert _run_in_request_thread(retire_from_browser_request) is False
        assert live.profile_retirement_reason == "profile_authority_audit_unavailable"
        assert attempted == ["MT5_PROFILE_APPROVALS_INVALIDATED"]
        epoch = repository.get_snapshot(ACCOUNT_SWITCH_APPROVAL_EPOCH_ID)
        assert epoch is not None
        assert epoch["kind"] == ACCOUNT_SWITCH_APPROVAL_EPOCH_KIND
        assert foreign_audit.events == []
    finally:
        repository.close()
        foreign_repository.close()


def test_profile_retirement_refuses_when_durable_epoch_write_fails(tmp_path):
    """A real epoch failure stays fail-closed and reports only its safe stage."""

    _fake, _source, _session, _mode, live = assembled_switch_world(tmp_path)
    repository = live.adapter.repository
    try:
        class RejectingRepository:
            def transaction(self):
                raise OSError("do not expose storage path or secret")

        live.adapter.repository = RejectingRepository()

        assert live.invalidate_for_profile_replacement() is False
        assert live.profile_retirement_reason == "profile_authority_epoch_unavailable"
    finally:
        repository.close()


def switch_world(*, positions=(), orders=(), credential_configured=True):
    config = settings()
    fake = FakeMT5(
        account_login=44112233,
        account_server="Other-Broker",
        terminal_path=TERMINAL_PATH,
        terminal_pid=101,
        positions=positions,
        orders=orders,
    )
    source = MT5ObservationSource(
        settings=config,
        module=fake,
        process_lister=lambda: [(101, TERMINAL_PATH)],
    )
    chosen = source.terminals()["candidates"][0]["key"]
    source.select_terminal(chosen)
    repository = ForexRepository(":memory:")
    audit = InMemoryAuditLog()
    credential = CredentialSpy(configured=credential_configured)
    adapter = MT5TradingAdapter(
        settings=config,
        password_store=credential,
        repository=repository,
        audit_log=audit,
        module=fake,
        terminal_factory=lambda: source.terminal,
        terminal_selection_factory=source.selection_binding,
        clock=lambda: NOW,
    )
    return config, fake, source, repository, audit, credential, adapter


def run_switch(source, adapter, invalidations):
    terminal = source.begin_explicit_account_switch()
    return adapter.switch_to_configured_account(
        terminal,
        verify_selected_target=source.complete_explicit_account_switch,
        invalidate_runtime=lambda: invalidations.append("invalidated"),
    )


def assembled_switch_world(tmp_path, *, target_already_selected: bool = False):
    """Build the production workflow assembly around FakeMT5 only."""

    config = settings()
    fake = FakeMT5(
        account_login=TARGET_LOGIN if target_already_selected else 44112233,
        account_server=TARGET_SERVER if target_already_selected else "Other-Broker",
        terminal_path=TERMINAL_PATH,
        terminal_pid=101,
    )
    source = MT5ObservationSource(
        settings=config,
        module=fake,
        process_lister=lambda: [(101, TERMINAL_PATH)],
    )
    source.select_terminal(source.terminals()["candidates"][0]["key"])
    session = ObservationSession(source)
    mode = AssemblyMode()
    vault = AssemblyVault()
    live = build_live_workflow(
        settings=config,
        mode=mode,
        project_root=Path(tmp_path),
        db_path=str(Path(tmp_path) / "switch.sqlite3"),
        # These factories are not reached by the switch; they prove no strategy
        # stack or runner is constructed as a side effect of this action.
        platform_factory=lambda _pair: None,
        feed_factory=lambda _platform: None,
        terminal_getter=lambda: source.terminal,
        terminal_selection_getter=source.selection_binding,
        provider_setup_path=None,
        audit_log=InMemoryAuditLog(),
        vault=vault,
        market_session=session,
    )
    assert live is not None
    live.adapter.password_store.save("assembly-fake-vault-secret")
    return fake, source, session, mode, live


def close(source, repository, adapter):
    source.abort_explicit_account_switch()
    try:
        adapter.disconnect(reason="test")
    except Exception:
        pass
    repository.close()


def test_explicit_switch_uses_only_selected_terminal_and_exact_readback():
    _, fake, source, repository, audit, credential, adapter = switch_world()
    invalidations: list[str] = []
    try:
        result = run_switch(source, adapter, invalidations)

        assert result["ok"] is True
        assert result["reason"] == "mt5_account_switched"
        assert result["account"]["login"] == "<redacted>"
        assert adapter.connected is True
        assert adapter.armed is False
        assert adapter.status()["switch_identity_verified"] is True
        assert source.snapshot()["account"]["login"] == "<redacted>"
        assert invalidations == ["invalidated"]
        assert credential.reads == 1
        assert fake.initialize_calls == [(TERMINAL_PATH, {"timeout": 60_000})]
        assert fake.login_calls == [
            {"login": TARGET_LOGIN, "server": TARGET_SERVER, "timeout": 60_000}
        ]
        assert fake.send_requests == []
        assert fake.check_requests == []
        epoch = repository.get_snapshot(ACCOUNT_SWITCH_APPROVAL_EPOCH_ID)
        assert epoch is not None
        assert epoch["kind"] == ACCOUNT_SWITCH_APPROVAL_EPOCH_KIND
        assert epoch["at"] == NOW.isoformat()
        # No fake credential is retained in broker-call, audit, or durable views.
        rendered = json.dumps(
            {
                "calls": fake.login_calls,
                "audit": audit.events,
                "snapshots": repository.list_snapshots(),
                "result": result,
            },
            default=str,
        )
        assert "fake-switch-credential-only" not in rendered
    finally:
        close(source, repository, adapter)


def test_explicit_switch_verifies_an_already_configured_selected_terminal_without_login():
    _, fake, source, repository, _audit, credential, adapter = switch_world()
    fake.account_login = TARGET_LOGIN
    fake.account_server = TARGET_SERVER
    invalidations: list[str] = []
    try:
        result = run_switch(source, adapter, invalidations)

        assert result["ok"] is True
        assert result["reason"] == "mt5_account_switch_not_needed"
        assert result["account"]["login"] == "<redacted>"
        assert invalidations == ["invalidated"]
        assert credential.reads == 0
        assert fake.login_calls == []
        assert fake.shutdown_calls == 0
        assert adapter.connected is True
        assert adapter.armed is False
        assert source.snapshot()["connected"] is True
        assert repository.get_snapshot(ACCOUNT_SWITCH_APPROVAL_EPOCH_ID)["kind"] == (
            ACCOUNT_SWITCH_APPROVAL_EPOCH_KIND
        )
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        close(source, repository, adapter)


def test_explicit_switch_refuses_open_positions_before_vault_read_or_login():
    _, fake, source, repository, _audit, credential, adapter = switch_world(
        positions=({"ticket": 44, "symbol": "EURUSD.pro"},)
    )
    invalidations: list[str] = []
    try:
        result = run_switch(source, adapter, invalidations)

        assert result == {"ok": False, "reason": "mt5_account_switch_positions_open"}
        # An explicit attempt consumes prior runtime authority even though the
        # broker-exposure guard stops before vault access or login.
        assert invalidations == ["invalidated"]
        assert credential.reads == 0
        assert fake.login_calls == []
        assert fake.shutdown_calls == 1
        assert adapter.connected is False
        assert adapter.armed is False
        assert repository.get_snapshot(ACCOUNT_SWITCH_APPROVAL_EPOCH_ID)["kind"] == (
            ACCOUNT_SWITCH_APPROVAL_EPOCH_KIND
        )
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        close(source, repository, adapter)


def test_explicit_switch_refuses_open_orders_before_vault_read_or_login():
    _, fake, source, repository, _audit, credential, adapter = switch_world(
        orders=({"ticket": 45, "symbol": "EURUSD.pro"},)
    )
    invalidations: list[str] = []
    try:
        result = run_switch(source, adapter, invalidations)

        assert result == {"ok": False, "reason": "mt5_account_switch_orders_open"}
        assert invalidations == ["invalidated"]
        assert credential.reads == 0
        assert fake.login_calls == []
        assert fake.shutdown_calls == 1
        assert adapter.connected is False
        assert adapter.armed is False
        assert repository.get_snapshot(ACCOUNT_SWITCH_APPROVAL_EPOCH_ID)["kind"] == (
            ACCOUNT_SWITCH_APPROVAL_EPOCH_KIND
        )
        assert fake.send_requests == []
    finally:
        close(source, repository, adapter)


def test_explicit_switch_disarms_and_fails_closed_when_login_readback_is_wrong():
    _, fake, source, repository, _audit, credential, adapter = switch_world()
    fake.login_updates_identity = False
    invalidations: list[str] = []
    try:
        result = run_switch(source, adapter, invalidations)

        assert result == {"ok": False, "reason": "mt5_account_switch_unverified"}
        assert invalidations == ["invalidated"]
        assert credential.reads == 1
        assert len(fake.login_calls) == 1
        assert fake.shutdown_calls == 1
        assert adapter.connected is False
        assert adapter.armed is False
        assert adapter.status()["switch_identity_verified"] is False
        assert fake.send_requests == []
        assert fake.check_requests == []
        # An attempt consumes stale signed authority even when the broker reply
        # is ambiguous, so it cannot be reused after a restart.
        assert repository.get_snapshot(ACCOUNT_SWITCH_APPROVAL_EPOCH_ID)["kind"] == (
            ACCOUNT_SWITCH_APPROVAL_EPOCH_KIND
        )
    finally:
        close(source, repository, adapter)


def test_explicit_switch_fails_closed_when_the_selected_process_changes_after_login():
    _, fake, source, repository, _audit, credential, adapter = switch_world()
    rows = [(101, TERMINAL_PATH)]
    source.process_lister = lambda: rows
    original_login = fake.login

    def login(*args, **kwargs):
        accepted = original_login(*args, **kwargs)
        rows.append((202, TERMINAL_PATH))
        return accepted

    fake.login = login
    invalidations: list[str] = []
    try:
        result = run_switch(source, adapter, invalidations)

        assert result == {"ok": False, "reason": "mt5_account_switch_unverified"}
        assert invalidations == ["invalidated"]
        assert credential.reads == 1
        assert len(fake.login_calls) == 1
        assert fake.shutdown_calls == 1
        assert adapter.connected is False
        assert source.snapshot() == {"connected": False}
        assert repository.get_snapshot(ACCOUNT_SWITCH_APPROVAL_EPOCH_ID)["kind"] == (
            ACCOUNT_SWITCH_APPROVAL_EPOCH_KIND
        )
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        close(source, repository, adapter)


def test_explicit_switch_missing_vault_secret_disconnects_after_invalidating_authority():
    _, fake, source, repository, _audit, credential, adapter = switch_world(
        credential_configured=False
    )
    invalidations: list[str] = []
    try:
        result = run_switch(source, adapter, invalidations)

        assert result == {"ok": False, "reason": "mt5_password_not_configured"}
        assert invalidations == ["invalidated"]
        assert credential.reads == 1
        assert fake.login_calls == []
        assert fake.shutdown_calls == 1
        assert adapter.connected is False
        assert adapter.armed is False
        assert repository.get_snapshot(ACCOUNT_SWITCH_APPROVAL_EPOCH_ID)["kind"] == (
            ACCOUNT_SWITCH_APPROVAL_EPOCH_KIND
        )
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        close(source, repository, adapter)


def test_explicit_switch_refuses_unresolved_protection_before_clearing_runtime():
    _, fake, source, repository, _audit, credential, adapter = switch_world()
    # This recovery outcome exists only in the current adapter process; it must
    # be inspected before switch invalidation clears account-scoped caches.
    adapter._protection_modification_results["stale-protection"] = (
        {},
        {"state": "UNRESOLVED"},
    )
    invalidations: list[str] = []
    try:
        result = run_switch(source, adapter, invalidations)

        assert result == {
            "ok": False,
            "reason": "mt5_account_switch_protection_unresolved",
        }
        assert invalidations == ["invalidated"]
        assert credential.reads == 0
        assert fake.login_calls == []
        assert fake.shutdown_calls == 1
        assert adapter.connected is False
        assert adapter.armed is False
        assert repository.get_snapshot(ACCOUNT_SWITCH_APPROVAL_EPOCH_ID)["kind"] == (
            ACCOUNT_SWITCH_APPROVAL_EPOCH_KIND
        )
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        close(source, repository, adapter)


def test_explicit_switch_refuses_unresolved_durable_mt5_order_before_login():
    _, fake, source, repository, _audit, credential, adapter = switch_world()
    invalidations: list[str] = []
    try:
        repository.save_orders(
            [
                {
                    "request_id": "old-unresolved",
                    "broker_id": "mt5_terminal",
                    "state": "UNRESOLVED",
                }
            ]
        )
        result = run_switch(source, adapter, invalidations)

        assert result == {"ok": False, "reason": "mt5_account_switch_recovery_unresolved"}
        assert invalidations == ["invalidated"]
        assert credential.reads == 0
        assert fake.login_calls == []
        assert fake.shutdown_calls == 1
        assert adapter.connected is False
        assert adapter.armed is False
        assert repository.get_snapshot(ACCOUNT_SWITCH_APPROVAL_EPOCH_ID)["kind"] == (
            ACCOUNT_SWITCH_APPROVAL_EPOCH_KIND
        )
        assert fake.send_requests == []
    finally:
        close(source, repository, adapter)


def close_assembled(session, live) -> None:
    try:
        closer = getattr(getattr(live, "scalper_autonomous", None), "close", None)
        if callable(closer):
            closer()
    except Exception:
        pass
    try:
        live.disconnect(reason="test")
    except Exception:
        pass
    try:
        session.disconnect()
    except Exception:
        pass
    try:
        live.adapter.repository.close()
    except Exception:
        pass


def test_live_assembly_publishes_only_the_post_switch_verified_observation(tmp_path):
    fake, source, session, mode, live = assembled_switch_world(tmp_path)
    live.plan = {"candidate_id": "old-account-plan"}
    live.last_review = {"review": "old-account"}
    live.last_refusal = {"reason": "old-account"}
    live._last_spec = object()
    live.armed_strategy.candidate_id = "old-account-strategy"
    live.armed_strategy.armed = True
    try:
        result = live.switch_to_configured_account()

        assert result["ok"] is True
        assert result["reason"] == "mt5_account_switched"
        assert session.connected is True
        assert session.view()["snapshot"]["account"]["login"] == "<redacted>"
        assert source.terminal is live.adapter.terminal
        assert mode.mode == "PAPER"
        assert mode.live_effective is False
        assert mode.session_account == ""
        assert mode.paper_reasons == ["account_switch"]
        assert live.plan == {}
        assert live.last_review == {}
        assert live.last_refusal == {}
        assert live._last_spec is None
        assert live.armed_strategy.candidate_id == ""
        assert live.armed_strategy.armed is False
        assert fake.login_calls == [
            {"login": TARGET_LOGIN, "server": TARGET_SERVER, "timeout": 60_000}
        ]
        assert fake.shutdown_calls == 0
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        close_assembled(session, live)


def test_live_assembly_refuses_unresolved_autonomous_state_before_vault_or_login(tmp_path):
    fake, _source, session, _mode, live = assembled_switch_world(tmp_path)
    host = live.scalper_autonomous
    legacy = host.state_store.path
    stored = {
        "schema": RUN_STATE_SCHEMA,
        "mode": "LIVE",
        "state": "RUNNING",
        "account_identity": {
            "server": "Other-Broker",
            "fingerprint": account_fingerprint(44112233),
        },
        "pending_submission": None,
        "position_book": {
            "schema": "axiom-scalper-position-book-v1",
            "open_positions": [],
            "close_blockers": [],
            "pending_closes": [],
            "pending_protection_modifications": [],
        },
        "open_positions": [],
    }
    original = json.dumps(stored, sort_keys=True)
    legacy.write_text(original, encoding="utf-8")
    try:
        result = live.switch_to_configured_account()

        assert result["ok"] is False
        assert result["reason"] == "mt5_account_switch_state_isolation_unavailable"
        assert fake.login_calls == []
        assert host.account_states.marker.exists() is False
        assert legacy.read_text(encoding="utf-8") == original
        assert session.connected is False
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        close_assembled(session, live)


def test_live_assembly_binds_autonomous_state_before_publishing_target_session(tmp_path):
    fake, _source, session, _mode, live = assembled_switch_world(tmp_path)
    host = live.scalper_autonomous
    original_complete = host.complete_account_switch

    def complete_before_publication():
        assert session.connected is False
        return original_complete()

    host.complete_account_switch = complete_before_publication
    try:
        result = live.switch_to_configured_account()

        assert result["ok"] is True
        assert session.connected is True
        assert host._account_switch_pending is False
    finally:
        close_assembled(session, live)


def test_live_assembly_isolates_autonomous_run_state_before_selected_terminal_login(tmp_path):
    fake, source, session, _mode, live = assembled_switch_world(tmp_path)
    host = live.scalper_autonomous
    legacy = host.state_store.path
    try:
        result = live.switch_to_configured_account()

        assert result["ok"] is True
        assert result["reason"] == "mt5_account_switched"
        assert fake.login_calls == [
            {"login": TARGET_LOGIN, "server": TARGET_SERVER, "timeout": 60_000}
        ]
        assert host.account_states.marker.exists()
        assert host.state_store.path != legacy
        assert not legacy.exists()
        selected = source.terminal
        assert selected is live.adapter.terminal
        identity = host.account_states.identity(selected.status())
        assert host.state_store.path == host.account_states.path_for(identity)
        marker = host.account_states.marker.read_text(encoding="ascii")
        assert str(TARGET_LOGIN) not in marker
        assert "44112233" not in marker
        assert TARGET_SERVER not in marker
        assert session.connected is True
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        close_assembled(session, live)


def test_setup_switch_action_accepts_only_the_fixed_phrase_and_never_a_target_field(tmp_path):
    fake, _source, session, mode, live = assembled_switch_world(tmp_path)
    app = WorkstationApp(
        wizard=SetupWizard(environment=SimpleNamespace(), session=session),
        live=live,
        settings=settings(),
    )
    try:
        wrong = app.act(
            "switch-configured-account",
            {"nonce": [app.nonce], "switch_confirmation": ["wrong phrase"]},
        )
        assert int(wrong[0]) == 409
        assert "No login was attempted" in wrong[2]
        assert fake.initialize_calls == []
        assert fake.login_calls == []

        target_field = app.act(
            "switch-configured-account",
            {
                "nonce": [app.nonce],
                "switch_confirmation": ["SWITCH TO CONFIGURED MT5 ACCOUNT"],
                "login": ["not-accepted"],
            },
        )
        assert int(target_field[0]) == 400
        assert fake.initialize_calls == []
        assert fake.login_calls == []

        server_field = app.act(
            "switch-configured-account",
            {
                "nonce": [app.nonce],
                "switch_confirmation": ["SWITCH TO CONFIGURED MT5 ACCOUNT"],
                "server": ["not-accepted"],
            },
        )
        assert int(server_field[0]) == 400
        assert fake.initialize_calls == []
        assert fake.login_calls == []

        result = app.act(
            "switch-configured-account",
            {
                "nonce": [app.nonce],
                "switch_confirmation": ["SWITCH TO CONFIGURED MT5 ACCOUNT"],
            },
        )
        assert int(result[0]) == 303
        assert result[1] == "/setup"
        assert "Configured account verified" in result[2]
        assert session.connected is True
        assert mode.mode == "PAPER"
        assert fake.login_calls == [
            {"login": TARGET_LOGIN, "server": TARGET_SERVER, "timeout": 60_000}
        ]
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        close_assembled(session, live)


def test_setup_switch_refuses_an_active_runner_before_any_terminal_or_vault_action(tmp_path):
    fake, _source, session, mode, live = assembled_switch_world(tmp_path)
    app = WorkstationApp(
        wizard=SetupWizard(environment=SimpleNamespace(), session=session),
        live=live,
        settings=settings(),
        runner=SimpleNamespace(view=lambda: {"available": True, "running": True}),
    )
    try:
        result = app.act(
            "switch-configured-account",
            {
                "nonce": [app.nonce],
                "switch_confirmation": ["SWITCH TO CONFIGURED MT5 ACCOUNT"],
            },
        )

        assert int(result[0]) == 409
        assert "Stop the paper runner" in result[2]
        assert fake.initialize_calls == []
        assert fake.login_calls == []
        assert mode.mode == "LIVE"
        assert mode.paper_reasons == []
        assert session.connected is False
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        close_assembled(session, live)


def test_live_workflow_refuses_an_autonomous_owner_before_the_switch_boundary(tmp_path):
    fake, _source, session, mode, live = assembled_switch_world(tmp_path)
    original_autonomous = live.scalper_autonomous
    live.scalper_autonomous = SimpleNamespace(
        view=lambda: {
            "available": True,
            "state": "RUNNING",
            "open_positions": [],
            "pending_submission": None,
            "order_sending": True,
        }
    )
    try:
        result = live.switch_to_configured_account()

        assert result["ok"] is False
        assert result["reason"] == "mt5_account_switch_autonomous_open"
        assert fake.initialize_calls == []
        assert fake.login_calls == []
        assert mode.mode == "LIVE"
        assert mode.paper_reasons == []
        assert session.connected is False
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        try:
            original_autonomous.close()
        except Exception:
            pass
        close_assembled(session, live)


def test_live_workflow_refuses_a_stopped_autonomous_owner_handle_before_the_switch_boundary(tmp_path):
    fake, _source, session, mode, live = assembled_switch_world(tmp_path)
    original_autonomous = live.scalper_autonomous
    live.scalper_autonomous = SimpleNamespace(
        view=lambda: {
            "available": True,
            "state": "STOPPED",
            "owner_open": True,
            "open_positions": [],
            "pending_submission": None,
            "order_sending": False,
        }
    )
    try:
        result = live.switch_to_configured_account()

        assert result["ok"] is False
        assert result["reason"] == "mt5_account_switch_autonomous_open"
        assert fake.initialize_calls == []
        assert fake.login_calls == []
        assert mode.mode == "LIVE"
        assert mode.paper_reasons == []
        assert session.connected is False
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        try:
            original_autonomous.close()
        except Exception:
            pass
        close_assembled(session, live)


def test_live_workflow_refuses_an_unreadable_autonomous_owner(tmp_path):
    fake, _source, session, mode, live = assembled_switch_world(tmp_path)
    original_autonomous = live.scalper_autonomous

    def unreadable():
        raise RuntimeError("owner view unavailable")

    live.scalper_autonomous = SimpleNamespace(view=unreadable)
    try:
        result = live.switch_to_configured_account()

        assert result["ok"] is False
        assert result["reason"] == "mt5_account_switch_autonomous_unreadable"
        assert fake.initialize_calls == []
        assert fake.login_calls == []
        assert mode.mode == "LIVE"
        assert mode.paper_reasons == []
        assert session.connected is False
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        try:
            original_autonomous.close()
        except Exception:
            pass
        close_assembled(session, live)


def test_live_assembly_failed_readback_clears_the_observation_and_authority(tmp_path):
    fake, source, session, mode, live = assembled_switch_world(tmp_path)
    fake.login_updates_identity = False
    live.plan = {"candidate_id": "old-account-plan"}
    live.last_review = {"review": "old-account"}
    live.armed_strategy.candidate_id = "old-account-strategy"
    live.armed_strategy.armed = True
    try:
        result = live.switch_to_configured_account()

        assert result["ok"] is False
        assert result["reason"] == "mt5_account_switch_unverified"
        assert session.connected is False
        assert session.view()["state"] == "ERROR"
        assert session.view()["snapshot"] == {}
        assert source.terminal is None
        assert live.adapter.connected is False
        assert live.adapter.armed is False
        assert mode.mode == "PAPER"
        assert mode.live_effective is False
        assert mode.session_account == ""
        assert mode.paper_reasons == ["account_switch"]
        assert live.plan == {}
        assert live.last_review == {}
        assert live.armed_strategy.candidate_id == ""
        assert live.armed_strategy.armed is False
        assert len(fake.login_calls) == 1
        assert fake.shutdown_calls == 1
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        close_assembled(session, live)


def test_live_assembly_publishes_an_already_configured_disconnected_terminal_without_login(tmp_path):
    fake, source, session, mode, live = assembled_switch_world(
        tmp_path, target_already_selected=True
    )
    try:
        result = live.switch_to_configured_account()

        assert result["ok"] is True
        assert result["reason"] == "mt5_account_switch_not_needed"
        assert session.connected is True
        assert source.terminal is live.adapter.terminal
        assert fake.login_calls == []
        assert fake.shutdown_calls == 0
        assert mode.mode == "PAPER"
        assert mode.paper_reasons == ["account_switch"]
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        close_assembled(session, live)


def test_live_assembly_keeps_a_verified_current_selected_session_without_login(tmp_path):
    fake, source, session, mode, live = assembled_switch_world(
        tmp_path, target_already_selected=True
    )
    try:
        session.connect()
        assert session.connected is True
        assert live.connect()["connected"] is True
        original_terminal = source.terminal

        result = live.switch_to_configured_account()

        assert result["ok"] is True
        assert result["reason"] == "mt5_account_switch_not_needed"
        assert session.connected is True
        assert source.terminal is original_terminal
        assert live.adapter.terminal is original_terminal
        assert fake.login_calls == []
        assert fake.shutdown_calls == 0
        assert mode.mode == "PAPER"
        assert mode.paper_reasons == ["account_switch"]
        assert fake.send_requests == []
        assert fake.check_requests == []
    finally:
        close_assembled(session, live)
