@echo off
rem ===================================================================
rem  AXIOM LIVE workstation launcher (Windows)
rem
rem  Starts the local workstation at http://127.0.0.1:8765.  Before the
rem  first attach, sign in to the intended account inside MetaTrader 5 and
rem  leave that terminal running. AXIOM selects and attaches to that existing
rem  process only: it never asks for a password, starts MT5, calls login, or
rem  changes an account.
rem
rem  The workstation opens with no LIVE authorization, no broker arming, and
rem  no execution session started. Those are separate explicit controls.
rem ===================================================================
setlocal EnableExtensions
cd /d "%~dp0.."

set "PYTHON=%CD%\.venv\Scripts\python.exe"
set "PYTHON_LABEL=the project virtual environment (.venv)"
if exist "%PYTHON%" goto :have_python

set "ALLOW_SYSTEM="
for %%a in (%*) do if /i "%%a"=="--system-python" set "ALLOW_SYSTEM=1"
if defined ALLOW_SYSTEM goto :system_python

echo.
echo   The project virtual environment was not found:
echo       %CD%\.venv\Scripts\python.exe
echo.
echo   Create it once in this folder:
echo       py -3 -m venv .venv
echo       .venv\Scripts\python.exe -m pip install -e .
echo       .venv\Scripts\python.exe -m pip install MetaTrader5
echo.
echo   Nothing was connected or changed.
pause
exit /b 1

:system_python
set "PYTHON="
where py >nul 2>nul && set "PYTHON=py -3"
if not defined PYTHON where python >nul 2>nul && set "PYTHON=python"
if not defined PYTHON (
    echo Python was not found and there is no .venv.
    pause
    exit /b 1
)
set "PYTHON_LABEL=a system Python (NOT the project virtual environment)"

:have_python
set "LAUNCH_ARGS="
for %%a in (%*) do if /i not "%%a"=="--system-python" set "LAUNCH_ARGS=%LAUNCH_ARGS% %%a"

echo.
echo   Interpreter: %PYTHON_LABEL%
echo   Checking prerequisites...
%PYTHON% -m axiom_forex.workstation.launch --print-prerequisites

echo.
echo   Starting the AXIOM LIVE workstation...
echo.
%PYTHON% -m axiom_forex.workstation.launch%LAUNCH_ARGS%

if errorlevel 1 (
    echo.
    echo   The workstation stopped with an error. Nothing was changed on this machine.
    echo   Check that MetaTrader 5 is open and signed in, MetaTrader5 is installed
    echo   for this interpreter, and the requested local port is available.
    pause
    exit /b 1
)
endlocal
