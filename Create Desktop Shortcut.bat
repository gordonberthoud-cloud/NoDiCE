@echo off
REM ============================================================
REM  Double-click once to put a "NoDiCE" shortcut on your
REM  Desktop that uses the NoDiCE icon. Launch from there.
REM ============================================================
setlocal
set "HERE=%~dp0"
set "TARGET=%HERE%NoDiCE.bat"
set "ICON=%HERE%assets\nodice.ico"

powershell -NoProfile -Command ^
  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\NoDiCE.lnk');" ^
  "$s.TargetPath='%TARGET%';" ^
  "$s.WorkingDirectory='%HERE%';" ^
  "$s.IconLocation='%ICON%';" ^
  "$s.WindowStyle=1;" ^
  "$s.Save()"

if errorlevel 1 (
  echo.
  echo Could not create the shortcut automatically.
  echo You can still launch NoDiCE by double-clicking NoDiCE.bat.
) else (
  echo.
  echo Done. Look for the "NoDiCE" icon on your Desktop.
)
echo.
pause
