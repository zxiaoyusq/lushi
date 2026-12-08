@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo Missing Python environment. See README.md for installation steps.
  pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" "%~dp0run.py"

