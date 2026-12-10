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
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Exec('taskkill', '/F /IM DollaDollaBill.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(500);
  Result := '';
end;

[Run]
Filename: "{app}\DollaDollaBill.exe"; Description: "Launch DollaDollaBill"; \
    Flags: nowait postinstall skipifsilent
