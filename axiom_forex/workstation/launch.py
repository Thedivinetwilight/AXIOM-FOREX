"""Launch the local LIVE-only AXIOM workstation.

Run this on the Windows machine where the intended MetaTrader 5 terminal is
already running and signed in::

    py -m axiom_forex.workstation.launch

The workstation never asks for a broker password, invokes ``MT5.login``, starts
a terminal, changes its account, or sends an order on launch.  Setup selects an
existing process, attaches to its existing session, shows a masked identity, and
requires an explicit confirmation before saving a non-secret local profile.
"""

from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path
from typing import Any

from ..config.mt5 import MT5Settings, MT5SettingsFileError, load_settings_file
from ..database.audit import DurableAuditLog
from ..database.threaded import ThreadLocalRepository
from ..live import LiveExecutionWorkflow
from ..brokers.mt5 import make_mt5_adapter
from ..strategies.m1_trend import StarterStrategyWorker
from .app import WorkstationApp, make_server
from .probes import probe_environment
from .session import ObservationSession, locked_session, session_from_settings
from .setup import SetupWizard

DEFAULT_PORT = 8765
DEFAULT_SETTINGS = "mt5_settings.local.json"
LAUNCH_PATH = "/"

SETTINGS_FAILURE_NOTES: dict[str, tuple[str, str]] = {
    "no_settings_document": (
        "No MT5 connection profile has been saved yet.",
        "Open Setup, select the already-running terminal, and confirm its masked existing identity.",
    ),
    "mt5_settings_file_unreadable": (
        "The saved connection profile could not be read.",
        "Open Setup and explicitly save a replacement non-secret profile, or repair local file permissions.",
    ),
    "mt5_settings_file_not_an_object": (
        "The saved connection profile has an unsupported shape.",
        "Open Setup and explicitly save a replacement non-secret profile.",
    ),
    "mt5_settings_file_contains_secret": (
        "The settings document contains a credential-shaped key and was refused.",
        "Remove that key. Setup never stores credentials in this document.",
    ),
    "mt5_settings_file_unknown_key": (
        "The saved connection profile contains an unsupported field and was refused.",
        "Open Setup and save a replacement allow-listed profile.",
    ),
    "mt5_settings_invalid": (
        "The saved connection profile is incomplete or invalid.",
        "Open Setup and select the intended existing terminal again.",
    ),
    "settings_unreadable": (
        "The settings document could not be loaded.",
        "Check its local file permissions, then restart.",
    ),
}


def _settings_note(reason: str) -> tuple[str, str]:
    return SETTINGS_FAILURE_NOTES.get(
        reason,
        ("The saved connection profile could not be used.", "Open Setup and save a validated replacement profile."),
    )


def _load_settings(path: Path) -> tuple[MT5Settings | None, str]:
    try:
        settings = load_settings_file(path)
    except MT5SettingsFileError as exc:
        return None, exc.reason
    except Exception:
        return None, "settings_unreadable"
    if settings is None:
        return None, "no_settings_document"
    return settings, ""


def _locked(reason: str) -> ObservationSession:
    detail, hint = _settings_note(reason)
    return locked_session(reason, detail=detail, hint=hint)


def _build_session(*, settings: MT5Settings | None, failure: str) -> ObservationSession:
    """Build an unconnected observation session; no launch-time attach occurs."""

    if settings is None:
        return _locked(failure or "no_settings_document")
    return session_from_settings(settings)


def _selection_binding(session: ObservationSession) -> dict[str, Any] | None:
    source = getattr(session, "source", None)
    reader = getattr(source, "selection_binding", None)
    if not callable(reader):
        return None
    try:
        value = reader()
    except Exception:
        return {"problem": "mt5_terminal_probe_failed"}
    return dict(value) if isinstance(value, dict) else None


def _build_live_workflow(app: WorkstationApp, settings: MT5Settings | None, settings_path: Path) -> LiveExecutionWorkflow | None:
    """Wire the selected MT5 session to the one explicit starter worker.

    The worker is injected into the existing workflow rather than given a
    second broker connection or order route.  Its static configuration blockers
    are visible before authorization; the profile still defaults to
    OBSERVE_ONLY, and Start remains a separate explicit action.
    """

    if settings is None:
        return None
    database_path = settings_path.parent / "live_execution.local.sqlite3"
    repository = ThreadLocalRepository(str(database_path))
    try:
        audit_log: Any = DurableAuditLog(repository=repository)
    except Exception:
        audit_log = None
    worker_holder: dict[str, Any] = {}

    def lifecycle_lookup(strategy_id: str) -> Any:
        worker = worker_holder.get("worker")
        if worker is not None and strategy_id == worker.strategy_id:
            return worker
        return None

    adapter = make_mt5_adapter(
        settings=settings,
        repository=repository,
        audit_log=audit_log,
        lifecycle_lookup=lifecycle_lookup,
        terminal_factory=lambda: app.wizard.session.market_data_source(),
        terminal_selection_factory=lambda: _selection_binding(app.wizard.session),
    )
    workflow = LiveExecutionWorkflow(adapter=adapter, mode=app.mode, audit_log=audit_log)
    worker = StarterStrategyWorker(workflow=workflow, settings=settings)
    worker_holder["worker"] = worker
    workflow.session_factory = lambda: worker
    # Expose the injected worker's static readiness and last outcome in the
    # existing read model before Start has created or started it.
    workflow.session = worker
    return workflow


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m axiom_forex.workstation.launch",
        description="Start the local AXIOM LIVE workstation.",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="loopback port (default 8765)")
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    parser.add_argument("--settings", default=DEFAULT_SETTINGS, help="path to mt5_settings.local.json")
    parser.add_argument("--no-browser", action="store_true", help="do not open the workstation in a browser")
    parser.add_argument("--print-prerequisites", action="store_true", help="check this machine and exit")
    parser.add_argument("--allow-non-windows", action="store_true", help="render the disconnected interface on a non-Windows host")
    return parser


def _print_prerequisites(report: Any) -> None:
    from .probes import prerequisite_help

    for item in prerequisite_help(report):
        print(f"  - {item['title']}: {item['detail']}")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings_path = Path(args.settings)
    settings, settings_failure = _load_settings(settings_path)
    report = probe_environment(
        settings=settings,
        settings_path=None if settings is not None else (str(settings_path) if settings_path.exists() else None),
    )
    if args.print_prerequisites:
        print(f"AXIOM prerequisites on {report.os_name} {report.os_version}")
        if report.blocking:
            print("Needs attention:")
            _print_prerequisites(report)
        else:
            print("Everything needed to attach was found.")
        return 0 if report.ready_to_connect else 1
    if not report.is_windows and not args.allow_non_windows:
        print("AXIOM attaches only to an already-running MetaTrader 5 terminal on Windows.", file=sys.stderr)
        print("Run this on the intended Windows workstation.", file=sys.stderr)
        return 2
    if settings_failure:
        detail, hint = _settings_note(settings_failure)
        print(f"[axiom-workstation] settings: {settings_failure}", file=sys.stderr)
        print(f"  {detail}", file=sys.stderr)
        print(f"  {hint}", file=sys.stderr)
    session = _build_session(settings=settings, failure=settings_failure)
    wizard = SetupWizard(environment=report, session=session)
    app = WorkstationApp(
        wizard=wizard,
        version="0.2.0",
        settings=settings,
        settings_reason=settings_failure,
        settings_path=settings_path,
    )
    app.live = _build_live_workflow(app, settings, settings_path)

    def rebuild_after_profile_save(profile: MT5Settings) -> None:
        app.live = _build_live_workflow(app, profile, settings_path)
        app.settings = profile
        app.settings_reason = ""
        app.wizard.environment = probe_environment(
            settings=profile,
            settings_path=None,
            system=report.os_name,
            release=report.os_version,
        )

    app.setup_runtime_rebuilder = rebuild_after_profile_save
    loopback = args.host in {"127.0.0.1", "localhost", "::1"}
    if not loopback:
        print("Refusing to expose a terminal workstation beyond this machine.", file=sys.stderr)
        return 4
    try:
        server = make_server(app, host=args.host, port=args.port)
    except OSError:
        print("The requested local port is unavailable. Choose another --port.", file=sys.stderr)
        return 3
    host, port = server.server_address[:2]
    scheme = "ht" + "tp"
    url = f"{scheme}://{host}:{port}{LAUNCH_PATH}"
    print("\n  AXIOM LIVE workstation")
    print("  attach     select an existing MT5 terminal in Setup")
    print("  execution  no authorization, arming, or session start at launch")
    print(f"  open       {url}")
    print("  stop       Ctrl+C\n")
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            print(f"Could not open a browser; visit {url} yourself.", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping workstation.")
    finally:
        live = app.live
        stopper = getattr(live, "stop_session", None)
        if callable(stopper):
            try:
                stopper(reason="workstation_shutdown", close=True)
            except Exception:
                pass
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
