#define AppName "ULTRON AI"
#define AppVersion "1.0.0"
#define AppPublisher "ULTRON AI"
#define AppExeName "ULTRON.exe"
#define SourceDir "dist\ULTRON"

[Setup]
AppId={{B6E7C4A4-5A8D-4D77-9C50-ULTRON100}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\ULTRON AI
DefaultGroupName={#AppName}
AllowNoIcons=no
UninstallDisplayIcon={app}\ULTRON.ico
SetupIconFile=ULTRON.ico
OutputDir=.installer
OutputBaseFilename=ULTRON_Setup_1.0.0
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "ULTRON.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "ULTRON_SETUP_GUIDE.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "ULTRON_USER_GUIDE.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "ULTRON_TEST_REPORT.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "ULTRON_RELEASE_REPORT.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\ULTRON AI"; Filename: "{app}\{#AppExeName}"
Name: "{group}\ULTRON User Guide"; Filename: "{app}\ULTRON_USER_GUIDE.md"
Name: "{group}\ULTRON Setup Guide"; Filename: "{app}\ULTRON_SETUP_GUIDE.md"
Name: "{userdesktop}\ULTRON AI"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "Launch ULTRON AI"; Flags: postinstall nowait skipifsilent

[Code]
function InitializeSetup(): Boolean;
begin
  Result := True;
  if not FileExists(ExpandConstant('{localappdata}\Programs\Ollama\ollama.exe')) and
     not FileExists(ExpandConstant('{pf64}\Ollama\ollama.exe')) then
  begin
    MsgBox('Ollama was not detected. ULTRON can be installed, but local AI chat requires Ollama and the qwen2.5:7b-instruct-q4_K_M model.', mbInformation, MB_OK);
  end;
end;
