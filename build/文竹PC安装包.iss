; 文竹 PC 一键安装包（Inno Setup 7）
; 编译：ISCC.exe 文竹PC安装包.iss

#define MyAppName "文竹 PC"
#define MyAppVersion "1.5"
#define MyAppPublisher "文竹"
#define MyAppExeName "文竹PC.exe"
#define Stage "D:\soft\AI_soft\文竹\build\setup_stage"

[Setup]
AppId={{A7E4C1B2-9F3D-4E88-B6A1-5C0D2F7E9A31}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\文竹PC
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=D:\soft\AI_soft\文竹\dist
OutputBaseFilename=文竹PC安装包
SetupIconFile={#Stage}\dist\文竹.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
DisableDirPage=no
AllowNoIcons=yes

[Languages]
Name: "chs"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "在桌面放一个「文竹」图标"; GroupDescription: "快捷方式："
Name: "autostart"; Description: "开机自动启动大脑（戴头显就能直接喊）"; GroupDescription: "启动项："; Flags: unchecked

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#Stage}\使用说明.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\启动大脑"; Filename: "{app}\启动文竹.bat"; WorkingDir: "{app}"
Name: "{group}\使用说明"; Filename: "{app}\使用说明.txt"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\文竹"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; \
    ValueName: "文竹PC"; ValueData: "cmd /c start """" /min ""{app}\启动文竹.bat"""; \
    Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "现在打开文竹控制台"; Flags: nowait postinstall skipifsilent
Filename: "{app}\allow_firewall.bat"; Description: "放行防火墙端口（需要管理员，戴头显连不上时再点也行）"; \
    Flags: shellexec runascurrentuser postinstall skipifsilent unchecked

[UninstallDelete]
Type: filesandordirs; Name: "{app}\brain\log"
Type: filesandordirs; Name: "{app}\brain\__pycache__"
Type: filesandordirs; Name: "{app}\runtime\Lib\site-packages\__pycache__"
Type: filesandordirs; Name: "{app}\node\__pycache__"

[Code]
var
  ResultCode: Integer;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    Exec('taskkill.exe', '/F /IM 文竹PC.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;
