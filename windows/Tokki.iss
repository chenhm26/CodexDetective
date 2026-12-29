#define Title "Codex 侦探姬"
#define Version GetVersionNumbersString("..\.tokki-build\dist\CodexDetective\CodexDetective.exe")
[Setup]
AppId={{B0BE838E-D489-4470-B75B-057352326BD5}
AppName={#Title}
AppVersion={#Version}
AppVerName={#Title} {#Version}
VersionInfoVersion={#Version}
VersionInfoProductName={#Title}
DefaultDirName={localappdata}\Programs\CodexDetective
UsePreviousAppDir=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
UninstallDisplayName={#Title}
UninstallDisplayIcon={app}\CodexDetective.exe
SetupIconFile=..\assets\detective.ico
OutputDir=..\release
OutputBaseFilename=CodexDetective-Setup-x64
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
CloseApplications=no
RestartApplications=no
UsePreviousTasks=yes

[Languages]
Name: "zhcn"; MessagesFile: "..\.tokki-build\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[Files]
Source: "..\.tokki-build\dist\CodexDetective\CodexDetective.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\.tokki-build\dist\CodexDetective\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
Type: files; Name: "{userprograms}\秒姬 Tokki.lnk"; Check: UpgradingTokki
Type: files; Name: "{userdesktop}\秒姬 Tokki.lnk"; Check: UpgradingTokki
Type: files; Name: "{app}\Tokki.exe"; Check: UpgradingTokki

[Icons]
Name: "{userprograms}\{#Title}"; Filename: "{app}\CodexDetective.exe"; WorkingDir: "{app}"
Name: "{userdesktop}\{#Title}"; Filename: "{app}\CodexDetective.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\CodexDetective.exe"; Description: "{cm:LaunchProgram,{#Title}}"; Flags: nowait postinstall skipifsilent

[Code]
function ExistingInstallation: Boolean;
var
  PreviousPath: String;
begin
  Result := RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{B0BE838E-D489-4470-B75B-057352326BD5}_is1', 'InstallLocation', PreviousPath)
    and (CompareText(RemoveBackslashUnlessRoot(PreviousPath), ExpandConstant('{app}')) = 0);
end;

function UpgradingTokki: Boolean;
begin
  Result := ExistingInstallation and FileExists(ExpandConstant('{app}\Tokki.exe'));
end;
