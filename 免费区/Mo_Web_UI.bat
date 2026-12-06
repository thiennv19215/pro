@echo off
chcp 65001 >nul
setlocal EnableExtensions
title Google AI Pro Trial Manager - Launcher
cd /d "%~dp0"

if exist "%~dp0..\Chay_Giao_Dien_Web.bat" (
  call "%~dp0..\Chay_Giao_Dien_Web.bat"
  exit /b %errorlevel%
)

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
  echo [!] Dang tu dong cai Python 3.11 qua winget...
  winget install -e --id Python.Python.3.11 --accept-package-agreements --accept-source-agreements
  set "PY=python"
)

%PY% -c "import frida; raise SystemExit(0 if frida.__version__.startswith('16.7.') else 1)" >nul 2>nul
if errorlevel 1 (
  echo [*] Dang tu dong cai frida==16.7.19...
  %PY% -m pip install --upgrade pip
  %PY% -m pip install "frida==16.7.19"
)

%PY% "web_ui.py" --open-browser
if errorlevel 1 pause
