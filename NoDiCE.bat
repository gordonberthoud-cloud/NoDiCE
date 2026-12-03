@echo off
REM ============================================================
REM  Double-click this file to open the NoDiCE window.
REM  (Most people should just use NoDiCE.exe instead - no Python needed.)
REM
REM  This launcher never fails silently: it shows each step, writes
REM  everything to NoDiCE-launch.log next to this file, and stops with
REM  a clear message if anything goes wrong.
REM
REM  Written with labels/goto instead of ( ) blocks on purpose: a ")"
REM  inside an echo in a ( ) block ends the block early in cmd.exe.
REM ============================================================
setlocal
cd /d "%~dp0"
title NoDiCE launcher
set "LOG=%~dp0NoDiCE-launch.log"
echo NoDiCE launcher started %DATE% %TIME% > "%LOG%"

echo.
echo  NoDiCE launcher
echo  ---------------
echo  [1/3] Looking for Python...

REM Prefer the "py" launcher: python.org installs it even when
REM "Add Python to PATH" was not ticked.
set "PY="
py -3 -c "import sys" >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if defined PY goto have_python
python -c "import sys" >nul 2>&1
if not errorlevel 1 set "PY=python"
if defined PY goto have_python
goto no_python

:have_python
for /f "delims=" %%V in ('%PY% -c "import sys; print(sys.version.split()[0])"') do set "PYVER=%%V"
echo        Found Python %PYVER%  [%PY%]
echo Python: %PY% %PYVER% >> "%LOG%"

echo  [2/3] Checking the parts NoDiCE needs - first run installs them, about a minute...
%PY% -m nodice.bootstrap "%LOG%"
if errorlevel 1 goto setup_failed

echo  [3/3] Opening NoDiCE...
echo Starting app >> "%LOG%"
%PY% -m nodice.ui.app 2>> "%LOG%"
if errorlevel 1 goto app_failed
echo App closed normally >> "%LOG%"
goto :eof

:no_python
echo No Python found >> "%LOG%"
echo.
echo  NoDiCE could not find Python on this computer.
echo.
echo  Easiest fix: use NoDiCE.exe instead - it needs no Python at all.
echo.
echo  Or install Python 3.9 or newer from https://www.python.org/downloads/
echo  and on the first installer screen tick "Add Python to PATH",
echo  then double-click this file again.
echo.
echo  A log was saved to: %LOG%
pause
exit /b 1

:setup_failed
echo Setup failed >> "%LOG%"
echo.
echo  NoDiCE could not finish first-time setup - see the messages above.
echo  Check your internet connection and try again.
echo  A log was saved to: %LOG%  - send it over if it keeps failing.
pause
exit /b 1

:app_failed
echo.
echo  NoDiCE hit an error. The last lines of the log:
echo  ------------------------------------------------
powershell -NoProfile -Command "Get-Content -Tail 25 -LiteralPath $env:LOG" 2>nul
echo  ------------------------------------------------
echo  Full log: %LOG%  - send it over so it can be fixed.
pause
exit /b 1
