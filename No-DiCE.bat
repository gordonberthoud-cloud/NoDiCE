@echo off
REM ============================================================
REM  Double-click this file to open the No-DiCE window.
REM  First run only: it installs the bits it needs, then starts.
REM ============================================================
cd /d "%~dp0"

python -c "import sys" >nul 2>&1
if errorlevel 1 (
  echo.
  echo No-DiCE needs Python 3.9 or newer.
  echo   * Install it from https://www.python.org/downloads/
  echo   * On the first installer screen, tick "Add Python to PATH".
  echo   * Then double-click this file again.
  echo.
  pause
  exit /b 1
)

REM First-time setup: install the styled-window + plotting packages if missing.
python -m nodice.bootstrap
if errorlevel 1 (
  echo.
  echo No-DiCE could not finish first-time setup (see messages above).
  pause
  exit /b 1
)

python -m nodice.ui.app
if errorlevel 1 (
  echo.
  echo No-DiCE hit an error while running (see messages above).
  pause
)
