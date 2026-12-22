# Run by the Windows build: installs the current release, updates it with the
# installer just built (same switches as Check for Updates), and checks that the
# NoDiCE it starts shows its window, answers, survives being resized, moved and
# minimised, sits idle, writes no errors, and closes.
param([string]$Setup, [string]$Version)
$ErrorActionPreference = "Stop"

function Fail($why) {
    Get-ChildItem "$env:LOCALAPPDATA/NoDiCE" -Recurse -Filter "*.log" -ErrorAction SilentlyContinue |
        ForEach-Object { "--- $($_.Name)"; Get-Content $_.FullName -Tail 60 }
    throw $why
}

Add-Type -AssemblyName System.Windows.Forms, System.Drawing
Add-Type @"
using System; using System.Runtime.InteropServices;
public static class Win {
  [DllImport("user32.dll")] public static extern bool MoveWindow(IntPtr h, int x, int y, int w, int t, bool paint);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int how);
}
"@
function Picture($name) {
    $b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
    $bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    try { $g.CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size); $bmp.Save("$PWD/window-$name.png") }
    catch { "no picture: $_" }
    finally { $g.Dispose(); $bmp.Dispose() }
}
function Install($file, $relaunch) {
    $p = Start-Process $file -PassThru -ArgumentList `
        "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /RELAUNCH=$relaunch"
    $null = $p.Handle
    if (-not $p.WaitForExit(180000)) { $p.Kill(); Fail "$file never finished" }
    if ($p.ExitCode -ne 0) { Fail "$file ended with $($p.ExitCode)" }
}

$folders = "$env:ProgramFiles/NoDiCE", "${env:ProgramFiles(x86)}/NoDiCE"
gh release download --repo $env:GITHUB_REPOSITORY --pattern NoDiCE-Setup.exe --dir previous
if ($LASTEXITCODE -ne 0) { Fail "couldn't get the current release" }
Install "previous/NoDiCE-Setup.exe" 0
$exe = $folders | ForEach-Object { "$_/NoDiCE.exe" } | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $exe) { Fail "the current release didn't install" }
$before = (Get-FileHash $exe).Hash

Install $Setup 1
if ((Get-FileHash $exe).Hash -eq $before) { Fail "the update left the old program in place" }
$key = "HKLM:/SOFTWARE/WOW6432Node/Microsoft/Windows/CurrentVersion/Uninstall/*",
       "HKLM:/SOFTWARE/Microsoft/Windows/CurrentVersion/Uninstall/*"
$shown = (Get-ItemProperty $key -ErrorAction SilentlyContinue | Where-Object DisplayName -eq "NoDiCE").DisplayVersion
"installed version: $shown (built: $Version)"
if ($shown -ne $Version) { Fail "Windows lists version '$shown'" }

$app = $null
foreach ($i in 1..60) {
    $app = Get-Process NoDiCE -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowTitle } | Select-Object -First 1
    if ($app) { break }
    Start-Sleep 1
}
if (-not $app) { Picture "missing"; Fail "the update didn't start NoDiCE" }
"window: '$($app.MainWindowTitle)' after $i s"
Start-Sleep 5
Picture "start"

$h = $app.MainWindowHandle
foreach ($i in (0..20) + (20..0)) {
    $null = [Win]::MoveWindow($h, 10 + $i, 10 + $i, 1300 - 14 * $i, 860 - 8 * $i, $true)
    Start-Sleep -Milliseconds 40
}
$null = [Win]::ShowWindow($h, 6); Start-Sleep 1; $null = [Win]::ShowWindow($h, 9)
Start-Sleep 3
$app.Refresh()
if ($app.HasExited) { Fail "NoDiCE closed while its window was resized" }
if (-not $app.Responding) { Picture "stuck"; Fail "NoDiCE stopped answering" }
Picture "resized"

$cpu = $app.TotalProcessorTime.TotalSeconds
foreach ($i in 1..10) {
    Start-Sleep 1; $app.Refresh()
    if (-not $app.Responding) { Picture "stuck"; Fail "NoDiCE stopped answering" }
}
$busy = ($app.TotalProcessorTime.TotalSeconds - $cpu) / 10
"processor use while idle: {0:P0} of one core" -f $busy
if ($busy -gt 0.5) { Fail "NoDiCE is busy doing nothing" }

$null = $app.CloseMainWindow()
if (-not $app.WaitForExit(15000)) { Picture "closing"; Fail "NoDiCE didn't close" }
# The crash log always gets one "started" line; anything more is a crash.
$logs = Get-ChildItem "$env:LOCALAPPDATA/NoDiCE" -Recurse -Include "NoDiCE-errors.log", "NoDiCE-crash.log" `
    -ErrorAction SilentlyContinue
if (-not ($logs | Where-Object Name -eq "NoDiCE-crash.log")) { Fail "no log to check" }
$errors = $logs | Get-Content | Where-Object { $_.Trim() -and $_ -notmatch "^--- NoDiCE v\S+ started .* ---$" }
if ($errors) { Fail "NoDiCE wrote errors" }
"NoDiCE updated, started, resized, sat idle and closed without an error."
