"""Account-scoped autonomous run-state isolation, using only temporary files."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from axiom_forex.brokers.mt5.identity import account_fingerprint
from axiom_forex.scalper.account_run_state import AccountRunStateError, AccountRunStates
from axiom_forex.scalper.live_autonomous import RUN_STATE_SCHEMA, STOPPED


OLD_LOGIN = 44112233
NEW_LOGIN = 55500123
OLD_SERVER = "Other-Broker"
NEW_SERVER = "Broker-Demo"


def _status(login: int, server: str):
    return SimpleNamespace(
        connected=True,
        terminal_connected=True,
        account_login=login,
        account_server=server,
    )


def _stopped_state(identity: dict[str, str]) -> dict[str, object]:
    return {
        "schema": RUN_STATE_SCHEMA,
        "mode": "LIVE",
        "state": STOPPED,
        "account_identity": {
            "server": identity["server"],
            "fingerprint": identity["fingerprint"],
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


def _write(path: Path, value: dict[str, object]) -> str:
    text = json.dumps(value, sort_keys=True)
    path.write_text(text, encoding="utf-8")
    return text


def test_account_scope_preserves_legacy_state_and_routes_another_account_to_an_opaque_path(tmp_path):
    legacy = tmp_path / "scalper_live_run.local.json"
    states = AccountRunStates(legacy)
    old = states.identity(_status(OLD_LOGIN, OLD_SERVER))
    new = states.identity(_status(NEW_LOGIN, NEW_SERVER))
    original = _write(legacy, _stopped_state(old))

    states.enable(old)

    assert states.path_for(old) == legacy
    target_path = states.path_for(new)
    assert target_path != legacy
    assert target_path.parent == legacy.parent
    assert target_path.name.startswith(legacy.name + ".account-")
    assert not target_path.exists()
    # Scope activation does not rewrite/migrate the old account's state and the
    # marker/file name contain only opaque derived material, never login/server.
    assert legacy.read_text(encoding="utf-8") == original
    marker = states.marker.read_text(encoding="ascii")
    assert str(OLD_LOGIN) not in marker
    assert str(NEW_LOGIN) not in marker
    assert OLD_SERVER not in marker
    assert NEW_SERVER not in marker

    _write(target_path, _stopped_state(new))
    assert states.path_for(new) == target_path
    assert account_fingerprint(NEW_LOGIN) == new["fingerprint"]


def test_account_scope_keeps_recased_server_identity_in_a_distinct_path(tmp_path):
    legacy = tmp_path / "scalper_live_run.local.json"
    states = AccountRunStates(legacy)
    old = states.identity(_status(OLD_LOGIN, OLD_SERVER))
    canonical = states.identity(_status(NEW_LOGIN, NEW_SERVER))
    recased = states.identity(_status(NEW_LOGIN, NEW_SERVER.lower()))
    _write(legacy, _stopped_state(old))
    states.enable(old)

    assert canonical["server"] != recased["server"]
    assert canonical["key"] != recased["key"]
    assert states.path_for(canonical) != states.path_for(recased)


def test_account_scope_refuses_legacy_recovery_or_unknown_journal_before_marker_creation(tmp_path):
    legacy = tmp_path / "scalper_live_run.local.json"
    states = AccountRunStates(legacy)
    old = states.identity(_status(OLD_LOGIN, OLD_SERVER))
    unresolved = _stopped_state(old)
    unresolved["state"] = "RUNNING"
    _write(legacy, unresolved)

    with pytest.raises(AccountRunStateError, match="account_run_recovery_required"):
        states.enable(old)
    assert not states.marker.exists()

    _write(legacy, _stopped_state(old))
    journal = legacy.with_name(legacy.name + ".mutations.sqlite3")
    journal.write_text("uninterpreted durable mutation evidence", encoding="utf-8")
    with pytest.raises(AccountRunStateError, match="account_run_state_journal_present"):
        states.enable(old)
    assert not states.marker.exists()


def test_account_scope_refuses_a_journal_without_its_scoped_state_file(tmp_path):
    legacy = tmp_path / "scalper_live_run.local.json"
    states = AccountRunStates(legacy)
    old = states.identity(_status(OLD_LOGIN, OLD_SERVER))
    new = states.identity(_status(NEW_LOGIN, NEW_SERVER))
    _write(legacy, _stopped_state(old))
    states.enable(old)
    target_path = states.path_for(new)
    target_path.with_name(target_path.name + ".mutations.sqlite3").write_text(
        "uninterpreted durable mutation evidence", encoding="utf-8"
    )

    with pytest.raises(AccountRunStateError, match="account_run_state_journal_present"):
        states.assert_all_resolved()


def test_account_scope_refuses_an_existing_target_file_with_another_identity(tmp_path):
    legacy = tmp_path / "scalper_live_run.local.json"
    states = AccountRunStates(legacy)
    old = states.identity(_status(OLD_LOGIN, OLD_SERVER))
    new = states.identity(_status(NEW_LOGIN, NEW_SERVER))
    _write(legacy, _stopped_state(old))
    states.enable(old)
    target_path = states.path_for(new)
    _write(target_path, _stopped_state(old))

    with pytest.raises(AccountRunStateError, match="scoped_account_identity_mismatch"):
        states.path_for(new)
