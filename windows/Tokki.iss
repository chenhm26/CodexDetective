#define Title "Codex 侦探姬"
#define Client "..\.tokki-build\dist\CodexDetective\CodexDetective.exe"
#define Version GetFileProductVersion(Client)
[Setup]
AppId={{B0BE838E-D489-4470-B75B-057352326BD5}
AppName={#Title}
AppVersion={#Version}
AppVerName={#Title} {#Version}
VersionInfoVersion={#GetVersionNumbersString(Client)}
VersionInfoProductName={#Title}
DefaultDirName={localappdata}\Programs\CodexDetective
UsePreviousAppDir=yes
DisableDirPage=no
DisableProgramGroupPage=yes
DisableReadyPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
UninstallDisplayName={#Title}
UninstallDisplayIcon={app}\CodexDetective.exe
SetupIconFile=..\assets\detective.ico
OutputDir=..\release
OutputBaseFilename=CodexDetective-Setup-x64
WizardStyle=modern dynamic windows11
WizardSizePercent=100
WizardSmallImageFile=..\preview\public\detective.png
WizardSmallImageFileDynamicDark=..\preview\public\detective.png
WizardImageFile=
WizardImageFileDynamicDark=
Compression=lzma2
SolidCompression=yes
CloseApplications=no
RestartApplications=no
UsePreviousTasks=yes

[Languages]
Name: "zhcn"; MessagesFile: "..\.tokki-build\ChineseSimplified.isl"

[Messages]
SetupWindowTitle=安装 {#Title}
WizardSelectDir={#Title}
SelectDirDesc=版本 {#Version}   ·   仅为当前用户安装
SelectDirLabel3=安装位置
DiskSpaceMBLabel=需要 [mb] MB 空间
DiskSpaceGBLabel=需要 [gb] GB 空间
ButtonWizardBrowse=浏览…
ButtonBack=上一步
ButtonNext=下一步
ButtonInstall=安装
ButtonFinish=完成
WizardSelectTasks=快捷方式
SelectTasksDesc=版本 {#Version}
SelectTasksLabel2=选择要创建的快捷方式。
WizardInstalling=正在安装 {#Title}
InstallingLabel=版本 {#Version}
StatusCreateDirs=正在准备安装位置
StatusExtractFiles=正在复制应用文件
StatusCreateIcons=正在创建快捷方式
StatusSavingUninstall=正在保存卸载信息
StatusRollback=正在撤销更改
FinishedHeadingLabel=安装完成
FinishedLabel=你可以从「开始」菜单打开 [name]。
FinishedLabelNoIcons=[name] 已安装到所选文件夹。
FinishedRestartLabel=需要重启电脑才能完成安装。现在重启吗？
YesRadio=现在重启
NoRadio=稍后重启
ClickFinish=
ExitSetupMessage=退出后将撤销本次安装。确定要退出吗？

[CustomMessages]
CreateDesktopIcon=创建桌面快捷方式

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[Files]
Source: "{#Client}"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\.tokki-build\dist\CodexDetective\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
Type: files; Name: "{userprograms}\秒姬 Tokki.lnk"; Check: UpgradingTokki
Type: files; Name: "{userdesktop}\秒姬 Tokki.lnk"; Check: UpgradingTokki
Type: files; Name: "{app}\Tokki.exe"; Check: UpgradingTokki

[Icons]
Name: "{userprograms}\{#Title}"; Filename: "{app}\CodexDetective.exe"; WorkingDir: "{app}"
Name: "{userdesktop}\{#Title}"; Filename: "{app}\CodexDetective.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\CodexDetective.exe"; Description: "打开 {#Title}"; Flags: nowait postinstall skipifsilent

[Code]
const
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{B0BE838E-D489-4470-B75B-057352326BD5}_is1';

var
  DesktopIcon: TNewCheckBox;
  PercentLabel: TNewStaticText;
  ProgressFill: TPanel;

function ExistingInstallation: Boolean;
var
  PreviousPath: String;
begin
  Result := RegQueryStringValue(HKCU, UninstallKey, 'InstallLocation', PreviousPath)
    and (CompareText(RemoveBackslashUnlessRoot(PreviousPath), ExpandConstant('{app}')) = 0);
end;

function UpgradingTokki: Boolean;
begin
  Result := ExistingInstallation and FileExists(ExpandConstant('{app}\Tokki.exe'));
end;

procedure SetSecondaryText(LabelControl: TNewStaticText);
begin
  if HighContrastActive then Exit;
  LabelControl.StyleElements := LabelControl.StyleElements - [seFont];
  if IsDarkInstallMode then
    LabelControl.Font.Color := StrToColor('#BCBCC2')
  else
    LabelControl.Font.Color := StrToColor('#595961');
end;

{ Inno builds the native task list after validating the directory. Let it
  interpret command-line selections and saved answer files itself. }
function UseInlineTask: Boolean;
var
  I: Integer;
  Arg: String;
begin
  Result := False;
  if WizardSilent then Exit;
  for I := 1 to ParamCount do begin
    Arg := Uppercase(ParamStr(I));
    if (Pos('/TASKS=', Arg) = 1) or (Pos('/MERGETASKS=', Arg) = 1) or
       (Pos('/LOADINF=', Arg) = 1) then Exit;
  end;
  Result := True;
end;

procedure SetupOptions;
var
  PreviousTasks: String;
begin
  with WizardForm do begin
    SelectDirBitmapImage.Visible := False;
    SelectDirBrowseLabel.Visible := False;
    SelectDirLabel.SetBounds(0, 0, ScaleX(110), ScaleY(18));
    DiskSpaceLabel.Alignment := taRightJustify;
    SetSecondaryText(DiskSpaceLabel);
    DiskSpaceLabel.SetBounds(ScaleX(110), 0, InnerNotebook.Width - ScaleX(110), ScaleY(18));
    DirEdit.Top := ScaleY(23);
    DirBrowseButton.Top := DirEdit.Top + (DirEdit.Height - DirBrowseButton.Height) div 2;
    if UseInlineTask then begin
      DesktopIcon := TNewCheckBox.Create(WizardForm);
      DesktopIcon.Parent := SelectDirPage;
      DesktopIcon.Caption := CustomMessage('CreateDesktopIcon');
      DesktopIcon.SetBounds(0, DirEdit.Top + DirEdit.Height + ScaleY(10), InnerNotebook.Width, ScaleY(22));
      DesktopIcon.Checked := RegQueryStringValue(HKCU, UninstallKey, 'Inno Setup: Selected Tasks', PreviousTasks)
        and (Pos(',desktopicon,', ',' + Lowercase(PreviousTasks) + ',') > 0);
    end;
  end;
end;

function ProgressPanel(Container: TWinControl; const LightColor, DarkColor: String): TPanel;
begin
  Result := TPanel.Create(WizardForm);
  Result.Parent := Container;
  Result.StyleElements := [];
  Result.ParentBackground := False;
  Result.BevelOuter := bvNone;
  if IsDarkInstallMode then
    Result.Color := StrToColor(DarkColor)
  else
    Result.Color := StrToColor(LightColor);
end;

procedure SetupProgress;
var
  Track: TPanel;
begin
  with WizardForm do begin
    FilenameLabel.Visible := False;
    StatusLabel.SetBounds(0, ScaleY(15), InnerNotebook.Width - ScaleX(60), ScaleY(22));
    PercentLabel := TNewStaticText.Create(WizardForm);
    PercentLabel.Parent := InstallingPage;
    PercentLabel.AutoSize := False;
    PercentLabel.Alignment := taRightJustify;
    PercentLabel.SetBounds(StatusLabel.Width, StatusLabel.Top, ScaleX(60), StatusLabel.Height);
    ProgressGauge.SetBounds(0, ScaleY(43), InnerNotebook.Width, ScaleY(5));
    { The progress bar paints over its children. Keep the color layer on
      the page, leaving Inno's gauge available for assistive technologies. }
    if not HighContrastActive then begin
      Track := ProgressPanel(InstallingPage, '#D9D9DF', '#505055');
      Track.SetBounds(ProgressGauge.Left, ProgressGauge.Top, ProgressGauge.Width, ProgressGauge.Height);
      ProgressFill := ProgressPanel(Track, '#0067D4', '#579FFA');
      ProgressFill.Width := 0;
      ProgressFill.Align := alLeft;
    end;
  end;
end;

procedure CurInstallProgressChanged(CurProgress, MaxProgress: Integer);
var
  Value: String;
begin
  if MaxProgress <= 0 then Exit;
  Value := IntToStr(CurProgress * 100 div MaxProgress) + '%';
  if PercentLabel.Caption = Value then Exit;
  PercentLabel.Caption := Value;
  if ProgressFill <> nil then
    ProgressFill.Width := WizardForm.ProgressGauge.Width * CurProgress div MaxProgress;
end;

procedure SetupFinish;
begin
  with WizardForm do begin
    WizardBitmapImage2.Visible := False;
    WizardSmallBitmapImage.Parent := FinishedPage;
    FinishedHeadingLabel.Font.Size := PageNameLabel.Font.Size;
    FinishedHeadingLabel.SetBounds(PageNameLabel.Left, PageNameLabel.Top, PageNameLabel.Width, PageNameLabel.Height);
    FinishedLabel.SetBounds(PageDescriptionLabel.Left, PageDescriptionLabel.Top, PageDescriptionLabel.Width, ScaleY(44));
    SetSecondaryText(FinishedLabel);
    RunList.SetBounds(InnerNotebook.Left, InnerNotebook.Top + ScaleY(14), InnerNotebook.Width, ScaleY(32));
    YesRadio.SetBounds(RunList.Left, RunList.Top, RunList.Width, ScaleY(22));
    NoRadio.SetBounds(YesRadio.Left, YesRadio.Top + ScaleY(24), YesRadio.Width, YesRadio.Height);
    NextButton.Left := CancelButton.Left;
    if YesRadio.Visible then
      FinishedHeadingLabel.Caption := '需要重启电脑'
    else
      ActiveControl := NextButton;
  end;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = wpSelectTasks) and (DesktopIcon <> nil);
  if Result then begin
    if DesktopIcon.Checked then
      WizardSelectTasks('desktopicon')
    else
      WizardSelectTasks('!desktopicon');
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpSelectDir then
    WizardForm.ActiveControl := WizardForm.NextButton;
  if (CurPageID = wpSelectTasks) or ((CurPageID = wpSelectDir) and (DesktopIcon <> nil)) then
    WizardForm.NextButton.Caption := SetupMessage(msgButtonInstall);
  if CurPageID = wpFinished then
    SetupFinish;
end;

procedure InitializeWizard;
var
  Margin, IconSize, TitleLeft, BodyWidth: Integer;
begin
  with WizardForm do begin
    ClientWidth := ScaleX(448);
    ClientHeight := ScaleY(242);
    Margin := ScaleX(26);
    IconSize := ScaleY(58);
    TitleLeft := Margin + IconSize + ScaleX(15);
    BodyWidth := ClientWidth - 2 * Margin;
    MainPanel.Height := ScaleY(92);
    WizardSmallBitmapImage.SetBounds(Margin, ScaleY(20), IconSize, IconSize);
    PageNameLabel.Font.Size := Font.Size + 5;
    PageNameLabel.SetBounds(TitleLeft, ScaleY(25), ClientWidth - Margin - TitleLeft, ScaleY(26));
    PageDescriptionLabel.SetBounds(TitleLeft, ScaleY(54), PageNameLabel.Width, ScaleY(34));
    SetSecondaryText(PageDescriptionLabel);
    InnerNotebook.SetBounds(Margin, ScaleY(98), BodyWidth, ScaleY(90));
    Bevel.Visible := False;
    CancelButton.SetBounds(ClientWidth - Margin - ScaleX(78), ScaleY(198), ScaleX(78), ScaleY(28));
    NextButton.SetBounds(CancelButton.Left - CancelButton.Width - ScaleX(10), CancelButton.Top,
      CancelButton.Width, CancelButton.Height);
    BackButton.SetBounds(Margin, CancelButton.Top, CancelButton.Width, CancelButton.Height);
  end;
  SetupOptions;
  SetupProgress;
end;

#ifdef RustDesktop
#include "..\desktop\windows\retire.iss"
#endif
