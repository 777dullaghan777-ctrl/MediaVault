@echo off
setlocal EnableExtensions EnableDelayedExpansion

rem ============================================================================
rem  MediaVault - start the local backend (FastAPI + uvicorn).
rem
rem  * binds 127.0.0.1 only: single-user desktop app, never expose it on a LAN,
rem  * runs Alembic migrations by starting the app (bootstrap on lifespan),
rem  * waits for GET /api/v1/health, then opens the browser,
rem  * keeps a PID file (data\run\backend.pid) and logs (data\logs\).
rem
rem  Process launch is delegated to scripts\launch_backend.py: a plain
rem  subprocess call, so this script contains no hidden PowerShell, no
rem  execution-policy bypass and no obfuscated command line.
rem
rem  Optional: set MEDIAVAULT_PORT to run on another port (default 8000).
rem ============================================================================

set "SCRIPT_DIR=%~dp0"
pushd "%SCRIPT_DIR%.." || (echo [start] ERROR: cannot open the project folder & exit /b 1)
set "ROOT=%CD%"
popd

set "HOST=127.0.0.1"
set "PORT=8000"
if not "%MEDIAVAULT_PORT%"=="" set "PORT=%MEDIAVAULT_PORT%"

set "BACKEND_DIR=%ROOT%\backend"
set "PYTHON=%BACKEND_DIR%\.venv\Scripts\python.exe"
set "LAUNCHER=%ROOT%\scripts\launch_backend.py"
set "RUN_DIR=%ROOT%\data\run"
set "LOG_DIR=%ROOT%\data\logs"
set "PID_FILE=%RUN_DIR%\backend.pid"
set "HEALTH_URL=http://%HOST%:%PORT%/api/v1/health"
set "APP_URL=http://%HOST%:%PORT%/"

echo [start] MediaVault launcher
echo [start] Project: %ROOT%

if not exist "%BACKEND_DIR%\app\main.py" (
  echo [start] ERROR: backend not found at "%BACKEND_DIR%"
  exit /b 1
)
if not exist "%PYTHON%" (
  echo [start] ERROR: virtualenv python not found: "%PYTHON%"
  echo [start] Create it once with:
  echo           python -m venv backend\.venv
  echo           backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
  exit /b 1
)
if not exist "%LAUNCHER%" (
  echo [start] ERROR: launcher not found: "%LAUNCHER%"
  exit /b 1
)
if not exist "%RUN_DIR%" mkdir "%RUN_DIR%" >NUL 2>&1
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >NUL 2>&1

rem --- already running? -------------------------------------------------------
if exist "%PID_FILE%" (
  set "OLD_PID="
  set /p OLD_PID=<"%PID_FILE%"
  if not "!OLD_PID!"=="" (
    "%PYTHON%" -c "import sys, ctypes; h=ctypes.windll.kernel32.OpenProcess(0x1000,False,int(sys.argv[1])); c=ctypes.c_ulong(); sys.exit(0 if h and ctypes.windll.kernel32.GetExitCodeProcess(h,ctypes.byref(c)) and c.value==259 else 1)" !OLD_PID! >NUL 2>&1
    if not errorlevel 1 (
      echo [start] Backend is already running ^(PID !OLD_PID!^): %HEALTH_URL%
      echo [start] Stop it with: scripts\stop.bat
      exit /b 0
    )
  )
  echo [start] Removing stale PID file.
  del /q "%PID_FILE%" >NUL 2>&1
)

rem --- port must be free ------------------------------------------------------
netstat -ano -p TCP 2>NUL | findstr /C:"%HOST%:%PORT%" | findstr /C:"LISTENING" >NUL
if not errorlevel 1 (
  echo [start] ERROR: %HOST%:%PORT% is already in use.
  echo [start] Stop the other process or set MEDIAVAULT_PORT to a free port.
  exit /b 1
)

rem --- launch ----------------------------------------------------------------
echo [start] Starting backend on %HEALTH_URL% ...
"%PYTHON%" "%LAUNCHER%" --host %HOST% --port %PORT%
if errorlevel 1 (
  echo [start] ERROR: the launcher could not start the backend. See "%LOG_DIR%".
  exit /b 1
)
if not exist "%PID_FILE%" (
  echo [start] ERROR: the launcher did not write "%PID_FILE%".
  exit /b 1
)
set "BACKEND_PID="
set /p BACKEND_PID=<"%PID_FILE%"
echo [start] Process started, PID %BACKEND_PID%. Waiting for the health endpoint ...

rem --- health wait (max ~60s) -------------------------------------------------
set /a ATTEMPT=0
:WAIT_HEALTH
set /a ATTEMPT+=1
set "HTTP_CODE=000"
for /f "delims=" %%C in ('curl.exe -s -o NUL -w "%%{http_code}" --max-time 2 "%HEALTH_URL%" 2^>NUL') do set "HTTP_CODE=%%C"
if "%HTTP_CODE%"=="200" goto :HEALTHY
if !ATTEMPT! GEQ 60 goto :NOT_HEALTHY
ping -n 2 %HOST% >NUL
goto :WAIT_HEALTH

:HEALTHY
echo [start] Backend is up: %HEALTH_URL%
echo [start] PID %BACKEND_PID% written to "%PID_FILE%"
echo [start] Logs: "%LOG_DIR%\backend.log" / "%LOG_DIR%\backend.err.log"
echo [start] Stop it with: scripts\stop.bat
echo [start] Opening %APP_URL%
start "" "%APP_URL%"
exit /b 0

:NOT_HEALTHY
echo [start] ERROR: backend did not answer %HEALTH_URL% within 60s. Stopping PID %BACKEND_PID%.
taskkill /PID %BACKEND_PID% /T /F >NUL 2>&1
del /q "%PID_FILE%" >NUL 2>&1
if exist "%LOG_DIR%\backend.err.log" (
  echo [start] --- last lines of backend.err.log ---
  "%PYTHON%" -c "import sys;print(''.join(open(sys.argv[1],encoding='utf-8',errors='replace').readlines()[-20:]))" "%LOG_DIR%\backend.err.log"
)
if exist "%LOG_DIR%\backend.log" (
  echo [start] --- last lines of backend.log ---
  "%PYTHON%" -c "import sys;print(''.join(open(sys.argv[1],encoding='utf-8',errors='replace').readlines()[-20:]))" "%LOG_DIR%\backend.log"
)
exit /b 1
