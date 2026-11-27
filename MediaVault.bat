@echo off
setlocal EnableExtensions EnableDelayedExpansion

rem ============================================================================
rem  MediaVault Desktop Application Launcher
rem
rem  Launches the FastAPI backend and dedicated standalone desktop window.
rem  When the window is closed, all backend processes are cleanly terminated.
rem ============================================================================

set "SCRIPT_DIR=%~dp0"
set "ROOT=%SCRIPT_DIR%"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
cd /d "%ROOT%"

set "PYTHON=%ROOT%\backend\.venv\Scripts\python.exe"
set "PYTHONW=%ROOT%\backend\.venv\Scripts\pythonw.exe"
set "DESKTOP_APP=%ROOT%\scripts\desktop_app.py"

if not exist "%DESKTOP_APP%" (
  echo [MediaVault] ERROR: Application script not found: "%DESKTOP_APP%"
  pause
  exit /b 1
)

if not exist "%PYTHON%" (
  echo [MediaVault] ERROR: Virtual environment not found at "%ROOT%\backend\.venv"
  echo Please set up the environment with:
  echo   python -m venv backend\.venv
  echo   backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
  pause
  exit /b 1
)

set "FOREGROUND=0"
for %%A in (%*) do (
  if /I "%%A"=="--debug" set "FOREGROUND=1"
  if /I "%%A"=="--help" set "FOREGROUND=1"
  if /I "%%A"=="-h" set "FOREGROUND=1"
  if /I "%%A"=="--no-browser" set "FOREGROUND=1"
  if /I "%%A"=="--stop" set "FOREGROUND=1"
)

if "%FOREGROUND%"=="1" (
  "%PYTHON%" "%DESKTOP_APP%" %*
  exit /b %ERRORLEVEL%
)

if exist "%PYTHONW%" (
  start "" "%PYTHONW%" "%DESKTOP_APP%" %*
) else (
  start "" "%PYTHON%" "%DESKTOP_APP%" %*
)
exit /b 0
