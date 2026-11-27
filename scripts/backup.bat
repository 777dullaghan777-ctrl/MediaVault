@echo off
setlocal EnableExtensions EnableDelayedExpansion

rem ============================================================================
rem  MediaVault - create a backup archive of the local database.
rem
rem  Runs the shared backup service (backend\app\services\backup_service.py) as
rem  a CLI, so it works whether or not the web app is running:
rem
rem    * consistent snapshot through the SQLite online-backup API,
rem    * ZIP with manifest.json + database/mediavault.db only (allow-list),
rem    * SHA-256 + row counts recorded in the manifest,
rem    * no .env, no logs, no WAL/SHM sidecars, no API keys inside the archive,
rem    * archive written to data\backups\mediavault-<timestamp>.zip.
rem
rem  Optional: set MEDIAVAULT_BACKUP_DIR to write the archive elsewhere.
rem ============================================================================

set "SCRIPT_DIR=%~dp0"
pushd "%SCRIPT_DIR%.." || (echo [backup] ERROR: cannot open the project folder & exit /b 1)
set "ROOT=%CD%"
popd

set "BACKEND_DIR=%ROOT%\backend"
set "PYTHON=%BACKEND_DIR%\.venv\Scripts\python.exe"
set "DATABASE=%ROOT%\data\mediavault.db"
set "BACKUP_DIR=%ROOT%\data\backups"
if not "%MEDIAVAULT_BACKUP_DIR%"=="" set "BACKUP_DIR=%MEDIAVAULT_BACKUP_DIR%"

echo [backup] MediaVault backup
echo [backup] Database: "%DATABASE%"

if not exist "%PYTHON%" (
  echo [backup] ERROR: virtualenv python not found: "%PYTHON%"
  exit /b 1
)
if not exist "%DATABASE%" (
  echo [backup] ERROR: database not found: "%DATABASE%"
  echo [backup] Start the app once ^(scripts\start.bat^) so the schema is created.
  exit /b 1
)
if not exist "%BACKUP_DIR%" mkdir "%BACKUP_DIR%" >NUL 2>&1

pushd "%BACKEND_DIR%" || (echo [backup] ERROR: cannot open "%BACKEND_DIR%" & exit /b 1)
"%PYTHON%" -m app.services.backup_service create --database "%DATABASE%" --output "%BACKUP_DIR%\mediavault-%DATE:~-4%%DATE:~3,2%%DATE:~0,2%-%TIME:~0,2%%TIME:~3,2%%TIME:~6,2%.zip" --note "created by scripts\backup.bat"
set "RESULT=%ERRORLEVEL%"
popd

if not "%RESULT%"=="0" (
  echo.
  echo [backup] FAILED. The database was not modified. See the messages above.
  exit /b 1
)

echo.
echo [backup] OK. Archives in "%BACKUP_DIR%":
dir /b /o-d "%BACKUP_DIR%\*.zip" 2>NUL
echo [backup] Restore is deliberately not automated here: use the app's
echo [backup] backup screen, or the CLI with --confirm, after reading the docs.
exit /b 0
