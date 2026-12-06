"""Focused coverage for the explicit, selected-terminal Setup sign-in boundary.

These tests use only ``FakeMT5`` and temporary local files.  They never import a
real MetaTrader5 module, inspect an OS credential store, or retain a password in
a fake call log.
"""

from __future__ import annotations

import json
from pathlib import Path

from axiom_forex.brokers.mt5.terminals import discovery_report
from axiom_forex.config.mt5 import MT5Settings, write_settings_file
from axiom_forex.facade import build_fixture_platform
from axiom_forex.workstation.app import CREDENTIAL_FIELDS, POST_ACTIONS, WorkstationApp
from axiom_forex.workstation.probes import probe_environment
from axiom_forex.workstation.session import ObservationSession, locked_session, session_from_settings
from axiom_forex.workstation.setup import SetupWizard
from tests.fake_mt5 import FakeMT5

_SECRET = "Transient-Only-Secret-77"
_PATH = "C:/Terminal/terminal64.exe"
_PID = 4200


def _environment(settings=None):
    return probe_environment(
        settings=settings,
        settings_path=None,
        system="Windows",
        release="10",
        python="3.12.4",
        finder=lambda name: _PATH if name == "MetaTrader5" else None,
        version_of=lambda name: "5.0.45" if name == "MetaTrader5" else "25.0",
        exists=lambda path: str(path).replace("\\", "/").lower().endswith("terminal64.exe"),
    )


def _processes():
    return ((_PID, _PATH),)


def _app(tmp_path: Path, fake: FakeMT5 | None = None) -> tuple[WorkstationApp, FakeMT5, Path]:
    fake = fake or FakeMT5(terminal_path=_PATH, terminal_pid=_PID)
    settings_path = tmp_path / "mt5_settings.local.json"
    wizard = SetupWizard(
        environment=_environment(),
        session=locked_session("no_settings_document"),
    )
    app = WorkstationApp(
        wizard=wizard,
        platform=build_fixture_platform(),
        settings_path=settings_path,
        setup_source_factory=lambda settings: session_from_settings(
            settings,
            module=fake,
            process_lister=_processes,
        ).source,
        terminal_process_lister=_processes,
    )
    return app, fake, settings_path


def _select(app: WorkstationApp) -> None:
    candidates = tuple(discovery_report(process_lister=_processes)["candidates"])
    assert len(candidates) == 1
    status, redirect, _ = app.act(
        "select-terminal", {"nonce": [app.nonce], "terminal_key": [candidates[0].key]}
    )
    assert int(status) == 303
    assert redirect == "/setup"


def _form(app: WorkstationApp, **extra: str) -> dict[str, list[str]]:
    form = {
        "nonce": [app.nonce],
        "mt5_server": ["Broker-Demo"],
        "mt5_account_number": ["55500123"],
        "mt5_profile_mode": ["OBSERVE_ONLY"],
        "mt5_password": [_SECRET],
        "setup_intent": ["connect"],
    }
    form.update({key: [value] for key, value in extra.items()})
    return form


def test_setup_page_is_the_only_rendered_credential_boundary(tmp_path: Path):
    app, _fake, _path = _app(tmp_path)
    status, html = app.page("/setup")
    assert int(status) == 200
    assert "name='mt5_server'" in html
    assert "name='mt5_account_number'" in html
    assert "name='mt5_password'" in html
    assert "type='password'" in html
    assert "name='remember_password'" in html
    assert _SECRET not in html

    status, start = app.page("/")
    assert int(status) == 200
    assert "name='mt5_password'" not in start
    assert "Open MT5 connection setup" in start


def test_every_credential_field_remains_refused_on_non_setup_connect(tmp_path: Path):
    app, _fake, _path = _app(tmp_path)
    for name in sorted(CREDENTIAL_FIELDS):
        status, redirect, message = app.act("connect", {"nonce": [app.nonce], name: [_SECRET]})
        assert int(status) == 400, name
        assert redirect == "/setup"
        assert _SECRET not in message


def test_namespaced_password_material_is_refused_by_every_nonexact_action(tmp_path: Path):
    app, _fake, _path = _app(tmp_path)

    for action in sorted(POST_ACTIONS):
        status, redirect, message = app.act(
            action, {"nonce": [app.nonce], "mt5_password": [_SECRET]}
        )
        assert int(status) == 400, action
        assert redirect == "/setup"
        assert _SECRET not in message


def test_setup_connect_persists_only_validated_nonsecret_profile_and_verifies_readback(tmp_path: Path):
    app, fake, settings_path = _app(tmp_path)
    _select(app)

    status, redirect, message = app.act("connect", _form(app))

    assert int(status) == 303
    assert redirect == "/setup"
    assert "connected" in message.lower()
    assert app.wizard.session.connected is True
    assert fake.login_calls == [{"login": 55500123, "server": "Broker-Demo", "timeout": 60_000}]
    assert _SECRET not in json.dumps(app.mt5_setup_view())

    document = json.loads(settings_path.read_text(encoding="utf-8"))
    assert {
        "account_login": 55500123,
        "mode": "OBSERVE_ONLY",
        "server": "Broker-Demo",
        "terminal_path": _PATH,
        "use_existing_session": True,
    }.items() <= document.items()
    text = settings_path.read_text(encoding="utf-8")
    assert _SECRET not in text
    assert "password" not in document
    assert app.settings is not None
    assert app.settings.account_login == 55500123
    assert app.setup_result.get("state") == "connected"

    _status, html = app.page("/setup")
    assert _SECRET not in html
    assert "55500123" not in html
    assert "••••0123" in html


def test_setup_save_profile_does_not_call_login_and_drops_password(tmp_path: Path):
    app, fake, settings_path = _app(tmp_path)
    _select(app)

    status, redirect, message = app.act(
        "connect", _form(app, setup_intent="save", mt5_password="")
    )

    assert int(status) == 303
    assert redirect == "/setup"
    assert "saved" in message.lower()
    assert fake.login_calls == []
    assert app.wizard.session.connected is False
    assert _SECRET not in settings_path.read_text(encoding="utf-8")
    assert app.setup_result.get("state") == "saved"


def test_setup_save_refuses_password_material_instead_of_treating_it_as_connect(tmp_path: Path):
    app, fake, settings_path = _app(tmp_path)
    _select(app)

    status, redirect, message = app.act("connect", _form(app, setup_intent="save"))

    assert int(status) == 400
    assert redirect == "/setup"
    assert "only by the exact setup connect request" in message.lower()
    assert _SECRET not in message
    assert fake.login_calls == []
    assert not settings_path.exists()


def test_setup_connect_refuses_mismatch_without_publishing_or_retaining_secret(tmp_path: Path):
    fake = FakeMT5(
        account_login=88800123,
        account_server="Other-Broker",
        terminal_path=_PATH,
        terminal_pid=_PID,
    )
    fake.login_updates_identity = False
    app, fake, settings_path = _app(tmp_path, fake)
    _select(app)

    status, redirect, message = app.act("connect", _form(app))

    assert int(status) == 303
    assert redirect == "/setup"
    assert "not verified" in message.lower()
    assert fake.login_calls
    assert app.wizard.session.connected is False
    assert app.setup_result.get("state") == "refused"
    assert _SECRET not in json.dumps(app.setup_result)
    assert _SECRET not in settings_path.read_text(encoding="utf-8")


def test_setup_connect_surfaces_only_a_sanitized_initialize_diagnostic(tmp_path: Path):
    fake = FakeMT5(terminal_path=_PATH, terminal_pid=_PID)
    fake.initialize_result = False
    fake.last_error_value = (
        -10003,
        r"IPC initialize failed at C:\Private Terminal\terminal64.exe password=Never-Render-This account=55500123",
    )
    app, fake, _settings_path = _app(tmp_path, fake)
    _select(app)

    status, redirect, message = app.act("connect", _form(app))

    assert int(status) == 303
    assert redirect == "/setup"
    assert "not verified" in message.lower()
    assert "sanitized" in message.lower()
    assert app.setup_result == {
        "state": "refused",
        "reason": "mt5_initialize_refused",
        "diagnostic": {
            "operation": "initialize",
            "code": -10003,
            "category": "internal_initialization_failure",
            "category_label": "internal initialization failure",
            "message": "IPC initialize failed at [path]",
        },
    }
    assert app.wizard.session.connected is False
    assert app.mode_view()["paper"] is True
    assert app.mode_view()["live_effective"] is False
    assert fake.login_calls == []
    assert fake.send_requests == []

    _status, html = app.page("/setup")
    assert "API code -10003" in html
    assert "internal initialization failure" in html
    assert "IPC initialize failed at [path]" in html
    for secret in ("Private Terminal", "Never-Render-This", "55500123"):
        assert secret not in json.dumps(app.setup_result)
        assert secret not in html


def test_profile_save_drops_prior_live_authority_and_invokes_runtime_rebuilder(tmp_path: Path):
    class PriorLive:
        def __init__(self):
            self.stopped = []
            self.disconnected = []

        def summary(self):
            return {"armed": False, "next_signal_sends_real_order": False}

        def stop_session(self, *, reason, close):
            self.stopped.append((reason, close))

        def disconnect(self, *, reason):
            self.disconnected.append(reason)

    app, _fake, _settings_path = _app(tmp_path)
    prior = PriorLive()
    rebuilt: list[MT5Settings] = []
    fresh = object()
    app.live = prior

    def rebuild(settings: MT5Settings) -> None:
        rebuilt.append(settings)
        app.live = fresh

    app.setup_runtime_rebuilder = rebuild
    _select(app)

    status, _redirect, message = app.act(
        "connect", _form(app, setup_intent="save", mt5_password="")
    )

    assert int(status) == 303
    assert "saved" in message.lower()
    assert prior.stopped == [("setup_profile_changed", True)]
    assert prior.disconnected == ["setup_profile_changed"]
    assert len(rebuilt) == 1
    assert rebuilt[0].server == "Broker-Demo"
    assert app.live is fresh
    assert app.wizard.choices.confirmed is False


def test_profile_save_retires_every_idle_profile_bound_owner_before_rebuild(tmp_path: Path):
    class PriorLive:
        def __init__(self):
            self.invalidated = 0
            self.disconnected = []

        def summary(self):
            return {"armed": False, "next_signal_sends_real_order": False, "session_running": False}

        def invalidate_for_profile_replacement(self):
            self.invalidated += 1
            return True

        def disconnect(self, *, reason):
            self.disconnected.append(reason)

    class Runner:
        def __init__(self):
            self.closed = 0

        def view(self):
            return {"state": "STOPPED", "running": False, "positions": []}

        def close(self):
            self.closed += 1

    class Catalog:
        def __init__(self):
            self.stopped = 0

        def paper_view(self):
            return {"running": False, "snapshot": {"positions": []}}

        def view(self):
            return {"evaluation": {"running": False}}

        def stop(self):
            self.stopped += 1

    class Autopilot:
        def __init__(self):
            self.stopped = []

        def status(self):
            return {"state": "STOPPED", "running": False, "positions": [], "stored_book": {}}

        def stop(self, *, reason):
            self.stopped.append(reason)

    class ScalperPaper:
        def __init__(self):
            self.stopped = 0

        def status(self):
            return {"state": "STOPPED", "recovery": [], "open_positions": []}

        def stop(self):
            self.stopped += 1
            return {"ok": True}

    app, _fake, _settings_path = _app(tmp_path)
    prior = PriorLive()
    runner = Runner()
    catalog = Catalog()
    autopilot = Autopilot()
    scalper_paper = ScalperPaper()
    app.live = prior
    app.runner = runner
    app.catalog = catalog
    app.autopilot = autopilot
    app.scalper_paper = scalper_paper
    app.wizard.choose_symbols(("EURUSD",))
    app.wizard.reset_confirmation()
    observed_old_owners: list[tuple[object, object, object, object, object]] = []

    def rebuild(_settings: MT5Settings) -> None:
        observed_old_owners.append(
            (app.live, app.runner, app.catalog, app.autopilot, app.scalper_paper)
        )

    app.setup_runtime_rebuilder = rebuild
    _select(app)

    status, _redirect, message = app.act(
        "connect", _form(app, setup_intent="save", mt5_password="")
    )

    assert int(status) == 303
    assert "saved" in message.lower()
    assert prior.invalidated == 1
    assert prior.disconnected == ["setup_profile_changed"]
    assert runner.closed == 1
    assert catalog.stopped == 1
    assert autopilot.stopped == ["setup_profile_changed"]
    assert scalper_paper.stopped == 1
    assert observed_old_owners == [(None, None, None, None, None)]
    assert app.wizard.choices.selected_symbols == ()
    assert app.wizard.choices.confirmed is False


def test_profile_save_refuses_a_failed_authority_epoch_without_writing_settings(tmp_path: Path):
    class PriorLive:
        profile_retirement_reason = "profile_authority_epoch_unavailable"

        def summary(self):
            return {"armed": False, "next_signal_sends_real_order": False, "session_running": False}

        def invalidate_for_profile_replacement(self):
            return False

    app, _fake, settings_path = _app(tmp_path)
    app.live = PriorLive()
    _select(app)

    status, redirect, message = app.act(
        "connect", _form(app, setup_intent="save", mt5_password="")
    )

    assert int(status) == 409
    assert redirect == "/setup"
    assert app.setup_result == {
        "state": "refused",
        "reason": "profile_authority_epoch_unavailable",
    }
    assert "durably invalidated" in message.lower()
    assert "sqlite" not in message.lower()
    assert not settings_path.exists()


def test_profile_save_refuses_a_failed_authority_audit_without_writing_settings(tmp_path: Path):
    class PriorLive:
        profile_retirement_reason = "profile_authority_audit_unavailable"

        def summary(self):
            return {"armed": False, "next_signal_sends_real_order": False, "session_running": False}

        def invalidate_for_profile_replacement(self):
            return False

    app, _fake, settings_path = _app(tmp_path)
    app.live = PriorLive()
    _select(app)

    status, redirect, message = app.act(
        "connect", _form(app, setup_intent="save", mt5_password="")
    )

    assert int(status) == 409
    assert redirect == "/setup"
    assert app.setup_result == {
        "state": "refused",
        "reason": "profile_authority_audit_unavailable",
    }
    assert "audit log" in message.lower()
    assert "sqlite" not in message.lower()
    assert "launcher.sqlite3" not in message
    assert not settings_path.exists()


def test_profile_save_refuses_an_idle_runner_that_still_owns_paper_positions(tmp_path: Path):
    class RunnerWithBook:
        def __init__(self):
            self.closed = 0

        def view(self):
            return {"state": "STOPPED", "running": False, "positions": [{"id": "paper-1"}]}

        def close(self):
            self.closed += 1

    app, _fake, settings_path = _app(tmp_path)
    runner = RunnerWithBook()
    app.runner = runner
    _select(app)

    status, redirect, message = app.act(
        "connect", _form(app, setup_intent="save", mt5_password="")
    )

    assert int(status) == 409
    assert redirect == "/setup"
    assert "paper runner" in message.lower()
    assert runner.closed == 0
    assert not settings_path.exists()


def test_profile_write_rejects_password_keys_and_round_trips_nonsecret_fields(tmp_path: Path):
    settings = MT5Settings(
        terminal_path=_PATH,
        server="Broker-Demo",
        account_login=55500123,
    )
    result = write_settings_file(tmp_path / "profile.json", settings)
    assert result["server"] == "Broker-Demo"
    document = json.loads((tmp_path / "profile.json").read_text(encoding="utf-8"))
    assert {
        "terminal_path", "server", "account_login", "mode", "use_existing_session"
    } <= set(document)
    assert all("password" not in key.lower() for key in document)


def test_remember_password_requires_available_vault_before_login(tmp_path: Path):
    class UnavailableVault:
        def available(self):
            return False

    app, fake, settings_path = _app(tmp_path)
    app.setup_vault = UnavailableVault()
    _select(app)

    status, _redirect, message = app.act("connect", _form(app, remember_password="1"))

    assert int(status) == 303
    assert "vault" in message.lower()
    assert fake.login_calls == []
    assert settings_path.exists()
    assert _SECRET not in settings_path.read_text(encoding="utf-8")
    assert _SECRET not in message
