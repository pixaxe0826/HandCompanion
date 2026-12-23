@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Start install.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m companion --check-solidworks
pause
