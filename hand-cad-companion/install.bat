@echo off
setlocal
cd /d "%~dp0"
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
  echo Python 3.11 or later is necessary. Get it from https://www.python.org/downloads/
  pause
  exit /b 1
)
%PY% -m venv .venv || goto fail
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto fail
echo.
echo Installation is complete. Start run.bat.
pause
exit /b 0
:fail
echo.
echo Installation failed. Read the messages above.
pause
exit /b 1
