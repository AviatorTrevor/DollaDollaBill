; DollaDollaBill Installer - Inno Setup Script
; Requires Inno Setup 6+ (https://jrsoftware.org/isinfo.php)
; Compiled automatically by build.bat (double-click it) - no need to run this by hand.

[Setup]
AppName=DollaDollaBill
AppVersion=1.0.0
AppPublisher=Trevor
DefaultDirName={autopf}\DollaDollaBill
DefaultGroupName=DollaDollaBill
OutputDir=Output
OutputBaseFilename=DollaDollaBill_Setup
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=lowest
WizardStyle=modern
CloseApplications=force
CloseApplicationsFilter=*.exe

[Files]
Source: "..\dist\DollaDollaBill\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{group}\DollaDollaBill"; Filename: "{app}\DollaDollaBill.exe"
Name: "{group}\Uninstall DollaDollaBill"; Filename: "{uninstallexe}"

[Registry]
; Auto-start on Windows login (starts minimized to tray)
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; \
    ValueType: string; ValueName: "DollaDollaBill"; \
    ValueData: """{app}\DollaDollaBill.exe"" --background"; \
    Flags: uninsdeletevalue

[Code]
function IsProcessRunning(const ExeName: String): Boolean;
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{cmd}'),
    '/C tasklist /FI "IMAGENAME eq ' + ExeName + '" 2>NUL | find /I "' + ExeName + '" >NUL',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := (ResultCode = 0);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
  Attempts: Integer;
begin
  Exec('taskkill', '/F /IM DollaDollaBill.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  // Wait for the OS to actually release the process's file handles (DLLs, etc.)
  // instead of guessing with a fixed sleep - avoids a sharing-violation on slow disks/AV scans.
  Attempts := 0;
  while IsProcessRunning('DollaDollaBill.exe') and (Attempts < 10) do
  begin
    Sleep(300);
    Attempts := Attempts + 1;
  end;
  Result := '';
end;

[Run]
Filename: "{app}\DollaDollaBill.exe"; Description: "Launch DollaDollaBill"; \
    Flags: nowait postinstall skipifsilent
