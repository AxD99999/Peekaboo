; Inno Setup script for peekaboo. Built by GitHub Actions; see .github/workflows/build.yml.
; ISCC /DAppVersion=0.1.0 installer\peekaboo.iss

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6C1D9E7A-3F52-4B8E-9A1D-7E0B5C2F4A61}
AppName=peekaboo
AppVersion={#AppVersion}
AppPublisher=peekaboo
DefaultDirName={localappdata}\Programs\peekaboo
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=Output
OutputBaseFilename=peekaboo-setup
SetupIconFile=..\packaging\peekaboo.ico
UninstallDisplayIcon={app}\peekaboo.exe
UninstallDisplayName=peekaboo
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=no

[Messages]
FinishedLabel=peekaboo is installed and connected to Claude. Look for the eye icon by the clock.%n%nImportant: fully quit the Claude desktop app (right-click its icon by the clock, then Quit) and open it again, so it picks up peekaboo.

[Files]
Source: "..\dist\peekaboo\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion createallsubdirs
Source: "..\dist\peekaboo-mcp\*"; DestDir: "{app}\mcp"; Flags: recursesubdirs ignoreversion createallsubdirs

[Icons]
Name: "{userprograms}\peekaboo"; Filename: "{app}\peekaboo.exe"

[Registry]
; Start the tray app with Windows.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "peekaboo"; ValueData: """{app}\peekaboo.exe"""; Flags: uninsdeletevalue

[Run]
Filename: "{app}\peekaboo.exe"; Parameters: "--register"; StatusMsg: "Connecting peekaboo to Claude..."; Flags: runhidden waituntilterminated
Filename: "{app}\peekaboo.exe"; Description: "Start peekaboo now"; Flags: nowait postinstall skipifsilent
; "Check for updates" in the tray runs this installer with /SILENT /STARTAFTER=1: start the
; tray again afterwards (a plain silent install, like the CI test, doesn't).
Filename: "{app}\peekaboo.exe"; Flags: nowait; Check: StartAfterUpdate

[UninstallRun]
Filename: "{app}\peekaboo.exe"; Parameters: "--unregister"; Flags: runhidden waituntilterminated; RunOnceId: "Disconnect"
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM peekaboo.exe"; Flags: runhidden waituntilterminated; RunOnceId: "StopTray"
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM peekaboo-mcp.exe"; Flags: runhidden waituntilterminated; RunOnceId: "StopPlugin"

[Code]
function StartAfterUpdate: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:STARTAFTER|0}') = '1');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  { Stop an older copy so its files can be replaced. }
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM peekaboo.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM peekaboo-mcp.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := '';
end;
