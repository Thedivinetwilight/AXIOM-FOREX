# MT5 Terminal Selection Implementation Report

**Branch:** `arena/1d315dc7-axiom-forex`

**Base commit:** `360f950a5fb2ad227646c2fdfe252390e9981eb2`

**Implementation status:** this report documents the guarded-selection, transient Setup sign-in, profile persistence, and configured-account-switch work on this branch; its verification rows are updated only after the listed checks complete.

**Date:** 2026-11-26

## Result

AXIOM-FOREX now supports choosing one of several **already-running** MetaTrader 5 terminals on Windows from the dedicated Setup connection flow. The chooser records a process-bound, in-memory choice; it never opens or closes a terminal. Setup atomically saves the validated non-secret connection profile, and its exact Connect form may use a supplied password only for one selected-terminal sign-in request. It neither renders nor persists that password except through an explicit OS-vault remembering choice.

The implementation is intentionally fail-closed:

- A path with more than one running MT5 process is shown as ambiguous and cannot be selected.
- A terminal whose full executable path cannot be read is shown but cannot be selected.
- Connect is refused before `MetaTrader5.initialize()` when no matching terminal is already running, so AXIOM does not ask the official API to launch one.
- A path or reported PID mismatch after connection disconnects the API session and refuses the connection.
- The live adapter adopts the same already-connected read-only `MT5Terminal`; it does not create a second session or fall back to another configured path.
- Every order route (`submit` and position-protection modification) refreshes the selected process evidence before it reaches `order_check` or `order_send`. A disappeared PID, an unreadable process list, or a new same-path process is a refusal, not a rebinding.
- A terminal-side account identity change is read back only from that same bound terminal. It revokes the old arm, marks the new identity unverified, and blocks re-arming, orders, and protection changes until an explicit disconnect/reconnect verifies the selected terminal again.
- Before the guarded switch can read the vault or call `login()`, the autonomous AX-SCALPER owner proves every known run state is stopped, empty, schema-valid, and journal-free. A successful attempt reserves the legacy path for the source account with an opaque local marker; the target receives a separate opaque sibling path, with no legacy-state migration, rewrite, deletion, or adoption. The target path is bound before its observation session is published, and durable autonomous snapshots retain the immutable run-bound identity rather than relabeling recovery state from mutable adapter status.

## Official API Behaviour Confirmed

The design follows the documented/observed constraints of the official `MetaTrader5` Python package:

1. `initialize(path)` selects by executable path, not by a caller-supplied PID.
2. `initialize(path)` may launch a terminal if the path is not already running.
3. The Python integration maintains one current connection per Python process.
4. `terminal_info()` provides the connected terminal path. A process identifier is checked too when the API build supplies one, but AXIOM does not assume it is universally available.

Therefore AXIOM never tries to disambiguate two MT5 processes sharing one executable path. It reports the group and fails closed rather than relying on the package's unspecified/last-started-process behaviour.

## Connection and Order Trace

1. **Discovery** — `axiom_forex/brokers/mt5/terminals.py` uses Windows Toolhelp/`ctypes` process enumeration to read PID and executable path. Optional window titles improve labels; likely numeric login identifiers in titles are masked.
2. **Selection** — the existing Setup page posts `select-terminal` or `clear-terminal`. A selection can only name a unique, running, full executable path and is refused while connected.
3. **Connect** — `MT5ObservationSource._selection_for_connect()` refreshes the process list before calling MT5. With no explicit click, a single running process matching the configured path becomes a process-bound configured choice. An absent, unreadable, or duplicate path is refused before initialization.
4. **Central launch guard** — `MT5Terminal._require_running_terminal()` repeats the already-running check on Windows immediately before `initialize()`. This protects direct adapter callers as well as the workstation flow.
5. **Identity check** — the connected terminal must report the selected path, and a reported PID must match the selected PID. Existing configured account login/server checks still run unchanged.
6. **Shared live adapter** — `build_live_workflow()` supplies the observation session terminal and selection binding to `MT5TradingAdapter`. The adapter adopts that exact terminal only; if it is unavailable, it refuses instead of creating another MT5 connection.
7. **Order routes** — `submit()` and `modify_position_protection()` compare the immutable connection-time binding with a fresh, local process-table read before account, arming, strategy, risk, `order_check`, or broker-order work. A changed/cleared binding, missing PID, probe failure, or new same-path process is refused until disconnect/reconnect.

## Account-specific Configuration Binding

Choosing a different executable path changes only the in-memory path handed to `initialize()`. It retains every other `MT5Settings` value: configured login, server, execution mode, account declarations, broker symbol/risk controls, and protective-stop settings.

`MT5Terminal.connect()` still rejects a different login or server. The adapter binds arming to the observed `(login, server, trade mode)` identity as well as its redacted fingerprint. If the terminal changes identity after Connect, AXIOM records the actual redacted readback but immediately disarms and marks it unverified; it does not adopt that account for execution. A disconnect/reconnect of the selected terminal is required before a new arm, and a terminal selection can never inherit account-bound strategy settings from another account.

Account refresh, arming, submission, and protection mutation share a re-entrant account lock and re-check the selected process binding. Ordinary Connect remains existing-session-only. Separately, Setup exposes an exact-field transient sign-in form: only that action may receive a browser password, only for the selected running process, and it accepts success only after exact selected-process configured login/server readback. The password is discarded before any response, log, settings write, or status view; optional remembering writes solely to the OS vault and fails closed if the vault is unavailable. This action never changes PAPER/LIVE mode, arms an adapter, or submits an order.

Setup also exposes one deliberately narrow configured-account switch: it has only a fixed confirmation phrase, no target login/server/password fields, and can proceed only when the selected terminal remains unique and running, no worker/scalper owner is active, no broker position/pending order exists, and no recovery is unresolved. Before vault access or `MT5.login()`, the autonomous owner also validates all legacy/already-scoped run-state files: each must be the known schema, stopped, empty, internally consistent, and without an unknown mutation-journal sidecar. It then atomically writes only an opaque local scope marker that reserves the legacy path for the current terminal identity; it neither moves, edits, deletes, nor adopts that legacy state. Only then does it read the existing matching vault entry and invoke official `MT5.login()` on that already-running selected path. It accepts success only after exact selected-process configured login/server readback, binds the target to a deterministic opaque sibling state path before publishing its observation session, and preserves immutable run-bound snapshot identity; ambiguity, stale process evidence, a state-isolation failure, an API failure, or mismatched readback disconnects and leaves authority revoked. Before the attempt the workflow clears its plan/review/runtime state, returns to PAPER, invalidates one-shot scalper ownership, and records a durable approval epoch so pre-switch signed approval cannot be reused after restart.

## Safety and Persistence Decisions

- **No selection persistence:** terminal selection is process-bound and is not written to settings, recovery data, journals, or a new file. On restart, AXIOM reads the running process table again.
- **Profile replacement retires authority:** Setup refuses a replacement while any terminal session, runner/book, recovery item, prepared LIVE owner, or active execution state remains. A safe replacement clears old hosts, review/approval caches, and process bindings, records a durable approval epoch, forces PAPER, and rebuilds only new-profile objects.
- **Request-thread audit ownership:** the LIVE adapter and its durable audit log share one `ThreadLocalRepository`. The launcher never injects the fixture/PAPER platform's launcher-thread SQLite audit sink into LIVE. In the former idle/disconnected browser path, the epoch snapshot committed successfully but the following `MT5_PROFILE_APPROVALS_INVALIDATED` audit attempted to use that foreign thread-bound connection and failed. Setup now identifies this only as the sanitized `profile_authority_audit_unavailable` stage and still refuses the settings write; a true snapshot-write failure remains `profile_authority_epoch_unavailable`.
- **No settings or vault migration:** the configured-account switch never edits settings or vault entries, and accepts no browser credential/target field. The separate exact Setup Connect form may remember its transient password only through an explicit OS-vault choice.
- **No state migration or deletion:** the guarded action reads autonomous state only to prove it is safe to leave, then writes one opaque scope marker. It never moves, rewrites, deletes, or adopts a legacy run state, recovery file, or journal; malformed/unresolved/unknown files refuse the action instead.
- **No terminal launch:** the session and central terminal guard require a matching running process before `initialize()`.
- **No automatic login:** ordinary Connect never supplies an MT5 login/password. Legacy `use_existing_session: false` still parses for backward compatibility but is refused by the adapter. The exact Setup Connect action may use a browser password transiently only for its selected terminal, after profile/process guards, and may remember it only through the OS vault after explicit consent. The fixed-phrase switch is separately vault-backed and calls official login only after all of its exposure, worker, recovery, and process guards pass.
- **No process closing:** API `shutdown()` only releases AXIOM's package connection; AXIOM does not send an OS close/kill command to any MT5 process.
- **Masked identifiers:** account login stays `<redacted>` in the UI; terminal window-title digit sequences that could be logins are masked.

## Files Changed

### Runtime implementation

- `axiom_forex/brokers/mt5/terminals.py` — Windows process discovery, candidate grouping, path normalization, masking, ambiguity/refusal handling, and selection binding types.
- `axiom_forex/brokers/mt5/terminal.py` — selected path/PID status evidence and the central already-running guard.
- `axiom_forex/brokers/mt5/adapter.py` — immutable selection binding, shared-terminal adoption, no fallback connection for a selected terminal, fresh process-binding rechecks on account readback and every execution route, account-identity serialization, and the explicit guarded configured-account switch with durable approval-epoch invalidation.
- `axiom_forex/config/mt5.py` — clarifies the existing-session-only execution requirement while retaining backward-compatible parsing.
- `axiom_forex/paper_runner/live_assembly.py`, `live_workflow.py`, and `axiom_forex/scalper/live_bridge.py` — bind the selected-terminal switch transaction to autonomous-state binding before observation publication, autonomous-owner/state-isolation checks, runtime/plan invalidation, paper-mode reset, stale signed-approval epoch rejection, and a LIVE-owned thread-local durable audit sink for profile authority retirement.
- `axiom_forex/scalper/account_run_state.py`, `scalper/live_autonomous.py`, and `paper_runner/scalper_live_host.py` — validate resolved legacy/scoped autonomous state before login, reserve the source account's legacy path with an opaque marker, bind a verified target to an opaque sibling path, pin each durable autonomous snapshot to immutable run identity, and refuse stopped-but-still-owned runtime handles.
- `axiom_forex/workstation/session.py` — discovery/selection/connect flow, explicit-switch observation publication/abort, refusal hints, thread-safe fresh binding evidence for the execution worker, and terminal evidence in snapshots.
- `axiom_forex/workstation/launch.py` — supplies the current observation source binding without global stale state and leaves LIVE audit construction to the live assembly instead of passing the fixture platform's thread-bound SQLite audit log.
- `axiom_forex/workstation/app.py`, `context.py`, `ui/pages/setup.py`, and `ui/shell.py` — in-place chooser, the fixed-phrase guarded switch action, selected-terminal status display, masked presentation, and sanitized profile-retirement stage feedback.
- `axiom_forex/workstation/preflight.py` — operator-facing explanations for terminal-selection failures.

### Automated coverage and updated fixtures

- `tests/fake_mt5.py` — fake terminal path/PID controls, pending-order return controls, and a password-redacting official-login call record.
- `tests/test_terminal_selection.py` — focused coverage for discovery, Windows path normalization, ambiguity, unavailable paths, masking, no-launch guards, path/PID mismatch, shared adapter identity, selected-terminal account-mismatch refusal, account-readback binding, lost/new same-path process refusals before either broker order boundary, and the inline UI.
- `tests/test_mt5_account_switch.py` — success/readback, position, pending-order, unresolved-recovery, vault-read ordering, password non-disclosure, disconnect, paper invalidation, durable epoch, stopped-owner refusal, autonomous-state binding before target-session publication, and a browser-request-thread reproduction proving the former post-epoch audit failure entirely through `FakeMT5`.
- `tests/test_account_run_state.py` — temporary-file-only checks for opaque source/target path routing, no legacy migration, unresolved/journal refusal, and target-identity mismatch refusal.
- `tests/test_scalper_live_autonomous.py` — durable snapshots retain the immutable run-bound account identity and refuse terminal-account drift instead of rewriting recovery evidence.
- `tests/test_mt5_adapter.py`, `tests/test_mt5_session.py`, `tests/test_live_workflow.py`, and `tests/test_scalper_live_bridge.py` — account identity changes revoke the prior arm, surface only redacted readback, refuse order/protection routes before broker calls, require reconnect before authority can return, and reject signed approval predating an account-switch epoch.
- Existing MT5/workstation tests updated to give fake observation sessions an explicit running-process list and to assert existing-session-only behavior.

## Verification

All MT5/selection verification used `tests.fake_mt5.FakeMT5`; the focused and full suites contacted, switched, started, closed, or traded no real terminal.

| Command | Result |
| --- | --- |
| `.venv/bin/python -m pytest -q tests/test_mt5_account_switch.py tests/test_workstation_setup_connection.py` | **39 passed in 3.54s** |
| `.venv/bin/python -m pytest -q tests/test_workstation_dark_workstation.py tests/test_workstation_redesign.py tests/test_workstation_revamp.py tests/test_workstation_ui.py tests/test_workstation_setup_connection.py` | **194 passed in 22.73s** |
| `.venv/bin/python -m pytest -q tests/test_mt5_adapter.py tests/test_mt5_account_switch.py tests/test_terminal_selection.py tests/test_account_run_state.py tests/test_live_workflow.py tests/test_scalper_live_bridge.py tests/test_scalper_live_autonomous.py` | **262 passed in 4.11s** |
| `.venv/bin/python -m compileall -q axiom_forex tests` | **passed** |
| `.venv/bin/python -m pytest -q` | **2535 passed in 619.78s (10m 19s)** |
| `git diff --check` | **passed** |

The exact request-thread regression uses only `tests.fake_mt5.FakeMT5`, a temporary SQLite file, and an intentionally incompatible launcher-thread durable audit sink. It proves that the durable epoch is present before the attempted foreign audit, verifies that production assembly replaces the incompatible sink with the LIVE `ThreadLocalRepository` sink, and verifies that a true durable invalidation failure leaves Setup settings unwritten. No real terminal, vault, recovery document, or order route is touched.

## Remaining Limitations

1. Windows process enumeration is intentionally Windows-only; macOS/Linux are not MT5 production targets.
2. The official API cannot name a process when multiple MT5 instances share one executable path, so those groups remain unavailable by design.
3. The process-list check and `initialize()` cannot make an OS-level time-of-check/time-of-use race mathematically impossible if a terminal exits or is replaced at exactly that instant. AXIOM minimizes it by checking immediately before initialization and then verifies the terminal-reported path/PID after connect; a mismatch fails closed before any order route is available.
4. Some official package builds may not expose a terminal PID. In that case AXIOM verifies the unambiguous executable path and refuses all duplicate-path groups; it never invents a PID match.

## Persistence Answer

**Selections do not persist across restarts.** They remain only in the running workstation process because a PID is not a stable identity after a terminal or machine restart. No secret or non-secret selection field is added to operator settings.
