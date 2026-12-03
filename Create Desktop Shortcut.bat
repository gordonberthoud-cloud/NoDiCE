@echo off
REM ============================================================
REM  Double-click once to put a "No-DiCE" shortcut on your
REM  Desktop that uses the No-DiCE icon. Launch from there.
REM ============================================================
setlocal
set "HERE=%~dp0"
set "TARGET=%HERE%No-DiCE.bat"
set "ICON=%HERE%assets\no-dice.ico"

powershell -NoProfile -Command ^
  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\No-DiCE.lnk');" ^
  "$s.TargetPath='%TARGET%';" ^
  "$s.WorkingDirectory='%HERE%';" ^
  "$s.IconLocation='%ICON%';" ^
  "$s.WindowStyle=7;" ^
  "$s.Save()"

if errorlevel 1 (
  echo.
  echo Could not create the shortcut automatically.
  echo You can still launch No-DiCE by double-clicking No-DiCE.bat.
) else (
  echo.
  echo Done. Look for the "No-DiCE" icon on your Desktop.
)
echo.
pause
