"""FakeMT5 regressions for saved review reuse and the one-action LIVE start."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from axiom_forex.config.mt5 import (
    MT5ExecutionMode,
    MT5Settings,
    MT5SettingsFileError,
    load_settings_file,
    mt5_settings_document,
    settings_from_document,
)
from axiom_forex.workstation.launch import _build_live_workflow, refresh_launch
from tests.test_live_workstation import form, make_stack, select_and_attach
from tests.test_starter_strategy import fake_with_rising_bars, guided_values, starter_profile


def _make_stock_stack(root: Path, fake: Any, profile: MT5Settings):
    root.mkdir(parents=True, exist_ok=True)
    stack = make_stack(root, fake=fake, profile=profile)
    stack._initial_live = stack.app.live
    stack.app.live = _build_live_workflow(stack.app, profile, root / "live-settings.json")

    def rebuild(replacement: MT5Settings) -> None:
        stack.app.live = _build_live_workflow(stack.app, replacement, root / "live-settings.json")
        stack.app.settings = replacement
        stack.app.settings_reason = ""
        stack.app.launch_refresh_attempted = False
        stack.app.launch_review = {}

    stack.app.setup_runtime_rebuilder = rebuild
    return stack


def _close_stock_stack(stack: Any) -> None:
    lives = [getattr(stack, "_initial_live", None), stack.app.live]
    seen: set[int] = set()
    for live in lives:
        if live is None or id(live) in seen:
            continue
        seen.add(id(live))
        try:
            live.stop_session(close=True)
        except Exception:
            pass
        try:
            if live.adapter.repository is not stack.repository:
                live.adapter.repository.close()
        except Exception:
            pass
    try:
        stack.app.wizard.session.disconnect()
    except Exception:
        pass
    stack.close()


@contextmanager
def _stock_stack(root: Path, fake: Any, profile: MT5Settings) -> Iterator[Any]:
    stack = _make_stock_stack(root, fake, profile)
    try:
        yield stack
    finally:
        _close_stock_stack(stack)


def _save_reviewed_profile(root: Path, fake: Any, *, require_binding: bool = True) -> MT5Settings:
    """Use the real guided form once, then return its persisted profile."""

    profile = starter_profile(mode=MT5ExecutionMode.OBSERVE_ONLY)
    with _stock_stack(root / "initial", fake, profile) as stack:
        def rebuild(replacement: MT5Settings) -> None:
            stack.app.live = _build_live_workflow(
                stack.app, replacement, root / "initial" / "mt5_settings.local.json"
            )
            stack.app.settings = replacement
            stack.app.settings_reason = ""
            # The real launcher resets this after a profile save.  Mirror that
            # boundary so this test exercises the next-launch path explicitly.
            stack.app.launch_refresh_attempted = False
            stack.app.launch_review = {}

        stack.app.setup_runtime_rebuilder = rebuild
        select_and_attach(stack)
        result = stack.app.act(
            "save-strategy",
            form(
                stack.app,
                **guided_values(mode="TRADING_ENABLED", trading_enabled="yes"),
            ),
        )
        assert result[0] == 303, result
        saved = load_settings_file(root / "initial" / "mt5_settings.local.json")
        assert saved is not None
        if require_binding:
            assert saved.reviewed_account
            assert saved.reviewed_spec_version
        else:
            assert saved.reviewed_account == {}
            assert saved.reviewed_spec_version == ""
        assert not stack.app.live.authorized
        assert not stack.app.live.armed
        assert not stack.app.live.execution_session_running()
        assert fake.login_calls == []
        assert fake.send_requests == []
        return saved


def _launch(root: Path, fake: Any, profile: MT5Settings):
    stack = _make_stock_stack(root / "launch", fake, profile)
    refresh_launch(stack.app)
    return stack


def test_saved_review_is_reused_and_one_start_live_action_runs_existing_gates(tmp_path: Path) -> None:
    fake = fake_with_rising_bars()
    saved = _save_reviewed_profile(tmp_path, fake)
    stack = _launch(tmp_path, fake, saved)
    try:
        app = stack.app
        assert app.wizard.session.connected
        assert app.live.connected if hasattr(app.live, "connected") else app.live.view()["connected"]
        assert not app.live.authorized
        assert not app.live.armed
        assert not app.live.execution_session_running()
        assert app.launch_review["facts_match"] is True
        view = app.live_view()
        assert view["quick_start"]["available"] is True
        assert [item["reason"] for item in view["blockers"]] == ["live_authorization_required"]
        assert fake.login_calls == []
        assert fake.send_requests == []

        status, html = app.page("/live")
        assert status == 200
        assert "Saved account and XAUUSD facts match" in html
        assert html.count('action="/actions/start-live"') == 1
        assert 'name="quick_start" value="1"' in html
        assert "Authorize LIVE" not in html
        assert "Arm broker authority" not in html

        # Keep the worker from polling so this test proves the Start transition
        # itself sends nothing; order submission is covered by the existing
        # FakeMT5 strategy tests with their own scripts.
        app.live.session.auto_poll = False
        status, _path, message = app.act("start-live", form(app, quick_start="1"))
        assert status == 303, message
        assert app.live.authorized
        assert app.live.armed
        assert app.live.execution_session_running()
        assert app.live.adapter.execution_active
        assert fake.login_calls == []
        assert fake.send_requests == []
    finally:
        _close_stock_stack(stack)


@pytest.mark.parametrize("changed_fact", ["account", "symbol"])
def test_launch_drift_blocks_start_and_never_falls_back_to_safe(tmp_path: Path, changed_fact: str) -> None:
    fake = fake_with_rising_bars()
    saved = _save_reviewed_profile(tmp_path, fake)
    if changed_fact == "account":
        fake.currency = "EUR"
    else:
        fake.symbols["XAUUSD"]["volume_max"] = 200.0
    stack = _launch(tmp_path, fake, saved)
    try:
        app = stack.app
        assert app.launch_review["facts_match"] is False
        view = app.live_view()
        assert view["quick_start"]["available"] is False
        assert not app.live.authorized
        assert not app.live.armed
        assert not app.live.execution_session_running()
        reasons = {item["reason"] for item in view["blockers"]}
        assert "live_authorization_required" in reasons
        assert (
            "strategy_saved_account_review_changed" in reasons
            if changed_fact == "account"
            else "strategy_broker_metadata_changed" in reasons
        )
        status, html = app.page("/live")
        assert status == 200
        assert "BLOCKED" in html
        assert '<button class="button danger" type="submit" disabled>Start execution</button>' in html
        assert "LIVE SAFE" not in html
        assert ">SAFE<" not in html
        assert fake.login_calls == []
        assert fake.send_requests == []
    finally:
        _close_stock_stack(stack)


def test_quick_start_rechecks_drift_before_authorizing(tmp_path: Path) -> None:
    fake = fake_with_rising_bars()
    saved = _save_reviewed_profile(tmp_path, fake)
    stack = _launch(tmp_path, fake, saved)
    try:
        app = stack.app
        assert app.live_view()["quick_start"]["available"] is True
        app.live.session.auto_poll = False
        fake.symbols["XAUUSD"]["volume_max"] = 200.0
        status, _path, _message = app.act("start-live", form(app, quick_start="1"))
        assert status == 409
        assert not app.live.authorized
        assert not app.live.armed
        assert not app.live.execution_session_running()
        assert fake.login_calls == []
        assert fake.send_requests == []
    finally:
        _close_stock_stack(stack)


def test_quick_start_checks_unresolved_orders_before_start(tmp_path: Path) -> None:
    fake = fake_with_rising_bars()
    saved = _save_reviewed_profile(tmp_path, fake)
    stack = _launch(tmp_path, fake, saved)
    try:
        app = stack.app
        app.live.session.auto_poll = False
        record = {
            "request_id": "fake-pending-order",
            "order_ticket": 41,
            "state": "ACCEPTED",
            "symbol": "XAUUSD",
            "account_fingerprint": app.live.account_fingerprint(),
        }
        app.live.adapter.account_orders = lambda: [dict(record)]
        current_view = app.live_view()
        assert current_view["quick_start"]["available"] is False
        assert "unresolved_order_present" in {
            item["reason"] for item in current_view["blockers"]
        }
        status, _path, _message = app.act("start-live", form(app, quick_start="1"))
        assert status == 409
        assert not app.live.authorized
        assert not app.live.armed
        assert not app.live.execution_session_running()
        assert fake.login_calls == []
        assert fake.send_requests == []
    finally:
        _close_stock_stack(stack)


@pytest.mark.parametrize("changed_fact", ["account", "symbol"])
def test_changed_facts_allow_a_fresh_guided_review(tmp_path: Path, changed_fact: str) -> None:
    fake = fake_with_rising_bars()
    saved = _save_reviewed_profile(tmp_path, fake)
    stack = _launch(tmp_path, fake, saved)
    try:
        app = stack.app
        if changed_fact == "account":
            fake.currency = "EUR"
        else:
            fake.symbols["XAUUSD"]["volume_max"] = 200.0
        # Refresh once more through the same read path used by the guided form;
        # the form submission is the explicit new review cycle.
        app.live.session.refresh_broker_review()
        assert app.live_view()["quick_start"]["available"] is False
        status, _path, message = app.act(
            "save-strategy",
            form(
                app,
                **guided_values(mode="TRADING_ENABLED", trading_enabled="yes"),
            ),
        )
        assert status == 303, message
        updated = load_settings_file(app.settings_path)
        assert updated is not None
        if changed_fact == "account":
            assert updated.reviewed_account["currency"] == "EUR"
        else:
            assert updated.reviewed_spec_version != saved.reviewed_spec_version
        assert app.live.session.operator_review_valid
        assert not app.live.authorized
        assert not app.live.armed
        assert not app.live.execution_session_running()
        assert fake.login_calls == []
        assert fake.send_requests == []
    finally:
        _close_stock_stack(stack)


def test_profile_without_saved_binding_still_requires_guided_review(tmp_path: Path) -> None:
    fake = fake_with_rising_bars()
    profile = starter_profile(mode=MT5ExecutionMode.TRADING_ENABLED)
    stack = _launch(tmp_path, fake, profile)
    try:
        app = stack.app
        assert app.wizard.session.connected
        assert app.launch_review["facts_match"] is False
        assert app.live_view()["quick_start"]["available"] is False
        assert "strategy_operator_review_required" in {
            item["reason"] for item in app.live_view()["blockers"]
        }
        assert not app.live.authorized
        assert not app.live.armed
        assert not app.live.execution_session_running()
        assert fake.login_calls == []
        assert fake.send_requests == []
    finally:
        _close_stock_stack(stack)


def test_matching_facts_do_not_bypass_trading_enablement(tmp_path: Path) -> None:
    fake = fake_with_rising_bars()
    saved = _save_reviewed_profile(tmp_path, fake)
    observe_only = replace(saved, mode=MT5ExecutionMode.OBSERVE_ONLY)
    stack = _launch(tmp_path, fake, observe_only)
    try:
        app = stack.app
        quick = app.live_view()["quick_start"]
        assert quick["matched"] is True
        assert quick["available"] is False
        status, html = app.page("/live")
        assert status == 200
        assert "BLOCKED" in html
        assert '<button class="button danger" type="submit" disabled>Start LIVE</button>' in html
        assert "Saved risk choices:" in html
        status, _path, _message = app.act("start-live", form(app, quick_start="1"))
        assert status == 409
        assert not app.live.authorized
        assert not app.live.armed
        assert not app.live.execution_session_running()
        assert fake.login_calls == []
        assert fake.send_requests == []
    finally:
        _close_stock_stack(stack)


def test_missing_required_account_field_saves_no_reusable_binding(tmp_path: Path) -> None:
    fake = fake_with_rising_bars()
    original_account_info = fake.account_info

    def without_trade_mode() -> SimpleNamespace:
        values = dict(vars(original_account_info()))
        values.pop("trade_mode")
        return SimpleNamespace(**values)

    fake.account_info = without_trade_mode
    saved = _save_reviewed_profile(tmp_path, fake, require_binding=False)
    assert saved.reviewed_account == {}
    assert saved.reviewed_spec_version == ""
    assert fake.login_calls == []
    assert fake.send_requests == []


def test_partial_review_binding_is_not_reused(tmp_path: Path) -> None:
    fake = fake_with_rising_bars()
    profile = replace(
        starter_profile(mode=MT5ExecutionMode.TRADING_ENABLED),
        reviewed_account={"fingerprint": "0123456789ab"},
        reviewed_spec_version="mt5-symbol-info-partial",
    )
    stack = _launch(tmp_path, fake, profile)
    try:
        assert stack.app.launch_review["facts_match"] is False
        assert stack.app.live_view()["quick_start"]["available"] is False
        assert "strategy_operator_review_required" in {
            item["reason"] for item in stack.app.live_view()["blockers"]
        }
        assert fake.login_calls == []
        assert fake.send_requests == []
    finally:
        _close_stock_stack(stack)


def test_unknown_review_binding_field_is_refused() -> None:
    document = mt5_settings_document(starter_profile())
    document["reviewed_account"] = {"password": "not-allowed"}
    with pytest.raises(MT5SettingsFileError):
        settings_from_document(document)
