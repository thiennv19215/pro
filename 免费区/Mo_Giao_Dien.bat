@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PYW="
for %%P in (pythonw.exe) do if not defined PYW if exist "%%~$PATH:P" set "PYW=pythonw"
if defined PYW (
  start "" %PYW% "gui_manager.py"
  exit /b 0
)

set "PY="
for %%P in (py.exe) do if not defined PY if exist "%%~$PATH:P" set "PY=py -3"
if not defined PY for %%P in (python.exe) do if not defined PY if exist "%%~$PATH:P" set "PY=python"
if not defined PY (
  echo [X] Python not found. Install Python 3.9+ first.
  pause
  exit /b 1
)

%PY% "gui_manager.py"
