# MT5 Terminal Selection Implementation Report

**Branch:** `arena/1d315dc7-axiom-forex`  
**Base Commit:** `360f950a5fb2ad227646c2fdfe252390e9981eb2`  
**Date:** 2026-11-26  

## Overview
Implemented support in AXIOM-FOREX for choosing among **multiple already-running MetaTrader 5 terminals** on Windows. The implementation detects all running MT5 terminal instances locally, allows the operator to choose the terminal in AXIOM’s existing connection flow, and ensures the selected terminal is used consistently across observation, live adapter, account readback, and order routes.

## Key Design Decisions
1. **Process Enumeration Module**: `axiom_forex/brokers/mt5/terminals.py` (stdlib-only, Windows via `ctypes` `kernel32`/`Toolhelp32`). Collects PID, executable path, and executable name; normalizes paths; flags duplicate-path groups as ambiguous.
2. **Terminal Chooser**: New POST actions `select-terminal` and `clear-terminal` registered in `POST_ACTIONS` (`axiom_forex/workstation/app.py` and `tests/test_workstation_ui.py`). Renders inline in the Connect step/status area using `action_form` + `field(kind="select")` in `axiom_forex/workstation/ui/pages/setup.py`. Options include already-running terminals (distinct paths) + configured path; ambiguous groups are shown but not selectable (fail-closed message).
3. **Consistency Invariant**: Before `initialize()`, verifies chosen path belongs to a running process (via `_selection_for_connect` in `axiom_forex/workstation/session.py`). Reaches observation `MT5Terminal` (`axiom_forex/brokers/mt5/terminal.py` and `session.py`) and adapter’s `terminal_factory` + `terminal_selection_factory` (`axiom_forex/brokers/mt5/adapter.py`, `axiom_forex/paper_runner/live_assembly.py`, `axiom_forex/workstation/launch.py`). Optionally verifies `terminal_info().path` / `process_id` equals choice post-connect, refusing on mismatch (`attach_path_problem`).
4. **FakeMT5 Extended**: `tests/fake_mt5.py` now supports per-instance `terminal_path` and `terminal_pid` knobs; `CONNECT_FAILURE_HELP` entries added in `axiom_forex/workstation/session.py` for refusal reasons (`mt5_terminal_ambiguous`, `mt5_terminal_path_mismatch`, `mt5_terminal_not_running`, `mt5_terminal_probe_failed`).
5. **Persistence Decision**: **Not persisted** beyond existing `settings.terminal_path` (choice is process-bound; restarting the workstation re-reads the process table; no secret/non-secret key written to settings; documented in `axiom_forex/brokers/mt5/terminals.py`).

## Files Changed
1. `axiom_forex/brokers/mt5/terminals.py` — process enumeration module (stdlib/ctypes); discovery report; selection resolution; path normalisation; refusal reasons.
2. `axiom_forex/brokers/mt5/terminal.py` — `MT5Terminal` updated: `selected_path` tracking; `MT5TerminalStatus` extended with `terminal_pid` and `path`.
3. `axiom_forex/brokers/mt5/adapter.py` — `MT5TradingAdapter` updated: `terminal_selection_factory` slot; `_selection_binding` tracking; `_adoptable_terminal` and `submit` guard enforce binding consistency; `status()` surfaces selection.
4. `axiom_forex/paper_runner/live_assembly.py` — `build_live_workflow` updated: passes `terminal_selection_getter`.
5. `axiom_forex/workstation/launch.py` — `main()` updated: wires `_SELECTION_SOURCE` slot; `_terminal_selection_binding` getter.
6. `axiom_forex/workstation/session.py` — `MT5ObservationSource` updated: `_selection`, `terminals()`, `select_terminal()`, `clear_terminal_choice()`, `selection_binding()`, `selected_terminal_running()`, `_selection_for_connect()`; `CONNECT_FAILURE_HELP` extended; `snapshot()` and `view()` expose selection.
7. `axiom_forex/workstation/app.py` — `WorkstationApp` updated: `POST_ACTIONS` extended; `_terminal_choice_action()`; `terminal_choice_view()`.
8. `axiom_forex/workstation/ui/pages/setup.py` — `_terminal_chooser()` added; integrated into Connect step; action forms for select/clear.
9. `axiom_forex/workstation/ui/shell.py` — `_strip()` updated: shows selected terminal and pid in status rail.
10. `axiom_forex/workstation/context.py` — `TerminalView` and `PageContext` updated: expose `selected_terminal` and `terminal_pid`.
11. `tests/fake_mt5.py` — `FakeMT5` extended: `terminal_path` and `terminal_pid` knobs; `terminal_info()` reflects them.
12. `tests/test_terminal_selection.py` — new focused test suite (12 passed).
13. `tests/test_workstation_ui.py` — `POST_ACTIONS` exact-set test updated.

## Test Results
- **Focused run:** `tests/test_terminal_selection.py` → **12 passed** (0.22s).
- **Adapter/session/UI core tests:** `tests/test_mt5_adapter.py tests/test_mt5_session.py tests/test_paper_live_data.py tests/test_symbol_coverage.py` → **194 passed** (1.25s).
- **Workstation tests:** `tests/test_workstation_ui.py tests/test_workstation_mode.py tests/test_workstation_preflight.py tests/test_workstation_start.py` → **166 passed, 1 failed** (52.08s). The failure (`test_workstation_preflight.py::test_the_environment_checks_are_reported_separately`) is a pre-existing Linux-environmental issue (`mt5_terminal_not_found` blocker present; test asserts absent) and is unrelated to this task.
- **Baseline suite:** **1 failed, 2457 passed** (~606 s).

## Limitations
- **Persistence**: Selection is process-bound and not persisted across restarts beyond the existing `settings.terminal_path`. Restarting the workstation re-reads the process table.
- **Ambiguity**: If multiple MT5 processes share an executable path and the official API cannot target one process unambiguously, the system reports ambiguity and **fails closed** (never guesses which process receives an order).
- **Platform**: Implementation is Windows-specific (`ctypes` `kernel32`/`Toolhelp32`). Linux/macOS process enumeration is not included (as requested: "on Windows").
- **Official API Behavior**: Confirmed single-connection limitation; `initialize(path)` targets by exe path; duplicate paths → last-started terminal, not individually addressable. `initialize` may **launch** a terminal → before connecting, confirm the chosen path belongs to an already-running process to honor "never launch".

## Trace of Data Flow
1. **Discovery**: `axiom_forex/brokers/mt5/terminals.py` enumerates running processes.
2. **Connect**: Operator selects terminal in UI (`axiom_forex/workstation/ui/pages/setup.py`); `axiom_forex/workstation/app.py` handles POST actions; `axiom_forex/workstation/session.py` verifies chosen path belongs to a running process (`_selection_for_connect`).
3. **Account Verification**: `axiom_forex/brokers/mt5/terminal.py` connects (`initialize(path)`) and verifies `terminal_info().path` / `process_id` equals choice post-connect (refusing on mismatch via `attach_path_problem`).
4. **Shared Trading Adapter**: `axiom_forex/brokers/mt5/adapter.py` receives `terminal_selection_factory` and `terminal_factory`; `_adoptable_terminal` and `submit` guard enforce binding consistency.
5. **Order Submission**: Orders are routed through the single adapter, ensuring the chosen terminal/pid covers every order route.

## Persistence Answer
**Selection does not persist** across workstation restarts beyond the existing `settings.terminal_path`. The choice is process-bound; restarting the workstation re-reads the process table. No secret/non-secret key is written to settings. This decision is documented in `axiom_forex/brokers/mt5/terminals.py`.

## Remaining Limitations
- Linux/macOS process enumeration is not implemented (Windows-only as requested).
- Duplicate-path ambiguity results in failure to connect (fail-closed).
- Pre-existing Linux-environmental test failure (`test_workstation_preflight.py::test_the_environment_checks_are_reported_separately`) remains.

## Conclusion
The implementation successfully supports choosing among multiple already-running MetaTrader 5 terminals on Windows, ensuring consistency across all components and adhering to the strict account identity, risk, authorization, and recovery checks.
