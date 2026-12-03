@echo off
REM ============================================================
REM  Double-click this file to open the No-DiCE window.
REM ============================================================
cd /d "%~dp0"
python -m nodice.ui.app
if errorlevel 1 (
  echo.
  echo No-DiCE could not start.
  echo   * Make sure Python 3.9 or newer is installed.
  echo   * When installing Python, tick "Add Python to PATH".
  echo   * Then double-click this file again.
  echo.
  pause
)
