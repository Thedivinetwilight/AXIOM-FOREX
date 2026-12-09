@echo off
rem ===================================================================
rem  AXIOM LIVE workstation updater (Windows)
rem
rem  Updates this existing clone in place without touching user-owned local
rem  settings, databases, recovery records, journals, exports, or .venv.
rem  It never connects to MT5, reads a credential, or submits an order.
rem ===================================================================
setlocal EnableExtensions
set "REPO_DIR=%~dp0.."
cd /d "%REPO_DIR%" || goto :failed

where git >nul 2>nul || goto :failed
git rev-parse --is-inside-work-tree >nul 2>nul || goto :failed
for /f "delims=" %%b in ('git rev-parse --abbrev-ref HEAD 2^>nul') do set "CURRENT_BRANCH=%%b"
if not defined CURRENT_BRANCH goto :no_upstream
if /i "%CURRENT_BRANCH%"=="HEAD" goto :no_upstream
for /f "delims=" %%u in ('git rev-parse --abbrev-ref --symbolic-full-name @{u} 2^>nul') do set "UPSTREAM_BRANCH=%%u"
if not defined UPSTREAM_BRANCH goto :no_upstream

set "DIRTY="
for /f "delims=" %%f in ('git status --porcelain --untracked-files=no 2^>nul') do if not defined DIRTY set "DIRTY=%%f"
if defined DIRTY goto :dirty

git fetch --prune || goto :failed
git merge --ff-only "%UPSTREAM_BRANCH%" || goto :failed

set "VENV_PY=%CD%\.venv\Scripts\python.exe"
if not exist "%VENV_PY%" goto :no_venv
"%VENV_PY%" -m pip install -e . --no-deps --disable-pip-version-check || goto :failed
"%VENV_PY%" -c "import axiom_forex, axiom_forex.workstation.app, axiom_forex.workstation.session, axiom_forex.live.workflow, axiom_forex.brokers.mt5.adapter" || goto :failed

set "MT5_NOTE=not installed"
"%VENV_PY%" -c "import MetaTrader5" >nul 2>nul
if not errorlevel 1 set "MT5_NOTE=installed"

echo.
echo   AXIOM LIVE workstation updated on %CURRENT_BRANCH%.
echo   MetaTrader5 package: %MT5_NOTE%
echo   Your local settings, databases, recovery records, journals, and exports were left untouched.
echo.
echo   Start with: scripts\start-workstation.cmd
echo.
pause
exit /b 0

:no_upstream
echo.
echo   This clone has no checked-out branch with a configured upstream.
echo   Configure the branch upstream, then run this updater again. Nothing was changed.
pause
exit /b 1

:dirty
echo.
echo   Tracked local changes were found: %DIRTY%
echo   Commit or handle them yourself first. User-owned untracked local data is not touched.
pause
exit /b 1

:no_venv
echo.
echo   The update completed, but .venv\Scripts\python.exe was not found.
echo   Create the virtual environment and run this updater again. Nothing was deleted.
pause
exit /b 1

:failed
echo.
echo   The update could not complete. Nothing was deleted, reset, or force-pushed.
pause
exit /b 1
