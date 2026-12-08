@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "%~dp0tools\start_local.ps1" %*
if errorlevel 1 (
  echo Local startup failed. Run tools\start_local.ps1 -ServerOnly in PowerShell for details.
  exit /b 1
)
