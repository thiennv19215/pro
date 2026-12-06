@echo off
chcp 65001 >nul
setlocal EnableExtensions
title Google AI Pro Trial Manager - Launcher

:: 1. Tim thu muc chua web_ui.py (thuan ASCII de chay muot tren moi ngon ngu Windows)
set "APP_DIR="
if exist "%~dp0web_ui.py" set "APP_DIR=%~dp0"
if not defined APP_DIR (
  for /d %%D in ("%~dp0*") do (
    if exist "%%~fD\web_ui.py" set "APP_DIR=%%~fD"
  )
)
if not defined APP_DIR (
  echo [X] Khong tim thay file web_ui.py trong thu muc nay!
  pause
  exit /b 1
)
cd /d "%APP_DIR%"

:: 2. Tu dong do tim Python 3 (hoac tu cai qua winget neu may moi tinh chua co Python)
set "PY="
where py >nul 2>nul && (py -3 --version >nul 2>nul && set "PY=py -3")
if not defined PY (
  where python >nul 2>nul && (python -c "import sys; raise SystemExit(0 if sys.version_info[0]>=3 else 1)" >nul 2>nul && set "PY=python")
)
if not defined PY (
  for /d %%P in ("%LocalAppData%\Programs\Python\Python3*") do (
    if exist "%%~fP\python.exe" set "PY="%%~fP\python.exe""
  )
)

if not defined PY (
  echo ============================================================
  echo   May nay chua cai Python 3. Dang tu dong cai Python 3.11...
  echo ============================================================
  where winget >nul 2>nul
  if errorlevel 1 (
    echo [X] May chua co winget. Vui long tai Python 3.11 tai: https://www.python.org/downloads/
    start "" "https://www.python.org/downloads/"
    pause
    exit /b 1
  )
  winget install -e --id Python.Python.3.11 --accept-package-agreements --accept-source-agreements
  for /d %%P in ("%LocalAppData%\Programs\Python\Python3*") do (
    if exist "%%~fP\python.exe" set "PY="%%~fP\python.exe""
  )
  if not defined PY set "PY=python"
)

:: 3. Tu dong kiem tra va cai thu vien frida==16.7.19 neu may moi chua co
%PY% -c "import frida; raise SystemExit(0 if frida.__version__.startswith('16.7.') else 1)" >nul 2>nul
if errorlevel 1 (
  echo ============================================================
  echo   Lan dau chay tren may nay: Dang cai dat thu vien frida...
  echo ============================================================
  %PY% -m pip install --upgrade pip
  %PY% -m pip install "frida==16.7.19"
  if errorlevel 1 (
    echo [X] Cai dat frida that bai. Kiem tra ket noi mang roi thu lai!
    pause
    exit /b 1
  )
)

:: 4. Khoi dong Web UI & tu mo trinh duyet (neu dang chay san thi chi mo tab trinh duyet)
%PY% "web_ui.py" --open-browser
if errorlevel 1 pause
