#define MyAppName "MyDive"
#ifndef MyAppVersion
#define MyAppVersion "0.1.0"
#endif
#define MyAppPublisher "MyDive"
#define MyAppExeName "MyDive.exe"

[Setup]
AppId={{9C4E7D2A-5B61-4F0B-9C3D-7A2E1F6B8D4C}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\MyDive
DefaultGroupName=MyDive
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist\installer
OutputBaseFilename=MyDiveSetup-{#MyAppVersion}
SetupIconFile=..\assets\mydive.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "autostart"; Description: "Запускать MyDive при входе в Windows"; GroupDescription: "Дополнительно:"; Flags: unchecked

[Files]
; Application bundle (PyInstaller onedir build)
Source: "..\dist\MyDive\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Offline wake-word model and fast Piper voices in per-user writable data dir
Source: "..\models\vosk-model-small-ru-0.22\*"; DestDir: "{localappdata}\MyDive\models\vosk-model-small-ru-0.22"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\models\piper\ru_RU-irina-medium.onnx"; DestDir: "{localappdata}\MyDive\models\piper"; Flags: ignoreversion
Source: "..\models\piper\ru_RU-irina-medium.onnx.json"; DestDir: "{localappdata}\MyDive\models\piper"; Flags: ignoreversion
Source: "..\models\piper\ru_RU-dmitri-medium.onnx"; DestDir: "{localappdata}\MyDive\models\piper"; Flags: ignoreversion
Source: "..\models\piper\ru_RU-dmitri-medium.onnx.json"; DestDir: "{localappdata}\MyDive\models\piper"; Flags: ignoreversion
; Default config seed (never overwrites an existing user config; kept on uninstall)
Source: "..\config.example.toml"; DestDir: "{localappdata}\MyDive"; DestName: "config.toml"; Flags: onlyifdoesntexist uninsneveruninstall
Source: "..\.env.example"; DestDir: "{localappdata}\MyDive"; DestName: ".env.example"; Flags: ignoreversion

[Icons]
Name: "{group}\MyDive"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{group}\Удалить MyDive"; Filename: "{uninstallexe}"
Name: "{autodesktop}\MyDive"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; Optional autostart task; the app's own settings dialog toggles the same value.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "MyDive"; ValueData: """{app}\{#MyAppExeName}"""; Tasks: autostart; Flags: uninsdeletevalue

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Remove bundled model files; user config.toml and .env stay in {localappdata}\MyDive.
Type: filesandordirs; Name: "{localappdata}\MyDive\models"
