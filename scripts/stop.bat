@echo off
setlocal EnableExtensions EnableDelayedExpansion

rem ============================================================================
rem  MediaVault - stop all desktop application and backend processes.
rem
rem  * Stops desktop supervisor, browser window, and backend server processes.
rem  * Releases port 8000 (or configured MEDIAVAULT_PORT).
rem  * Does not modify data\mediavault.db (SQLite checkpoints cleanly).
rem ============================================================================

set "SCRIPT_DIR=%~dp0"
pushd "%SCRIPT_DIR%.." || (echo [stop] ERROR: cannot open the project folder & exit /b 1)
set "ROOT=%CD%"
popd

set "PYTHON=%ROOT%\backend\.venv\Scripts\python.exe"
set "DESKTOP_APP=%ROOT%\scripts\desktop_app.py"

if exist "%PYTHON%" (
  if exist "%DESKTOP_APP%" (
    "%PYTHON%" "%DESKTOP_APP%" --stop %*
    exit /b %ERRORLEVEL%
  )
)

set "PID_FILE=%ROOT%\data\run\backend.pid"
set "DESKTOP_PID_FILE=%ROOT%\data\run\desktop_app.pid"
set "BROWSER_PID_FILE=%ROOT%\data\run\browser.pid"

if exist "%DESKTOP_PID_FILE%" (
  set "DESK_PID="
  set /p DESK_PID=<"%DESKTOP_PID_FILE%"
  if not "!DESK_PID!"=="" (
    taskkill /PID !DESK_PID! /T /F >NUL 2>&1
  )
  del /q "%DESKTOP_PID_FILE%" >NUL 2>&1
)

if exist "%BROWSER_PID_FILE%" (
  set "BR_PID="
  set /p BR_PID=<"%BROWSER_PID_FILE%"
  if not "!BR_PID!"=="" (
    taskkill /PID !BR_PID! /T /F >NUL 2>&1
  )
  del /q "%BROWSER_PID_FILE%" >NUL 2>&1
)

if exist "%PID_FILE%" (
  set "BACKEND_PID="
  set /p BACKEND_PID=<"%PID_FILE%"
  if not "!BACKEND_PID!"=="" (
    taskkill /PID !BACKEND_PID! /T /F >NUL 2>&1
  )
  del /q "%PID_FILE%" >NUL 2>&1
)

echo [stop] MediaVault stopped.
exit /b 0
