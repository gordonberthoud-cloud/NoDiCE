; NoDiCE installer (Inno Setup 6). Built by .github/workflows/build-exe.yml:
;   iscc /DMyAppVersion=0.3.2 NoDiCE.iss   ->  dist\NoDiCE-Setup.exe
;
; Installs NoDiCE (one-folder build, fast to start) into Program Files, adds Start Menu + optional desktop
; shortcuts and a normal "Apps & features" uninstall entry. The in-app
; Check for Updates downloads a newer NoDiCE-Setup.exe and runs it with
; /VERYSILENT ... /RELAUNCH=1 (no installer window), which closes NoDiCE, upgrades it in place, and
; starts it again.

#ifndef MyAppVersion
  #define MyAppVersion "0.0.0"
#endif
#define MyAppName "NoDiCE"
#define MyAppExe "NoDiCE.exe"

[Setup]
; Never change AppId: it's how Windows knows a new installer is an upgrade.
AppId={{5B92A32F-1E8C-466D-9782-80A9C889F02E}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=NoDiCE
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\{#MyAppExe}
UninstallDisplayName={#MyAppName}
SetupIconFile=assets\nodice.ico
OutputDir=dist
OutputBaseFilename=NoDiCE-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
CloseApplications=yes
RestartApplications=no
VersionInfoVersion={#MyAppVersion}

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
; One-folder build (fast start): NoDiCE.exe plus its _internal\ folder.
Source: "dist\folder\NoDiCE\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"
Name: "{group}\Repair {#MyAppName} (reinstall or older version)"; Filename: "{app}\{#MyAppExe}"; Parameters: "--repair"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon

[Run]
; Normal install: offer "Launch NoDiCE" on the last page.
Filename: "{app}\{#MyAppExe}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent runasoriginaluser
; Update from inside NoDiCE (silent): start the new version automatically.
Filename: "{app}\{#MyAppExe}"; Flags: nowait runasoriginaluser; Check: IsRelaunch

[InstallDelete]
; Clear the previous version's libraries so nothing stale is left behind.
Type: filesandordirs; Name: "{app}\_internal"
; Leftovers from the portable self-updater, if someone copied one in.
Type: files; Name: "{app}\NoDiCE.exe.old"
Type: files; Name: "{app}\NoDiCE.new.exe"

[Code]
function IsRelaunch: Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;
