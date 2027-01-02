#define MyAppName "ARX"
#ifndef MyAppVersion
#define MyAppVersion "0.1.0"
#endif
#define MyAppPublisher "ARX"

[Setup]
AppId={{374F660E-B25E-4994-85BA-E70DB1F71650}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\ARX
DefaultGroupName=ARX
OutputDir=..\..\dist\installer
OutputBaseFilename=arx-{#MyAppVersion}-windows-x64-setup
Compression=lzma
SolidCompression=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64

[Files]
Source: "..\..\dist\windows-x64\arx-gui.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\dist\windows-x64\arx-cli.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\dist\windows-x64\README.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\dist\windows-x64\RELEASE_NOTES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\ARX"; Filename: "{app}\arx-gui.exe"
Name: "{autodesktop}\ARX"; Filename: "{app}\arx-gui.exe"

[Run]
Filename: "{app}\arx-gui.exe"; Description: "Launch ARX"; Flags: nowait postinstall skipifsilent

[Code]
function InitializeSetup(): Boolean;
var
  InstallDir: String;
  Found: Boolean;
begin
  Found := RegQueryStringValue(HKLM, 'SOFTWARE\WinFsp', 'InstallDir', InstallDir);
  if not Found then
    Found := RegQueryStringValue(HKLM64, 'SOFTWARE\WinFsp', 'InstallDir', InstallDir);
  if not Found then
    MsgBox(
      'WinFsp 2022 (1.10) or newer is required for mounting. ' +
      'Install it before using a vault drive.',
      mbInformation,
      MB_OK
    );
  Result := True;
end;
