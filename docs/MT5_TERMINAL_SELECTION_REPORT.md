# MT5 Terminal Selection Implementation Report

**Branch:** `arena/1d315dc7-axiom-forex`

**Base commit:** `360f950a5fb2ad227646c2fdfe252390e9981eb2`

**Implementation commit:** `9b6c8d15b5f434ac28d6b1ff10266ac094767489`

**Date:** 2026-11-26

## Result

AXIOM-FOREX now supports choosing one of several **already-running** MetaTrader 5 terminals on Windows without changing the existing workstation layout. The chooser is a small control in the existing Setup/Connect step. It records a process-bound, in-memory choice; it does not open, close, sign in to, or persist anything.

The implementation is intentionally fail-closed:

- A path with more than one running MT5 process is shown as ambiguous and cannot be selected.
- A terminal whose full executable path cannot be read is shown but cannot be selected.
- Connect is refused before `MetaTrader5.initialize()` when no matching terminal is already running, so AXIOM does not ask the official API to launch one.
- A path or reported PID mismatch after connection disconnects the API session and refuses the connection.
- The live adapter adopts the same already-connected read-only `MT5Terminal`; it does not create a second session or fall back to another configured path.
- Every order route (`submit` and position-protection modification) refreshes the selected process evidence before it reaches `order_check` or `order_send`. A disappeared PID, an unreadable process list, or a new same-path process is a refusal, not a rebinding.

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

`MT5Terminal.connect()` still rejects a different login or server. The adapter still binds arming to the observed account fingerprint, revalidates account terms, and refuses account changes. A terminal selection can never authorize a different account or inherit account-bound strategy settings from another account.

## Safety and Persistence Decisions

- **No selection persistence:** terminal selection is process-bound and is not written to settings, recovery data, journals, or a new file. On restart, AXIOM reads the running process table again.
- **No settings migration:** no operator settings, vault entries, runtime state, recovery data, or journals are read for migration or changed by this feature.
- **No terminal launch:** the session and central terminal guard require a matching running process before `initialize()`.
- **No automatic login:** AXIOM never supplies an MT5 login/password. Legacy `use_existing_session: false` still parses for backward compatibility but is refused by the adapter; no vault secret is read.
- **No process closing:** API `shutdown()` only releases AXIOM's package connection; AXIOM does not send an OS close/kill command to any MT5 process.
- **Masked identifiers:** account login stays `<redacted>` in the UI; terminal window-title digit sequences that could be logins are masked.

## Files Changed

### Runtime implementation

- `axiom_forex/brokers/mt5/terminals.py` — Windows process discovery, candidate grouping, path normalization, masking, ambiguity/refusal handling, and selection binding types.
- `axiom_forex/brokers/mt5/terminal.py` — selected path/PID status evidence and the central already-running guard.
- `axiom_forex/brokers/mt5/adapter.py` — immutable selection binding, shared-terminal adoption, no fallback connection for a selected terminal, fresh process-binding rechecks on every execution route, and no automatic sign-in.
- `axiom_forex/config/mt5.py` — clarifies the existing-session-only execution requirement while retaining backward-compatible parsing.
- `axiom_forex/paper_runner/live_assembly.py` — supplies selection binding to the live adapter.
- `axiom_forex/workstation/session.py` — discovery/selection/connect flow, refusal hints, thread-safe fresh binding evidence for the execution worker, and terminal evidence in snapshots.
- `axiom_forex/workstation/launch.py` — supplies the current observation source binding without global stale state.
- `axiom_forex/workstation/app.py`, `context.py`, `ui/pages/setup.py`, and `ui/shell.py` — in-place chooser, actions, selected-terminal status display, and masked presentation.
- `axiom_forex/workstation/preflight.py` — operator-facing explanations for terminal-selection failures.

### Automated coverage and updated fixtures

- `tests/fake_mt5.py` — fake terminal path/PID controls plus `order_check` request recording.
- `tests/test_terminal_selection.py` — new focused coverage for discovery, ambiguity, unavailable paths, masking, no-launch guards, path/PID mismatch, shared adapter identity, lost/new same-path process refusals before either broker order boundary, and the inline UI.
- Existing MT5/workstation tests updated to give fake observation sessions an explicit running-process list and to assert existing-session-only behavior.

## Verification

All verification used `tests.fake_mt5.FakeMT5`; no real terminal was contacted, switched, started, closed, or traded.

| Command | Result |
| --- | --- |
| `/tmp/venv/bin/python -m pytest -q tests/test_terminal_selection.py` | **19 passed** |
| `/tmp/venv/bin/python -m pytest -q tests/test_terminal_selection.py tests/test_mt5_adapter.py tests/test_mt5_session.py tests/test_paper_live_data.py tests/test_symbol_coverage.py tests/test_workstation_mode.py tests/test_workstation_ui.py tests/test_workstation_redesign.py tests/test_workstation_launch.py tests/test_workstation_runner_wiring.py` | **388 passed** |
| `/tmp/venv/bin/python -m pytest -q` | **2476 passed, 1 failed** in 590.35 s |
| `python -m axiom_forex.workstation.launch --help` | Passed |
| `python -m py_compile` on changed MT5/workstation modules | Passed |

The one full-suite failure is pre-existing and unrelated to terminal selection:

- `tests/test_workstation_preflight.py::test_the_environment_checks_are_reported_separately` — Linux environment reports `mt5_terminal_not_found` while the test expects the non-Windows platform blocker alone. The feature does not alter that environment probe.

## Remaining Limitations

1. Windows process enumeration is intentionally Windows-only; macOS/Linux are not MT5 production targets.
2. The official API cannot name a process when multiple MT5 instances share one executable path, so those groups remain unavailable by design.
3. The process-list check and `initialize()` cannot make an OS-level time-of-check/time-of-use race mathematically impossible if a terminal exits or is replaced at exactly that instant. AXIOM minimizes it by checking immediately before initialization and then verifies the terminal-reported path/PID after connect; a mismatch fails closed before any order route is available.
4. Some official package builds may not expose a terminal PID. In that case AXIOM verifies the unambiguous executable path and refuses all duplicate-path groups; it never invents a PID match.

## Persistence Answer

**Selections do not persist across restarts.** They remain only in the running workstation process because a PID is not a stable identity after a terminal or machine restart. No secret or non-secret selection field is added to operator settings.
