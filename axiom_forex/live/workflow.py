"""LIVE-only execution lifecycle.

The workstation gives this controller an already-created MT5 adapter.  The
controller does not discover terminals, read credentials, invoke ``MT5.login``,
switch accounts, or create a local fill.  Its state machine is deliberately
small and explicit:

``attached`` -> ``authorized`` -> ``armed`` -> ``running``

Authorization, arming, and Start are operator actions.  Attaching may be a
read-only saved-profile launch refresh; it cannot authorize or submit an order.
Authorization cannot submit an order; arming asks the adapter to validate the
terminal/account but still sends nothing; only a separately started, injected
execution session can submit through the adapter.  No session is constructed
automatically.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from .approval import LiveApprovalGate, LiveApprovalDecision, LiveOrderIntent
from .audit import sanitize_audit_value
from ..execution.mode_router import ExecutionRouter, LiveRouteRefused

from axiom_forex.workstation.mode import LIVE_CONFIRMATION_PHRASE

ARM_CONFIRMATION_PHRASE = LIVE_CONFIRMATION_PHRASE


@dataclass(frozen=True)
class ReadinessBlocker:
    """A stable, redacted reason that a LIVE transition is unavailable."""

    reason: str
    message: str
    hint: str = ""

    def view(self) -> dict[str, str]:
        return {"reason": self.reason, "message": self.message, "hint": self.hint}


@dataclass(frozen=True)
class WorkflowResult:
    ok: bool
    reason: str
    message: str
    blockers: tuple[ReadinessBlocker, ...] = ()

    def view(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "message": self.message,
            "blockers": [item.view() for item in self.blockers],
        }


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _safe_status(adapter: Any) -> dict[str, Any]:
    if adapter is None:
        return {}
    try:
        value = adapter.status()
    except Exception:
        return {}
    return dict(value) if isinstance(value, Mapping) else {}


def _session_view(session: Any) -> dict[str, Any]:
    if session is None:
        return {}
    reader = getattr(session, "view", None)
    if not callable(reader):
        return {}
    try:
        value = reader()
    except Exception:
        return {}
    return dict(value) if isinstance(value, Mapping) else {}


def _session_running(session: Any) -> bool:
    """Require an injected session to expose a positive running fact.

    A successful ``start()`` return alone is not lasting broker authority. This
    rejects a worker that subsequently stopped, failed to start, or cannot state
    whether it is running. It performs no broker or terminal operation.
    """

    if session is None:
        return False
    view = _session_view(session)
    if "running" in view:
        return bool(view.get("running"))
    return bool(getattr(session, "running", False))


class LiveExecutionWorkflow:
    """Coordinates explicit LIVE authorization, arming, and session start.

    ``session_factory`` is intentionally injected by an embedding deployment.  A
    factory may create a strategy/venue worker, but this controller never
    discovers or selects one.  Without a factory the workstation remains fully
    usable for attach/readiness review while Start reports a precise blocker.
    """

    def __init__(
        self,
        *,
        adapter: Any = None,
        mode: Any = None,
        session_factory: Callable[[], Any] | None = None,
        audit_log: Any = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.adapter = adapter
        self.mode = mode
        self.session_factory = session_factory
        self.audit_log = audit_log
        self.clock = clock or _utc_now
        self.session: Any = None
        self._review_hook_error: ReadinessBlocker | None = None
        self.last_result: dict[str, Any] = {}
        self.profile_retirement_reason = ""
        self._armed_at: datetime | None = None
        #: The adapter must hold an identity-bound execution gate.  An adapter
        #: that cannot bind this workflow remains reviewable but never startable;
        #: otherwise an armed adapter could be called directly before Start.
        self._execution_gate_bound = False
        self._execution_gate_reason = ""
        self._execution_router_bound = False
        self._execution_router_reason = ""
        #: The one approved mutation path owned by this workflow. It has no
        #: fallback route and does not start a session or submit by itself.
        self.router: ExecutionRouter | None = None
        self.approval_gate = LiveApprovalGate(self, audit_log=audit_log)
        binder = getattr(adapter, "bind_execution_controller", None)
        if adapter is not None and callable(binder):
            try:
                binder(self)
                self._execution_gate_bound = True
            except Exception:
                self._execution_gate_reason = "live_execution_gate_unavailable"
        elif adapter is not None:
            self._execution_gate_reason = "live_execution_gate_unavailable"
        if adapter is not None and self._execution_gate_bound:
            self.router = ExecutionRouter(
                mode=self.mode,
                live=adapter,
                audit=audit_log,
                session_active=self.execution_session_running,
            )
            route_binder = getattr(adapter, "bind_execution_router", None)
            if callable(route_binder):
                try:
                    route_binder(self.router)
                    self._execution_router_bound = True
                except Exception:
                    self._execution_router_reason = "live_execution_route_unavailable"
            else:
                self._execution_router_reason = "live_execution_route_unavailable"

    # -- non-mutating read model ---------------------------------------

    def account_fingerprint(self) -> str:
        adapter = self.adapter
        getter = getattr(adapter, "account_fingerprint", None)
        if not callable(getter):
            return ""
        try:
            return str(getter() or "")
        except Exception:
            return ""

    @property
    def armed(self) -> bool:
        return bool(getattr(self.adapter, "armed", False))

    @property
    def authorized(self) -> bool:
        return bool(getattr(self.mode, "live_effective", False))

    def execution_session_running(self) -> bool:
        """Whether the injected session currently reports itself running."""

        return _session_running(self.session)

    def _injected_session_blockers(self) -> tuple[ReadinessBlocker, ...]:
        """Read optional static blockers from an injected execution session.

        A worker can therefore expose configuration and latched-stop blockers
        before Start without the workflow constructing or starting that worker.
        Existing injected sessions without this optional hook are unchanged.
        """

        session = self.session
        reader = getattr(session, "readiness_blockers", None)
        if not callable(reader):
            return ()
        try:
            values = reader()
        except Exception:
            return (
                ReadinessBlocker(
                    "execution_session_readiness_unavailable",
                    "The execution session could not report its readiness.",
                    "Repair the injected session before authorization or Start.",
                ),
            )
        result: list[ReadinessBlocker] = []
        for value in values or ():
            if not isinstance(value, Mapping):
                continue
            result.append(
                ReadinessBlocker(
                    str(value.get("reason") or "execution_session_blocked"),
                    str(value.get("message") or "The execution session is not ready."),
                    str(value.get("hint") or ""),
                )
            )
        return tuple(result)

    def readiness(self, *, include_authorization: bool = True) -> tuple[ReadinessBlocker, ...]:
        """Read all readiness facts without connecting, arming, or submitting."""

        blockers: list[ReadinessBlocker] = list(self._injected_session_blockers())
        if self._review_hook_error is not None:
            blockers.append(self._review_hook_error)
        adapter = self.adapter
        if adapter is None:
            blockers.append(
                ReadinessBlocker(
                    "live_adapter_unavailable",
                    "No LIVE adapter is wired for this workstation.",
                    "Attach a deployment-approved LIVE execution adapter before starting execution.",
                )
            )
            return tuple(blockers)
        if not self._execution_gate_bound:
            blockers.append(
                ReadinessBlocker(
                    self._execution_gate_reason or "live_execution_gate_unavailable",
                    "The LIVE adapter does not expose the required Start-gated order boundary.",
                    "Repair the approved execution wiring. AXIOM will not authorize or start an adapter that could submit before Start.",
                )
            )
        if not self._execution_router_bound:
            blockers.append(
                ReadinessBlocker(
                    self._execution_router_reason or "live_execution_route_unavailable",
                    "The approved LIVE dispatch route is unavailable.",
                    "Repair the deployment wiring. AXIOM will not open a broker mutation path outside its workflow-owned route.",
                )
            )
        if not bool(getattr(adapter, "connected", False)):
            blockers.append(
                ReadinessBlocker(
                    "mt5_not_connected",
                    "The selected MT5 terminal is not attached.",
                    "Use Setup to select the already-running terminal, attach to its existing signed-in account, and confirm the masked identity.",
                )
            )
            return tuple(blockers)

        status = _safe_status(adapter)
        fingerprint = self.account_fingerprint()
        if not fingerprint:
            blockers.append(
                ReadinessBlocker(
                    "account_not_identified",
                    "The attached terminal did not provide a verified account identity.",
                    "Reconnect only after MetaTrader 5 shows the intended signed-in account.",
                )
            )
        selection_problem = status.get("terminal_selection_problem")
        if isinstance(selection_problem, Mapping) and selection_problem.get("reason"):
            blockers.append(
                ReadinessBlocker(
                    str(selection_problem.get("reason")),
                    "The selected terminal process can no longer be verified.",
                    "Return to Setup, select the intended running terminal, and attach again. AXIOM will not adopt another process.",
                )
            )
        if not bool(status.get("trading_enabled_setting", False)):
            blockers.append(
                ReadinessBlocker(
                    "mt5_trading_not_enabled",
                    "The local profile is not marked trading-enabled, so AXIOM will not arm LIVE execution.",
                    "Open Strategy, complete the guided form, review the attached account and MT5 broker facts, and explicitly enable trading there after approval. Authorization, arming, and Start remain separate actions.",
                )
            )
        if not bool(status.get("account_is_demo", False)):
            blockers.append(
                ReadinessBlocker(
                    "demo_account_required",
                    "AXIOM is demo-only and a real or unconfirmed account type was detected.",
                    "Sign in to a confirmed MT5 DEMO account and reconnect. Start remains blocked for real accounts.",
                )
            )
        if status.get("unresolved_orders"):
            blockers.append(
                ReadinessBlocker(
                    "unresolved_order_present",
                    "A prior broker request is unresolved.",
                    "Reconcile the broker outcome before authorizing another execution session.",
                )
            )
        if include_authorization:
            if not self.authorized:
                blockers.append(
                    ReadinessBlocker(
                        "live_authorization_required",
                        "LIVE execution has not been explicitly authorized in this process.",
                        "Verify the masked account, then enter the authorization phrase. Authorization alone does not arm or start execution.",
                    )
                )
            else:
                expected = str(getattr(self.mode, "session_account", "") or "")
                if expected and fingerprint and expected != fingerprint:
                    blockers.append(
                        ReadinessBlocker(
                            "live_authorization_account_changed",
                            "The terminal account changed after LIVE was authorized.",
                            "Change accounts inside MetaTrader 5 if needed, reconnect, verify the masked identity, and authorize LIVE again.",
                        )
                    )
        return tuple(blockers)

    def view(self) -> dict[str, Any]:
        status = _safe_status(self.adapter)
        session = _session_view(self.session)
        blockers = self.readiness()
        running = self.execution_session_running()
        account = dict(status.get("redacted_account") or {})
        terminal = dict(status.get("terminal") or {})
        return sanitize_audit_value(
            {
                "configured": self.adapter is not None,
                "connected": bool(getattr(self.adapter, "connected", False)),
                "authorized": self.authorized,
                "armed": self.armed,
                "running": running,
                "ready": not blockers,
                "account_fingerprint": self.account_fingerprint(),
                "account": {
                    "server": str(terminal.get("server", "")),
                    "login_masked": str(terminal.get("login_masked", "") or account.get("login_masked", "")),
                    "mode": str(status.get("account_mode", "")),
                    "trading_allowed": bool(terminal.get("trade_allowed", False)),
                },
                "authorization": {
                    "state": "AUTHORIZED" if self.authorized else "AUTHORIZATION_REQUIRED",
                    "account_fingerprint": str(getattr(self.mode, "session_account", "") or "") if self.authorized else "",
                    "confirmation_phrase": ARM_CONFIRMATION_PHRASE,
                },
                "blockers": [item.view() for item in blockers],
                "session": session,
                "last_result": dict(self.last_result),
                "next_signal_sends_real_order": bool(
                    self.authorized
                    and self.armed
                    and running
                    and bool(getattr(self.adapter, "execution_active", False))
                    and not blockers
                ),
                "start_available": bool(
                    self.session_factory is not None
                    and self._execution_gate_bound
                    and self._execution_router_bound
                ),
                "dispatch": self.router.describe() if self.router is not None else {"fallback": "none", "live_path_available": False},
            }
        )

    def summary(self) -> dict[str, Any]:
        view = self.view()
        if view["next_signal_sends_real_order"]:
            sentence = "Execution is running. A qualifying strategy signal may send one broker order through the attached MT5 terminal."
        elif view["running"]:
            sentence = "Execution session is running without broker authority; no order can be sent."
        elif view["armed"]:
            sentence = "Broker authority is armed, but execution is not started; no order can be sent."
        elif view["authorized"]:
            sentence = "LIVE is authorized for this process, but broker authority is not armed and execution is not started."
        else:
            sentence = "LIVE is not authorized. No order can be sent."
        return {
            "present": self.adapter is not None,
            "authorized": bool(view["authorized"]),
            "armed": bool(view["armed"]),
            "session_running": bool(view["running"]),
            "next_signal_sends_real_order": bool(view["next_signal_sends_real_order"]),
            "sentence": sentence,
        }

    # -- approval and dispatch -----------------------------------------

    def approve_intent(self, intent: LiveOrderIntent) -> LiveApprovalDecision:
        """Ask the workflow-bound gate to approve one exact LIVE intent.

        This does not connect, arm, start, or send. Before Start it returns a
        refused decision; after Start the decision can only be dispatched through
        :meth:`submit_approved` and the workflow-owned router.
        """

        return self.approval_gate.approve(intent)

    def submit_approved(
        self,
        decision: LiveApprovalDecision,
        intent: LiveOrderIntent,
        *,
        spec: Any,
    ) -> Any:
        """The supported execution-session submission entry point.

        The router rechecks LIVE authorization, arming, and Start activation;
        the adapter then rechecks exact approval, terminal identity, broker terms,
        account state, and broker preflight before it can reach ``order_send``.
        """

        if self.router is None:
            raise LiveRouteRefused("live_execution_route_unavailable")
        # The router performs the final ordered Start/session check immediately
        # before it invokes the adapter. Keeping it there avoids a stale result
        # if a worker stops between this method and route dispatch.
        return self.router.route_live(decision, intent, spec=spec)

    def amend_protection(self, **action: Any) -> Any:
        """Route a Start-gated protective-stop amendment through the same path."""

        if self.router is None:
            raise LiveRouteRefused("live_execution_route_unavailable")
        return self.router.route_live_protection(**action)

    # -- explicit transitions ------------------------------------------

    def connect(self, *, reuse_saved_review: bool = True) -> WorkflowResult:
        """Adopt the already-attached observation terminal; never sends an order.

        ``reuse_saved_review`` controls only whether a complete persisted guided
        review may be validated against this attach.  It never changes the
        authorization, arming, or execution state machine.

        The adapter's own attach-only checks require the selected observation
        session to be present. This is intentionally separate from authorization
        and from execution start.
        """

        adapter = self.adapter
        if adapter is None:
            return self._outcome(
                False,
                "live_adapter_unavailable",
                "No LIVE adapter is wired for this workstation.",
            )
        try:
            adapter.connect()
        except Exception as exc:
            reason = str(getattr(exc, "reason", "") or "live_adapter_connect_refused")
            return self._outcome(
                False,
                reason,
                "The LIVE adapter could not adopt the selected terminal. Nothing was armed or sent.",
            )
        # An injected worker may refresh read-only broker metadata after the
        # explicit attach.  It cannot connect, select symbols, or submit orders;
        # a review failure remains a readiness blocker rather than breaking the
        # observation session.  Do not leave a prior valid review in place if
        # the hook itself fails.
        self._review_hook_error = None
        begin = getattr(self.session, "begin_broker_review", None)
        refresh = getattr(self.session, "refresh_broker_review", None)
        if callable(begin) or callable(refresh):
            try:
                if callable(begin) and not reuse_saved_review:
                    review = begin(reuse_saved_review=False)
                else:
                    # The stock worker defaults to saved-review reuse.  Keep
                    # the original no-argument hook for embedding workers.
                    review = begin() if callable(begin) else refresh()
                if isinstance(review, Mapping) and review.get("blockers"):
                    first = review["blockers"][0]
                    if isinstance(first, Mapping):
                        self._review_hook_error = ReadinessBlocker(
                            str(first.get("reason") or "execution_session_broker_review_failed"),
                            str(first.get("message") or "The broker metadata review is incomplete."),
                            str(first.get("hint") or "Review the attach and symbol metadata before LIVE execution."),
                        )
            except Exception:
                self._review_hook_error = ReadinessBlocker(
                    "execution_session_broker_review_failed",
                    "The broker metadata review hook failed; the observation attach remains read-only.",
                    "Review the attach and XAUUSD symbol metadata, then reconnect LIVE before execution.",
                )
        return self._outcome(
            True,
            "live_adapter_attached",
            "The LIVE adapter adopted the selected terminal session. It is not authorized, armed, or started.",
        )

    def authorize(self, *, confirmation: str, account_fingerprint: str) -> WorkflowResult:
        """Record explicit LIVE authorization without arming or starting anything."""

        mode = self.mode
        if mode is None or not callable(getattr(mode, "confirm_live", None)):
            return self._outcome(
                False,
                "live_authorization_unavailable",
                "The LIVE authorization controller is unavailable. Nothing was armed or started.",
            )
        blockers = self.readiness(include_authorization=False)
        # The browser's field is an acknowledgement, never a source of identity.
        supplied = str(account_fingerprint or "").strip()
        actual = self.account_fingerprint()
        if supplied != actual:
            return self._outcome(
                False,
                "live_authorization_account_confirmation_mismatch",
                "The typed account fingerprint did not match the verified terminal account. LIVE was not authorized.",
            )
        change = mode.confirm_live(
            confirmation=confirmation,
            account_fingerprint=actual,
            blockers=[item.view() for item in blockers],
        )
        if not bool(change.authorized):
            outcome = self._outcome(
                False,
                str(change.reason),
                str(change.message),
                tuple(ReadinessBlocker(**dict(item)) for item in change.blockers),
            )
            return outcome
        return self._outcome(
            True,
            "live_authorized",
            "LIVE authorization is recorded. It did not arm the adapter, start execution, or send an order.",
        )

    def revoke_authorization(self, *, reason: str = "operator_revoked_live") -> WorkflowResult:
        """Withdraw authorization and retire every local broker capability first."""

        # Close the mutation gate before touching a worker or an audit sink.
        deactivate = getattr(self.adapter, "deactivate_execution", None)
        if callable(deactivate):
            try:
                deactivate(reason=reason)
            except Exception:
                pass
        session = self.session
        if session is not None:
            stopper = getattr(session, "stop", None)
            if callable(stopper):
                try:
                    stopper()
                except Exception:
                    pass
        disarm = getattr(self.adapter, "disarm", None)
        if callable(disarm):
            try:
                disarm(reason=reason)
            except Exception:
                pass
        revoke = getattr(self.mode, "revoke", None)
        if callable(revoke):
            try:
                revoke(reason=reason)
            except Exception:
                pass
        self._audit("LIVE_AUTHORIZATION_REVOKED", reason=reason)
        return self._outcome(
            True,
            "live_authorization_revoked",
            "LIVE authorization was withdrawn and broker authority was disarmed. No broker position was closed or changed.",
        )

    def arm(self, *, confirmation: str, account_fingerprint: str, reviewed: bool) -> WorkflowResult:
        """Arm the attached adapter after a separate review; sends no order."""

        blockers = self.readiness()
        # Authorization itself is an expected prerequisite; all other blockers
        # make a broker arm impossible. Preserve their stable reasons.
        if blockers:
            return self._outcome(
                False,
                blockers[0].reason,
                "LIVE readiness is incomplete. Nothing was armed or started.",
                blockers,
            )
        if not reviewed:
            return self._outcome(
                False,
                "live_review_not_acknowledged",
                "Review the LIVE readiness summary before arming the broker adapter.",
            )
        actual = self.account_fingerprint()
        if str(account_fingerprint or "").strip() != actual:
            return self._outcome(
                False,
                "account_confirmation_mismatch",
                "The typed account fingerprint does not match the attached terminal. Nothing was armed.",
            )
        phrase = str(confirmation or "").strip().upper()
        if phrase != ARM_CONFIRMATION_PHRASE:
            return self._outcome(
                False,
                "live_confirmation_mismatch",
                f'Type "{ARM_CONFIRMATION_PHRASE}" exactly to arm broker execution.',
            )
        adapter = self.adapter
        try:
            adapter.arm_trading(confirm=ARM_CONFIRMATION_PHRASE, account_fingerprint=actual)
        except Exception as exc:
            reason = str(getattr(exc, "reason", "") or "live_arming_refused")
            return self._outcome(
                False,
                reason,
                "The broker adapter refused arming. No order was sent.",
            )
        self._armed_at = self.clock()
        self._audit("LIVE_ADAPTER_ARMED", account_fingerprint=actual)
        return self._outcome(
            True,
            "live_armed",
            "Broker authority is armed for the verified account. Execution is still stopped; press Start separately to begin it.",
        )

    def start_session(self) -> WorkflowResult:
        """Start an injected execution session only after explicit authority exists.

        The adapter mutation gate opens as part of this action, immediately before
        the session starts. If the worker refuses to start, the gate is closed
        again before the refusal is returned. No attach, authorization, or arm
        action can open it.
        """

        blockers = self.readiness()
        if blockers:
            return self._outcome(
                False,
                blockers[0].reason,
                "LIVE readiness is incomplete. Execution was not started.",
                blockers,
            )
        if not self.armed:
            return self._outcome(
                False,
                "live_adapter_not_armed",
                "Arm the broker adapter after review before starting execution.",
            )
        if self.session_factory is None:
            return self._outcome(
                False,
                "live_execution_session_unavailable",
                "No approved LIVE execution session is wired into this workstation. Nothing was started or sent.",
            )
        if not self._execution_gate_bound:
            return self._outcome(
                False,
                "live_execution_gate_unavailable",
                "The LIVE adapter lacks the required Start-gated order boundary. Nothing was started or sent.",
            )
        if not self._execution_router_bound or self.router is None:
            return self._outcome(
                False,
                "live_execution_route_unavailable",
                "The approved LIVE dispatch route is unavailable. Nothing was started or sent.",
            )
        adapter = self.adapter
        activate = getattr(adapter, "activate_execution", None)
        deactivate = getattr(adapter, "deactivate_execution", None)
        if not callable(activate) or not callable(deactivate):
            return self._outcome(
                False,
                "live_execution_gate_unavailable",
                "The LIVE adapter lacks the required Start-gated order boundary. Nothing was started or sent.",
            )
        try:
            if self.session is None:
                self.session = self.session_factory()
            starter = getattr(self.session, "start", None)
            if not callable(starter):
                return self._outcome(
                    False,
                    "live_execution_session_invalid",
                    "The configured LIVE execution session cannot be started. Nothing was sent.",
                )
            # Opening the gate is itself part of the explicit Start transition,
            # not a side effect of arming. A session that emits synchronously
            # during start therefore still has exactly this operator action as
            # its authority boundary.
            activate(controller=self)
            result = starter()
            if isinstance(result, Mapping) and result.get("started") is False:
                try:
                    deactivate(reason="live_execution_start_refused")
                except Exception:
                    pass
                return self._outcome(
                    False,
                    str(result.get("reason") or "live_execution_start_refused"),
                    str(result.get("message") or "The LIVE execution session did not start. Nothing was sent."),
                )
            if not self.execution_session_running():
                try:
                    deactivate(reason="live_execution_session_not_running")
                except Exception:
                    pass
                return self._outcome(
                    False,
                    "live_execution_session_not_running",
                    "The LIVE execution session did not report a running state. Broker authority was closed and nothing was sent.",
                )
        except Exception:
            try:
                if callable(deactivate):
                    deactivate(reason="live_execution_start_refused")
            except Exception:
                pass
            return self._outcome(
                False,
                "live_execution_start_refused",
                "The LIVE execution session did not start. Nothing was sent.",
            )
        self._audit("LIVE_EXECUTION_STARTED", account_fingerprint=self.account_fingerprint())
        return self._outcome(
            True,
            "live_execution_started",
            "LIVE execution started. Qualifying strategy signals are now subject to the adapter's account, risk, and broker checks.",
        )

    def stop_session(self, *, reason: str = "operator_stop", close: bool = False) -> WorkflowResult:
        """Stop execution and disarm without closing or changing broker positions."""

        # Close the broker mutation gate before asking a worker to stop. A slow
        # or failed worker shutdown can never retain authority for one more send.
        deactivate = getattr(self.adapter, "deactivate_execution", None)
        if callable(deactivate):
            try:
                deactivate(reason=str(reason or "operator_stop"))
            except Exception:
                pass
        session = self.session
        if session is not None:
            method = getattr(session, "stop", None)
            if callable(method):
                try:
                    method()
                except Exception:
                    # Authority is revoked below even if a worker cannot report
                    # its shutdown. Never preserve an armed adapter on failure.
                    pass
            if close:
                closer = getattr(session, "close", None)
                if callable(closer):
                    try:
                        closer()
                    except Exception:
                        pass
                self.session = None
        adapter = self.adapter
        disarm = getattr(adapter, "disarm", None)
        if callable(disarm):
            try:
                disarm(reason=str(reason or "operator_stop"))
            except Exception:
                pass
        mode = self.mode
        revoke = getattr(mode, "revoke", None)
        if callable(revoke):
            try:
                revoke(reason="live_execution_stopped")
            except Exception:
                pass
        self._audit("LIVE_EXECUTION_STOPPED", reason=str(reason or "operator_stop"))
        return self._outcome(
            True,
            "live_execution_stopped",
            "Execution stopped and broker authority was disarmed. No broker position was closed or changed.",
        )

    def disconnect(self, *, reason: str = "operator_disconnect") -> WorkflowResult:
        """End local authority then release only AXIOM's existing terminal handle."""

        self.stop_session(reason=reason, close=True)
        adapter = self.adapter
        disconnect = getattr(adapter, "disconnect", None)
        if callable(disconnect):
            try:
                disconnect(reason=reason)
            except Exception:
                return self._outcome(
                    False,
                    "live_adapter_disconnect_refused",
                    "AXIOM could not release its LIVE adapter safely. Broker authority remains revoked.",
                )
        return self._outcome(
            True,
            "live_disconnected",
            "LIVE adapter disconnected. AXIOM will not reconnect automatically.",
        )

    def invalidate_for_profile_replacement(self) -> bool:
        """Retire account-bound authority before Setup writes a new profile."""

        self.profile_retirement_reason = ""
        self.stop_session(reason="setup_profile_changed", close=True)
        adapter = self.adapter
        invalidator = getattr(adapter, "invalidate_profile_authority", None)
        if callable(invalidator):
            try:
                if invalidator() is not True:
                    self.profile_retirement_reason = str(
                        getattr(adapter, "profile_authority_invalidation_reason", "")
                        or "profile_authority_invalidation_unavailable"
                    )
                    return False
            except Exception:
                self.profile_retirement_reason = "profile_authority_invalidation_unavailable"
                return False
        disconnect = getattr(adapter, "disconnect", None)
        if callable(disconnect):
            try:
                disconnect(reason="setup_profile_changed")
            except Exception:
                self.profile_retirement_reason = "profile_live_session_shutdown_unavailable"
                return False
        revoke = getattr(self.mode, "revoke", None)
        if callable(revoke):
            try:
                revoke(reason="setup_profile_changed")
            except Exception:
                self.profile_retirement_reason = "profile_authority_disarm_unavailable"
                return False
        return True

    def _outcome(
        self,
        ok: bool,
        reason: str,
        message: str,
        blockers: Sequence[ReadinessBlocker] = (),
    ) -> WorkflowResult:
        result = WorkflowResult(bool(ok), str(reason), str(message), tuple(blockers))
        self.last_result = result.view()
        self._audit(
            "LIVE_WORKFLOW_ACCEPTED" if ok else "LIVE_WORKFLOW_REFUSED",
            reason=result.reason,
            order_sent=False,
        )
        return result

    def _audit(self, event_type: str, **fields: Any) -> None:
        sink = self.audit_log
        if sink is None:
            return
        try:
            sink.record(sanitize_audit_value({"event_type": event_type, "live": True, **fields}))
        except Exception:
            pass


__all__ = [
    "ARM_CONFIRMATION_PHRASE",
    "LiveApprovalDecision",
    "LiveOrderIntent",
    "LiveExecutionWorkflow",
    "ReadinessBlocker",
    "WorkflowResult",
]
