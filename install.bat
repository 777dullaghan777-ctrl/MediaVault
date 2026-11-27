@echo off
chcp 65001 >NUL
setlocal EnableExtensions EnableDelayedExpansion

rem ============================================================================
rem  MediaVault — One-Click Installer for Windows
rem
rem  Installs all dependencies strictly inside this project folder:
rem    - backend\.venv       (isolated Python environment)
rem    - frontend\dist       (compiled web interface)
rem    - .env                (local config template, if not present)
rem ============================================================================

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
cd /d "%ROOT%"

echo ============================================================
echo   MediaVault — Установка приложения
echo ============================================================
echo.
echo Папка установки: %ROOT%
echo Все файлы устанавливаются строго внутрь этой папки.
echo.

rem --- 1. Check Python --------------------------------------------------------
set "PY_CMD="
where python >NUL 2>&1
if not errorlevel 1 (
  python --version >NUL 2>&1
  if not errorlevel 1 set "PY_CMD=python"
)
if "%PY_CMD%"=="" (
  where py >NUL 2>&1
  if not errorlevel 1 (
    py -3 --version >NUL 2>&1
    if not errorlevel 1 set "PY_CMD=py -3"
  )
)
if "%PY_CMD%"=="" (
  echo [ОШИБКА] Не найден Python 3.11+.
  echo.
  echo Скачайте и установите Python с официального сайта:
  echo   https://www.python.org/downloads/
  echo ВАЖНО: при установке поставьте галочку "Add python.exe to PATH".
  echo После установки запустите install.bat ещё раз.
  echo.
  pause
  exit /b 1
)
for /f "delims=" %%V in ('%PY_CMD% --version 2^>^&1') do echo [OK] Найден %%V

rem --- 2. Check Node.js & npm -------------------------------------------------
where node >NUL 2>&1
if errorlevel 1 (
  echo [ОШИБКА] Не найден Node.js 18+.
  echo.
  echo Скачайте и установите Node.js ^(LTS^) с официального сайта:
  echo   https://nodejs.org/
  echo После установки запустите install.bat ещё раз.
  echo.
  pause
  exit /b 1
)
where npm >NUL 2>&1
if errorlevel 1 (
  echo [ОШИБКА] Не найден npm ^(обычно ставится вместе с Node.js^).
  echo Переустановите Node.js LTS: https://nodejs.org/
  echo.
  pause
  exit /b 1
)
for /f "delims=" %%V in ('node --version 2^>^&1') do echo [OK] Найден Node.js %%V
echo.

rem --- 3. Create Python virtualenv & install backend deps ---------------------
echo [1/4] Подготовка изолированного Python-окружения ^(backend\.venv^)...
if not exist "%ROOT%\backend\.venv\Scripts\python.exe" (
  %PY_CMD% -m venv "%ROOT%\backend\.venv"
  if errorlevel 1 (
    echo [ОШИБКА] Не удалось создать виртуальное окружение Python.
    pause
    exit /b 1
  )
) else (
  echo       Окружение уже существует, пропускаем создание.
)

echo [2/4] Установка библиотек backend ^(может занять 1-2 минуты^)...
"%ROOT%\backend\.venv\Scripts\python.exe" -m pip install --upgrade pip >NUL 2>&1
"%ROOT%\backend\.venv\Scripts\python.exe" -m pip install -r "%ROOT%\backend\requirements.txt"
if errorlevel 1 (
  echo [ОШИБКА] Не удалось установить зависимости Python.
  pause
  exit /b 1
)

rem --- 4. Build frontend ------------------------------------------------------
echo.
echo [3/4] Установка и сборка интерфейса ^(frontend^)...
pushd "%ROOT%\frontend" || (
  echo [ОШИБКА] Папка frontend не найдена.
  pause
  exit /b 1
)
if exist "package-lock.json" (
  call npm ci
) else (
  call npm install
)
if errorlevel 1 (
  popd
  echo [ОШИБКА] Не удалось установить пакеты Node.js.
  pause
  exit /b 1
)
call npm run build
if errorlevel 1 (
  popd
  echo [ОШИБКА] Не удалось собрать интерфейс frontend.
  pause
  exit /b 1
)
popd

rem --- 5. Create .env from template if missing --------------------------------
echo.
echo [4/4] Проверка файла конфигурации .env...
if not exist "%ROOT%\.env" (
  if exist "%ROOT%\.env.example" (
    copy /Y "%ROOT%\.env.example" "%ROOT%\.env" >NUL
    echo       Создан файл .env из шаблона .env.example.
  )
) else (
  echo       Файл .env уже существует, оставлен без изменений.
)

echo.
echo ============================================================
echo   Готово! MediaVault успешно установлен.
echo ============================================================
echo.
echo Для запуска приложения используйте двойной клик по:
echo   MediaVault.bat  ^(или MediaVault.vbs для тихого запуска^)
echo.
set /p "RUN_NOW=Запустить MediaVault прямо сейчас? [Y/n]: "
if /I "%RUN_NOW%"=="n" exit /b 0
if /I "%RUN_NOW%"=="нет" exit /b 0
call "%ROOT%\MediaVault.bat"
exit /b 0
