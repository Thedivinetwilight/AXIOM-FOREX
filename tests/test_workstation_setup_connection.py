"""Focused coverage for Setup's selected-terminal attach/confirm boundary.

Every test injects ``FakeMT5`` and temporary files only. The flow must use the
account that is already open in the selected terminal: no browser credentials,
no MT5 login call, no account switch, and no order request.
"""

from __future__ import annotations

import json
from pathlib import Path

from axiom_forex.config.mt5 import MT5Settings, write_settings_file
from axiom_forex.facade import build_fixture_platform
from axiom_forex.workstation.app import CREDENTIAL_FIELDS, POST_ACTIONS, WorkstationApp
from axiom_forex.workstation.probes import probe_environment
from axiom_forex.workstation.session import ObservationSession, locked_session, session_from_settings
from axiom_forex.workstation.setup import SetupWizard
from tests.fake_mt5 import FakeMT5

_PATH = "C:/Terminal/terminal64.exe"
_PID = 4200
_LOGIN = 55500123
_SERVER = "Broker-Demo"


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


def _app(
    tmp_path: Path,
    fake: FakeMT5 | None = None,
    *,
    existing: MT5Settings | None = None,
    processes=_processes,
) -> tuple[WorkstationApp, FakeMT5, Path]:
    fake = fake or FakeMT5(terminal_path=_PATH, terminal_pid=_PID)
    settings_path = tmp_path / "mt5_settings.local.json"
    if existing is None:
        session = locked_session("no_settings_document")
    else:
        write_settings_file(settings_path, existing)
        session = session_from_settings(
            existing, module=fake, process_lister=processes
        )
    wizard = SetupWizard(environment=_environment(existing), session=session)
    app = WorkstationApp(
        wizard=wizard,
        platform=build_fixture_platform(),
        settings=existing,
        settings_path=settings_path,
        setup_source_factory=lambda settings: session_from_settings(
            settings,
            module=fake,
            process_lister=processes,
        ).source,
        terminal_process_lister=processes,
    )
    return app, fake, settings_path


def _select(app: WorkstationApp, *, processes=_processes) -> None:
    # Setup renders an opaque browser token rather than a raw pid/path key.
    candidates = tuple(app.terminal_choice_view()["candidates"])
    assert len(candidates) == 1
    status, redirect, _ = app.act(
        "select-terminal", {"nonce": [app.nonce], "terminal_key": [candidates[0]["key"]]}
    )
    assert int(status) == 303
    assert redirect == "/setup"


def _attach_form(app: WorkstationApp, **extra: str) -> dict[str, list[str]]:
    form = {"nonce": [app.nonce], "setup_intent": ["attach"]}
    form.update({key: [value] for key, value in extra.items()})
    return form


def _confirm_form(app: WorkstationApp, **extra: str) -> dict[str, list[str]]:
    form = {
        "nonce": [app.nonce],
        "setup_intent": ["confirm"],
        "attach_confirmation": ["1"],
    }
    form.update({key: [value] for key, value in extra.items()})
    return form


def _attach(app: WorkstationApp) -> tuple[int, str, str]:
    return app.act("connect", _attach_form(app))


def _confirm(app: WorkstationApp) -> tuple[int, str, str]:
    return app.act("connect", _confirm_form(app))


def test_setup_renders_attach_only_without_browser_identity_or_password_fields(tmp_path: Path):
    app, _fake, _path = _app(tmp_path)
    status, html = app.page("/setup")
    assert int(status) == 200
    for field in (
        "mt5_server",
        "mt5_account_number",
        "mt5_profile_mode",
        "mt5_password",
        "remember_password",
    ):
        assert f"name='{field}'" not in html
    assert "type='password'" not in html
    assert "Connect to the account already open in MT5" in html
    assert "setup_intent" in html

    status, start = app.page("/")
    assert int(status) == 200
    assert "name='mt5_password'" not in start
    assert "Open MT5 attachment" in start


def test_setup_uses_an_opaque_terminal_selection_token_without_exposing_paths(tmp_path: Path):
    app, fake, _path = _app(tmp_path)

    choice = app.terminal_choice_view()
    serialized = json.dumps(choice)
    token = choice["candidates"][0]["key"]
    assert _PATH not in serialized
    assert "c:/terminal/terminal64.exe" not in serialized.lower()
    assert token.startswith("terminal-")
    assert _PATH not in app.page("/setup")[1]

    # A raw pid/path key is not a supported browser form value and cannot trigger
    # a terminal call. Only the process-lifetime opaque token can select it.
    status, redirect, message = app.act(
        "select-terminal", {"nonce": [app.nonce], "terminal_key": ["c:/terminal/terminal64.exe#4200"]}
    )
    assert int(status) == 409
    assert redirect == "/setup"
    assert "mt5_terminal_not_listed" in message
    assert fake.initialize_calls == []


def test_every_credential_field_is_refused_including_retired_setup_fields(tmp_path: Path):
    app, fake, settings_path = _app(tmp_path)
    for name in sorted(CREDENTIAL_FIELDS):
        status, redirect, message = app.act(
            "connect", {"nonce": [app.nonce], name: ["never-read"]}
        )
        assert int(status) == 400, name
        assert redirect == "/setup"
        assert "never-read" not in message
    status, redirect, message = app.act(
        "connect", _attach_form(app, mt5_server="Broker-Demo")
    )
    assert int(status) == 400
    assert redirect == "/setup"
    assert "server" in message.lower()
    assert fake.initialize_calls == []
    assert fake.login_calls == []
    assert not settings_path.exists()


def test_namespaced_retired_password_material_is_refused_by_every_action(tmp_path: Path):
    app, _fake, _path = _app(tmp_path)
    for action in sorted(POST_ACTIONS):
        status, redirect, message = app.act(
            action, {"nonce": [app.nonce], "mt5_password": ["never-read"]}
        )
        assert int(status) == 400, action
        assert redirect == "/setup"
        assert "never-read" not in message


def test_attach_reads_only_the_existing_terminal_identity_and_requires_confirmation(tmp_path: Path):
    app, fake, settings_path = _app(tmp_path)
    _select(app)

    status, redirect, message = _attach(app)

    assert int(status) == 303
    assert redirect == "/setup"
    assert "explicitly confirm" in message.lower()
    assert not settings_path.exists()
    assert app.wizard.session.connected is False
    assert app.setup_result == {"state": "attached", "reason": "identity_observed"}
    assert fake.login_calls == []
    assert fake.send_requests == []
    assert fake.initialize_calls

    view = app.mt5_setup_view()
    assert view["confirmation_required"] is True
    assert view["pending_identity"] == {
        "server": _SERVER,
        "account": "••••0123",
        "terminal": "MT5 4200 — Terminal MetaTrader 5",
        "selected": True,
    }
    payload = json.dumps(view)
    assert str(_LOGIN) not in payload

    _status, html = app.page("/setup")
    assert "attach_confirmation" in html
    assert "Confirm observed identity and save profile" in html
    assert str(_LOGIN) not in html
    assert "••••0123" in html


def test_confirmation_checkbox_is_required_before_any_profile_write(tmp_path: Path):
    app, fake, settings_path = _app(tmp_path)
    _select(app)
    _attach(app)

    bypass_status, bypass_redirect, bypass_message = app.act(
        "connect", {"nonce": [app.nonce]}
    )
    assert int(bypass_status) == 409
    assert bypass_redirect == "/setup"
    assert "will not bypass" in bypass_message.lower()

    status, redirect, message = app.act(
        "connect", {"nonce": [app.nonce], "setup_intent": ["confirm"]}
    )

    assert int(status) == 409
    assert redirect == "/setup"
    assert "explicit identity confirmation" in message.lower()
    assert not settings_path.exists()
    assert app.wizard.session.connected is False
    assert fake.login_calls == []
    assert fake.send_requests == []


def test_attach_then_confirm_persists_only_terminal_reported_nonsecret_profile(tmp_path: Path):
    app, fake, settings_path = _app(tmp_path)
    _select(app)
    _attach(app)

    status, redirect, message = _confirm(app)

    assert int(status) == 303
    assert redirect == "/setup"
    assert "connected to the account already open" in message.lower()
    assert app.wizard.session.connected is True
    assert fake.login_calls == []
    assert fake.send_requests == []
    assert app.mode_view()["paper"] is True
    assert app.mode_view()["live_effective"] is False

    document = json.loads(settings_path.read_text(encoding="utf-8"))
    assert {
        "account_login": _LOGIN,
        "mode": "OBSERVE_ONLY",
        "server": _SERVER,
        "terminal_path": _PATH,
        "use_existing_session": True,
    }.items() <= document.items()
    assert "password" not in document
    assert app.settings is not None
    assert app.settings.account_login == _LOGIN
    assert app.setup_result["state"] == "connected"
    assert app.setup_pending_attach is None

    _status, html = app.page("/setup")
    assert str(_LOGIN) not in html
    assert "••••0123" in html
    assert "type='password'" not in html


def test_saved_profile_mismatch_is_refused_without_overwrite_or_login(tmp_path: Path):
    saved = MT5Settings(
        terminal_path=_PATH,
        server="Expected-Broker",
        account_login=44112233,
    )
    fake = FakeMT5(
        account_login=_LOGIN,
        account_server=_SERVER,
        terminal_path=_PATH,
        terminal_pid=_PID,
    )
    app, fake, settings_path = _app(tmp_path, fake, existing=saved)
    original = settings_path.read_bytes()
    _select(app)

    status, redirect, message = _attach(app)

    assert int(status) == 409
    assert redirect == "/setup"
    assert "inside metatrader 5" in message.lower()
    assert "did not overwrite" in message.lower()
    assert settings_path.read_bytes() == original
    assert app.settings == saved
    assert app.wizard.session.connected is False
    assert app.setup_result["reason"] == "mt5_saved_identity_mismatch"
    assert fake.login_calls == []
    assert fake.send_requests == []
    assert str(_LOGIN) not in json.dumps(app.mt5_setup_view())


def test_saved_matching_profile_requires_confirm_but_is_never_rewritten(tmp_path: Path):
    saved = MT5Settings(terminal_path=_PATH, server=_SERVER, account_login=_LOGIN)
    app, fake, settings_path = _app(tmp_path, existing=saved)
    original = settings_path.read_bytes()
    _select(app)

    status, _, _ = _attach(app)
    assert int(status) == 303
    assert app.wizard.session.connected is False
    status, redirect, message = _confirm(app)

    assert int(status) == 303
    assert redirect == "/setup"
    assert "saved profile was not changed" in message.lower()
    assert settings_path.read_bytes() == original
    assert app.settings == saved
    assert app.wizard.session.connected is True
    assert fake.login_calls == []
    assert fake.send_requests == []


def test_confirmation_refuses_account_drift_without_saving(tmp_path: Path):
    app, fake, settings_path = _app(tmp_path)
    _select(app)
    status, _, _ = _attach(app)
    assert int(status) == 303

    fake.account_login = 99887766
    fake.account_server = "Other-Broker"
    status, redirect, message = _confirm(app)

    assert int(status) == 409
    assert redirect == "/setup"
    assert "identity changed" in message.lower()
    assert not settings_path.exists()
    assert app.wizard.session.connected is False
    assert app.setup_result["reason"] == "mt5_attach_identity_changed"
    assert fake.login_calls == []
    assert fake.send_requests == []
    assert "99887766" not in json.dumps(app.mt5_setup_view())


def test_attach_rechecks_process_binding_after_initialize_and_refuses_new_same_path_process(tmp_path: Path):
    rows = [(_PID, _PATH)]

    class ProcessDriftFake(FakeMT5):
        def initialize(self, path, **kwargs):
            result = super().initialize(path, **kwargs)
            rows.append((_PID + 1, path))
            return result

    processes = lambda: tuple(rows)
    fake = ProcessDriftFake(terminal_path=_PATH, terminal_pid=_PID)
    app, fake, settings_path = _app(tmp_path, fake, processes=processes)
    _select(app, processes=processes)

    status, redirect, message = _attach(app)

    assert int(status) == 409
    assert redirect == "/setup"
    assert "mt5_terminal_ambiguous" in message
    assert not settings_path.exists()
    assert app.wizard.session.connected is False
    assert app.setup_result["reason"] == "mt5_terminal_ambiguous"
    assert fake.initialize_calls
    assert fake.login_calls == []
    assert fake.send_requests == []


def test_attach_refuses_initialize_failure_with_only_sanitized_diagnostic(tmp_path: Path):
    fake = FakeMT5(terminal_path=_PATH, terminal_pid=_PID)
    fake.initialize_result = False
    fake.last_error_value = (
        -10003,
        r"IPC initialize failed at C:\\Private Terminal\\terminal64.exe password=Never-Render-This account=55500123",
    )
    app, fake, settings_path = _app(tmp_path, fake)
    _select(app)

    status, redirect, message = _attach(app)

    assert int(status) == 409
    assert redirect == "/setup"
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
    assert not settings_path.exists()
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


def test_profile_confirmation_drops_prior_live_authority_and_invokes_runtime_rebuilder(tmp_path: Path):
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

    app, fake, _settings_path = _app(tmp_path)
    prior = PriorLive()
    rebuilt: list[MT5Settings] = []
    fresh = object()
    app.live = prior

    def rebuild(settings: MT5Settings) -> None:
        rebuilt.append(settings)
        app.live = fresh

    app.setup_runtime_rebuilder = rebuild
    _select(app)
    _attach(app)

    status, _redirect, message = _confirm(app)

    assert int(status) == 303
    assert "connected" in message.lower()
    assert prior.stopped == [("setup_profile_changed", True)]
    assert prior.disconnected == ["setup_profile_changed"]
    assert len(rebuilt) == 1
    assert rebuilt[0].server == _SERVER
    assert app.live is fresh
    assert app.wizard.choices.confirmed is False
    assert fake.login_calls == []


def test_profile_confirmation_retires_every_idle_profile_bound_owner_before_rebuild(tmp_path: Path):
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

    app, fake, _settings_path = _app(tmp_path)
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
    _attach(app)

    status, _redirect, message = _confirm(app)

    assert int(status) == 303
    assert "connected" in message.lower()
    assert prior.invalidated == 1
    assert prior.disconnected == ["setup_profile_changed"]
    assert runner.closed == 1
    assert catalog.stopped == 1
    assert autopilot.stopped == ["setup_profile_changed"]
    assert scalper_paper.stopped == 1
    assert observed_old_owners == [(None, None, None, None, None)]
    assert app.wizard.choices.selected_symbols == ()
    assert app.wizard.choices.confirmed is False
    assert fake.login_calls == []


def test_profile_confirmation_refuses_failed_authority_epoch_without_writing_settings(tmp_path: Path):
    class PriorLive:
        profile_retirement_reason = "profile_authority_epoch_unavailable"

        def summary(self):
            return {"armed": False, "next_signal_sends_real_order": False, "session_running": False}

        def invalidate_for_profile_replacement(self):
            return False

    app, fake, settings_path = _app(tmp_path)
    app.live = PriorLive()
    _select(app)
    _attach(app)

    status, redirect, message = _confirm(app)

    assert int(status) == 409
    assert redirect == "/setup"
    assert app.setup_result == {
        "state": "refused",
        "reason": "profile_authority_epoch_unavailable",
    }
    assert "durably invalidated" in message.lower()
    assert "sqlite" not in message.lower()
    assert not settings_path.exists()
    assert fake.login_calls == []


def test_profile_confirmation_refuses_idle_runner_with_paper_positions(tmp_path: Path):
    class RunnerWithBook:
        def __init__(self):
            self.closed = 0

        def view(self):
            return {"state": "STOPPED", "running": False, "positions": [{"id": "paper-1"}]}

        def close(self):
            self.closed += 1

    app, fake, settings_path = _app(tmp_path)
    runner = RunnerWithBook()
    app.runner = runner
    _select(app)
    _attach(app)

    status, redirect, message = _confirm(app)

    assert int(status) == 409
    assert redirect == "/setup"
    assert "paper runner" in message.lower()
    assert runner.closed == 0
    assert not settings_path.exists()
    assert fake.login_calls == []


def test_profile_write_rejects_password_keys_and_round_trips_nonsecret_fields(tmp_path: Path):
    settings = MT5Settings(
        terminal_path=_PATH,
        server=_SERVER,
        account_login=_LOGIN,
    )
    result = write_settings_file(tmp_path / "profile.json", settings)
    assert result["server"] == _SERVER
    document = json.loads((tmp_path / "profile.json").read_text(encoding="utf-8"))
    assert {
        "terminal_path", "server", "account_login", "mode", "use_existing_session"
    } <= set(document)
    assert all("password" not in key.lower() for key in document)


def test_retired_setup_account_switch_route_never_touches_mt5(tmp_path: Path):
    app, fake, _settings_path = _app(tmp_path)
    status, redirect, message = app.act(
        "switch-configured-account",
        {"nonce": [app.nonce], "switch_confirmation": ["anything"]},
    )
    assert int(status) == 409
    assert redirect == "/setup"
    assert "inside metatrader 5" in message.lower()
    assert fake.initialize_calls == []
    assert fake.login_calls == []
    assert fake.send_requests == []
