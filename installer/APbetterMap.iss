; 蓝原更好的地图 APbetterMap 安装包（Inno Setup 7）
; 构建：ISCC.exe /DAppVersion=1.7.4 /DDistDir=<PyInstaller dist\APbetterMap> /DRepoDir=<项目根目录> /DNoticeFile=<素材来源与免责声明.txt> /O<输出目录> installer\APbetterMap.iss
; 进度、设置保存在安装目录（data\、config.json），所以默认装到当前用户可写的 %LOCALAPPDATA%\Programs，不需要管理员权限。

#ifndef AppVersion
  #error 需要 /DAppVersion=x.y.z
#endif
#ifndef DistDir
  #error 需要 /DDistDir=PyInstaller 输出目录
#endif
#ifndef RepoDir
  #error 需要 /DRepoDir=项目根目录
#endif
#ifndef NoticeFile
  #error 需要 /DNoticeFile=素材来源与免责声明.txt
#endif

[Setup]
; 日本語版は元の中国語版と別のアプリとして扱う（同時にインストールしても上書きしない）
AppId={{C617A741-D4C7-4B5F-AA39-80E4CBC71595}
AppName=APbetterMap 日本語版
AppVersion={#AppVersion}
AppVerName=APbetterMap 日本語版 {#AppVersion}
AppPublisher=APbetterMap
AppPublisherURL=https://github.com/5ymph0r14/APbetterMap-jp
AppSupportURL=https://github.com/5ymph0r14/APbetterMap-jp/issues
AppUpdatesURL=https://github.com/5ymph0r14/APbetterMap-jp/releases
DefaultDirName={localappdata}\Programs\APbetterMap-jp
DefaultGroupName=APbetterMap 日本語版
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
AppMutex=Local\APbetterMap.single
CloseApplications=yes
RestartApplications=no
SetupIconFile={#DistDir}\_internal\assets\app.ico
UninstallDisplayIcon={app}\APbetterMap.exe
UninstallDisplayName=APbetterMap 日本語版
OutputBaseFilename=APbetterMap-jp-v{#AppVersion}-win64-setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
UsePreviousAppDir=yes
UsePreviousTasks=yes

[Languages]
Name: "ja"; MessagesFile: "compiler:Languages\Japanese.isl"

[Tasks]
Name: "desktopicon"; Description: "デスクトップにショートカットを作成"; GroupDescription: "ショートカット:"

[Files]
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#RepoDir}\maps\tiles\*"; DestDir: "{app}\maps\tiles"; Excludes: "\xll\*"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#RepoDir}\maps\poi\*"; DestDir: "{app}\maps\poi"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#RepoDir}\maps\native\*"; DestDir: "{app}\maps\native"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#NoticeFile}"; DestDir: "{app}"; DestName: "素材来源与免责声明.txt"; Flags: ignoreversion

[Icons]
Name: "{group}\APbetterMap 日本語版"; Filename: "{app}\APbetterMap.exe"; WorkingDir: "{app}"
Name: "{group}\APbetterMap 日本語版をアンインストール"; Filename: "{uninstallexe}"
Name: "{autodesktop}\APbetterMap 日本語版"; Filename: "{app}\APbetterMap.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\APbetterMap.exe"; Description: "APbetterMap 日本語版を今すぐ起動"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent
; アプリ内アップデートでの上書きインストール後に起動し直す（/RELAUNCH=1 のとき）
Filename: "{app}\APbetterMap.exe"; WorkingDir: "{app}"; Flags: nowait skipifnotsilent; Check: Relaunch

[UninstallDelete]
; 运行时生成的缓存和日志总是删除；进度（data\、config.json）卸载时询问
Type: filesandordirs; Name: "{app}\maps\cache"
Type: filesandordirs; Name: "{app}\maps\tiles\xll"
Type: filesandordirs; Name: "{app}\logs"
Type: filesandordirs; Name: "{app}\.apb-update"

[Code]
function Relaunch: Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and not UninstallSilent then
  begin
    if DirExists(ExpandConstant('{app}\data')) or FileExists(ExpandConstant('{app}\config.json')) then
    begin
      if MsgBox('マップの進捗と設定も削除しますか？' + #13#10 + #13#10 +
                '「いいえ」を選ぶと次の場所に残ります：' + ExpandConstant('{app}') + #13#10 +
                '同じ場所に再インストールすると、そのまま引き継がれます。', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        DelTree(ExpandConstant('{app}\data'), True, True, True);
        DeleteFile(ExpandConstant('{app}\config.json'));
        RemoveDir(ExpandConstant('{app}\maps'));
        RemoveDir(ExpandConstant('{app}'));
      end;
    end;
  end;
end;
