@echo off
rem For trying the app from its source code. Users get the installer instead.
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  echo Python is needed for this. Install it from https://www.python.org/downloads/
  pause
  exit /b 1
)
echo Getting the app ready. The first time takes a few minutes...
py -3 -m pip install --quiet --disable-pip-version-check ".[app]"
if errorlevel 1 (
  echo Something went wrong. The messages above say what.
  pause
  exit /b 1
)
start "" pyw -3 -m saber2onenote.app
