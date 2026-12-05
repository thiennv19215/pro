@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Pro trial stacking

set "PY="
for %%P in (py.exe) do if not defined PY if exist "%%~$PATH:P" set "PY=py -3"
if not defined PY for %%P in (python.exe) do if not defined PY if exist "%%~$PATH:P" set "PY=python"
if not defined PY (
  echo [X] Python not found. Install Python 3.9+ first.
  pause & exit /b 1
)

echo ============================================================
echo   Google AI Pro free trial stacking
echo ============================================================
echo.
echo   What this does:
echo     1. scan all known free Pro trial SKUs
echo     2. sort by duration (short first, long last)
echo     3. open ONE checkout with all of them stacked
echo.
echo   TODAY CHARGE: US$0.00
echo.
echo   You must tap [Subscribe] TWICE by hand.
echo   Do NOT disconnect the network during "processing".
echo ============================================================
echo.
echo --- Online devices ---
%PY% "pro_trials.py" --list-devices
echo.
echo Copy the serial you want (e.g. 127.0.0.1:16448)
set /p "SERIAL=Serial: "
if "%SERIAL%"=="" (
  echo.
  echo [X] Serial is required when multiple devices are online.
  pause & exit /b 1
)
echo.

%PY% "pro_trials.py" --serial %SERIAL%

echo.
pause