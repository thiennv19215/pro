@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Scan free Pro trials only
set "PY="
for %%P in (py.exe) do if not defined PY if exist "%%~$PATH:P" set "PY=py -3"
if not defined PY for %%P in (python.exe) do if not defined PY if exist "%%~$PATH:P" set "PY=python"
if not defined PY ( echo [X] Python not found. & pause & exit /b 1 )
echo Scan only. No checkout will be opened.
echo.
echo --- Online devices ---
%PY% "pro_trials.py" --list-devices
echo.
set /p "SERIAL=Serial: "
if "%SERIAL%"=="" ( echo. & echo [X] Serial required. & pause & exit /b 1 )
echo.
%PY% "pro_trials.py" --scan --serial %SERIAL%
echo.
pause