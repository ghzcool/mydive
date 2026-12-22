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
#ifdef FASTTEST
OutputDir=..\dist\installer-test
Compression=none
SolidCompression=no
#else
OutputDir=..\dist\installer
Compression=lzma2
SolidCompression=yes
#endif
OutputBaseFilename=MyDiveSetup-{#MyAppVersion}
SetupIconFile=..\assets\mydive.ico
WizardStyle=modern
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"
Name: "german"; MessagesFile: "compiler:Languages\German.isl"
Name: "french"; MessagesFile: "compiler:Languages\French.isl"
Name: "italian"; MessagesFile: "compiler:Languages\Italian.isl"
Name: "portuguese"; MessagesFile: "compiler:Languages\Portuguese.isl"
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"
Name: "ukrainian"; MessagesFile: "compiler:Languages\Ukrainian.isl"
Name: "turkish"; MessagesFile: "compiler:Languages\Turkish.isl"
Name: "bulgarian"; MessagesFile: "compiler:Languages\Bulgarian.isl"
Name: "polish"; MessagesFile: "compiler:Languages\Polish.isl"
Name: "dutch"; MessagesFile: "compiler:Languages\Dutch.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "autostart"; Description: "Запускать MyDive при входе в Windows"; GroupDescription: "Дополнительно:"; Flags: unchecked

[Files]
; Application bundle (PyInstaller onedir build)
Source: "..\dist\MyDive\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Resources (Vosk/Piper models, dependency packs, media tools) are NOT bundled: install_resources.ps1 downloads only missing/changed files during setup.
Source: "install_resources.ps1"; DestDir: "{tmp}"; DestName: "mydive-install-resources.ps1"; Flags: deleteafterinstall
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
; Launched even in silent installs so in-app updates (and installs run by older app versions) start the new version automatically.
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall

[InstallDelete]
; Remove stale top-level MSVC runtime DLLs left by upgrades: newer PyInstaller bundles
; keep CRT files under PySide6/ and in vcruntime140*.dll; a leftover old msvcp140.dll
; in _internal mixes CRT versions and crashes bundled native tools (sd-cli/sd-server).
Type: files; Name: "{app}\msvcp140.dll"
Type: filesandordirs; Name: "{app}\_internal\sdcpp"
Type: filesandordirs; Name: "{localappdata}\MyDive\sdcpp"
Type: files; Name: "{app}\_internal\msvcp140.dll"
Type: files; Name: "{app}\_internal\msvcp140_1.dll"
Type: files; Name: "{app}\_internal\msvcp140_2.dll"
Type: files; Name: "{app}\_internal\msvcp140_atomic_wait.dll"
Type: files; Name: "{app}\_internal\msvcp140_codecvt_ids.dll"
Type: files; Name: "{app}\_internal\concrt140.dll"

[UninstallDelete]
; Remove bundled model files and portable ImageMagick/FFmpeg; user config.toml and .env stay in {localappdata}\MyDive.
Type: filesandordirs; Name: "{localappdata}\MyDive\models"
Type: filesandordirs; Name: "{localappdata}\MyDive\imagemagick"
Type: filesandordirs; Name: "{localappdata}\MyDive\ffmpeg"
Type: filesandordirs; Name: "{localappdata}\MyDive\sdcpp"
Type: filesandordirs; Name: "{localappdata}\MyDive\deps"

[Code]
var
  LanguagePage, LlmPage, VoicePage: TWizardPage;
  LanguageCombo, LlmProviderCombo, TtsCombo: TNewComboBox;
  ApiKeyEdit, ModelEdit, BaseUrlEdit: TNewEdit;
  WakePhraseEdit, StartTimeoutEdit, SilenceMsEdit: TNewEdit;
  LastProviderIndex: Integer;
  ConfigExistedBefore: Boolean;
  ResourcesProgressPage: TOutputProgressWizardPage;

function LanguageCodeAt(Index: Integer): String;
begin
  case Index of
    1: Result := 'ru';
    2: Result := 'es';
    3: Result := 'de';
    4: Result := 'fr';
    5: Result := 'it';
    6: Result := 'pt';
    7: Result := 'uk';
    8: Result := 'tr';
    9: Result := 'zh';
    10: Result := 'ja';
    11: Result := 'ko';
    12: Result := 'bg';
  else
    Result := 'en';
  end;
end;

function LanguageIndexForCode(const Code: String): Integer;
var
  I: Integer;
begin
  Result := 0;
  for I := 0 to 12 do
  begin
    if LanguageCodeAt(I) = Code then
    begin
      Result := I;
      Exit;
    end;
  end;
end;

function DetectSystemLanguageCode: String;
var
  LocaleName, Primary: String;
begin
  Result := '';
  if RegQueryStringValue(HKCU, 'Control Panel\International', 'LocaleName', LocaleName) then
  begin
    LocaleName := Lowercase(LocaleName);
    Primary := Copy(LocaleName, 1, 2);
    if Primary = 'ru' then Result := 'ru'
    else if Primary = 'es' then Result := 'es'
    else if Primary = 'de' then Result := 'de'
    else if Primary = 'fr' then Result := 'fr'
    else if Primary = 'it' then Result := 'it'
    else if Primary = 'pt' then Result := 'pt'
    else if Primary = 'uk' then Result := 'uk'
    else if Primary = 'tr' then Result := 'tr'
    else if Primary = 'zh' then Result := 'zh'
    else if Primary = 'ja' then Result := 'ja'
    else if Primary = 'ko' then Result := 'ko'
    else if Primary = 'bg' then Result := 'bg'
    else if Primary = 'en' then Result := 'en';
  end;
  if Result = '' then
  begin
    case ActiveLanguage of
      'russian': Result := 'ru';
      'spanish': Result := 'es';
      'german': Result := 'de';
      'french': Result := 'fr';
      'italian': Result := 'it';
      'portuguese', 'brazilianportuguese': Result := 'pt';
      'ukrainian': Result := 'uk';
      'turkish': Result := 'tr';
      'bulgarian': Result := 'bg';
      else Result := 'en';
    end;
  end;
end;

function TomlQuote(const Value: String): String;
var
  S: String;
begin
  S := Value;
  StringChangeEx(S, '\', '\\', True);
  StringChangeEx(S, '"', '\"', True);
  Result := '"' + S + '"';
end;

procedure PlaceLabel(Page: TWizardPage; Top: Integer; const Caption: String);
var
  L: TNewStaticText;
begin
  L := TNewStaticText.Create(Page);
  L.Parent := Page.Surface;
  L.Left := 0;
  L.Top := Top;
  L.Caption := Caption;
end;

procedure PlaceEdit(Page: TWizardPage; Edit: TNewEdit; Top: Integer; IsPassword: Boolean);
begin
  Edit.Parent := Page.Surface;
  Edit.Left := 0;
  Edit.Top := Top;
  Edit.Width := Page.SurfaceWidth;
  if IsPassword then
    Edit.PasswordChar := '*';
end;

procedure PlaceCombo(Page: TWizardPage; Combo: TNewComboBox; Top: Integer);
begin
  Combo.Parent := Page.Surface;
  Combo.Left := 0;
  Combo.Top := Top;
  Combo.Width := Page.SurfaceWidth;
  Combo.Style := csDropDownList;
end;

procedure ApplyProviderDefaults(Index: Integer);
begin
  case Index of
    1: begin
      ModelEdit.Text := 'deepseek/deepseek-v4.1-flash';
      BaseUrlEdit.Text := 'https://openrouter.ai/api/v1';
    end;
    2: begin
      ModelEdit.Text := 'qwen/qwen3.6-35b-a3b';
      BaseUrlEdit.Text := 'http://127.0.0.1:1234/v1';
    end;
  else
  begin
    ModelEdit.Text := 'deepseek-v4.1-flash';
    BaseUrlEdit.Text := 'https://opencode.ai/inference/go/openai/v1';
  end;
  end;
  LastProviderIndex := Index;
end;

procedure InitializeWizard;
begin
  ConfigExistedBefore := FileExists(ExpandConstant('{localappdata}\MyDive\config.toml'));

  LanguagePage := CreateCustomPage(wpSelectTasks, 'Язык / Language',
    'Выберите язык интерфейса и распознавания речи. / Choose the interface and speech recognition language.');
  PlaceLabel(LanguagePage, 0, 'Язык интерфейса и распознавания речи / Interface and speech language:');
  LanguageCombo := TNewComboBox.Create(LanguagePage);
  PlaceCombo(LanguagePage, LanguageCombo, 18);
  LanguageCombo.Items.Add('English');
  LanguageCombo.Items.Add('Русский');
  LanguageCombo.Items.Add('Español');
  LanguageCombo.Items.Add('Deutsch');
  LanguageCombo.Items.Add('Français');
  LanguageCombo.Items.Add('Italiano');
  LanguageCombo.Items.Add('Português');
  LanguageCombo.Items.Add('Українська');
  LanguageCombo.Items.Add('Türkçe');
  LanguageCombo.Items.Add('中文');
  LanguageCombo.Items.Add('日本語');
  LanguageCombo.Items.Add('한국어');
  LanguageCombo.Items.Add('Български');
  LanguageCombo.ItemIndex := LanguageIndexForCode(DetectSystemLanguageCode);

  LlmPage := CreateCustomPage(LanguagePage.ID, 'Языковая модель (LLM)',
    'Выберите провайдера и укажите ключ. Ключ сохраняется только локально в .env и не попадает в git.');
  PlaceLabel(LlmPage, 0, 'Провайдер LLM:');
  LlmProviderCombo := TNewComboBox.Create(LlmPage);
  PlaceCombo(LlmPage, LlmProviderCombo, 18);
  LlmProviderCombo.Items.Add('OpenCode Go (подписка) — рекомендуется');
  LlmProviderCombo.Items.Add('OpenRouter');
  LlmProviderCombo.Items.Add('Локальный OpenAI-совместимый сервер');
  LlmProviderCombo.ItemIndex := 0;

  PlaceLabel(LlmPage, 48, 'API-ключ (OpenCode Go / OpenRouter; для локального сервера можно пусто):');
  ApiKeyEdit := TNewEdit.Create(LlmPage);
  PlaceEdit(LlmPage, ApiKeyEdit, 66, True);

  PlaceLabel(LlmPage, 96, 'Модель:');
  ModelEdit := TNewEdit.Create(LlmPage);
  PlaceEdit(LlmPage, ModelEdit, 114, False);

  PlaceLabel(LlmPage, 144, 'Base URL:');
  BaseUrlEdit := TNewEdit.Create(LlmPage);
  PlaceEdit(LlmPage, BaseUrlEdit, 162, False);

  LastProviderIndex := 0;
  ApplyProviderDefaults(0);

  VoicePage := CreateCustomPage(LlmPage.ID, 'Голос и пробуждение',
    'Выберите голос озвучки, кодовое слово и паузы. Всё это можно изменить позже в настройках из трея.');
  PlaceLabel(VoicePage, 0, 'Голос озвучки:');
  TtsCombo := TNewComboBox.Create(VoicePage);
  PlaceCombo(VoicePage, TtsCombo, 18);
  TtsCombo.Items.Add('Piper — Ирина (локально, быстро) — рекомендуется');
  TtsCombo.Items.Add('Piper — Дмитрий (локально, быстро)');
  TtsCombo.Items.Add('MacVox — Hazel (HTTP-сервер в локальной сети)');
  TtsCombo.Items.Add('Windows SAPI (системный голос)');
  TtsCombo.ItemIndex := 0;

  PlaceLabel(VoicePage, 48, 'Кодовое слово для пробуждения:');
  WakePhraseEdit := TNewEdit.Create(VoicePage);
  PlaceEdit(VoicePage, WakePhraseEdit, 66, False);
  WakePhraseEdit.Text := 'компьютер';

  PlaceLabel(VoicePage, 96, 'Ждать команду после кодового слова (сек, 1–30):');
  StartTimeoutEdit := TNewEdit.Create(VoicePage);
  PlaceEdit(VoicePage, StartTimeoutEdit, 114, False);
  StartTimeoutEdit.Text := '3';

  PlaceLabel(VoicePage, 144, 'Пауза в конце команды, конец записи (мс, 300–10000):');
  SilenceMsEdit := TNewEdit.Create(VoicePage);
  PlaceEdit(VoicePage, SilenceMsEdit, 162, False);
  SilenceMsEdit.Text := '2000';

  ResourcesProgressPage := CreateOutputProgressPage('Скачивание ресурсов',
    'Загрузка моделей и компонентов MyDive…');
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Value: Integer;
begin
  Result := True;
  if WizardSilent then
    Exit;
  if CurPageID = LlmPage.ID then
  begin
    if LlmProviderCombo.ItemIndex <> LastProviderIndex then
      ApplyProviderDefaults(LlmProviderCombo.ItemIndex);
    if Trim(ModelEdit.Text) = '' then
    begin
      MsgBox('Укажите модель LLM.', mbError, MB_OK);
      Result := False;
      Exit;
    end;
    if Trim(BaseUrlEdit.Text) = '' then
    begin
      MsgBox('Укажите Base URL LLM.', mbError, MB_OK);
      Result := False;
      Exit;
    end;
    if (LlmProviderCombo.ItemIndex <> 2) and (Trim(ApiKeyEdit.Text) = '') then
    begin
      if MsgBox('API-ключ не указан. MyDive можно будет настроить позже в настройках из трея. Продолжить?',
                mbConfirmation, MB_YESNO or MB_DEFBUTTON1) <> IDYES then
      begin
        Result := False;
        Exit;
      end;
    end;
  end
  else if CurPageID = VoicePage.ID then
  begin
    if Trim(WakePhraseEdit.Text) = '' then
    begin
      MsgBox('Укажите кодовое слово для пробуждения.', mbError, MB_OK);
      Result := False;
      Exit;
    end;
    Value := StrToIntDef(Trim(StartTimeoutEdit.Text), -1);
    if (Value < 1) or (Value > 30) then
    begin
      MsgBox('Ожидание команды после кодового слова должно быть числом от 1 до 30 секунд.', mbError, MB_OK);
      Result := False;
      Exit;
    end;
    Value := StrToIntDef(Trim(SilenceMsEdit.Text), -1);
    if (Value < 300) or (Value > 10000) then
    begin
      MsgBox('Пауза в конце команды должна быть числом от 300 до 10000 мс.', mbError, MB_OK);
      Result := False;
      Exit;
    end;
  end;
end;

procedure ReplaceTomlValue(var Lines: TArrayOfString; const Section, Key, ValueText: String);
var
  I, P: Integer;
  Line, Trimmed, CurSection: String;
begin
  CurSection := '';
  for I := 0 to GetArrayLength(Lines) - 1 do
  begin
    Line := Lines[I];
    Trimmed := Trim(Line);
    if (Length(Trimmed) > 0) and (Trimmed[1] = '[') then
    begin
      P := Pos(']', Trimmed);
      if P > 2 then
        CurSection := Copy(Trimmed, 2, P - 2);
    end
    else if CurSection = Section then
    begin
      if (Pos(Key + ' =', Trimmed) = 1) or (Pos(Key + '=', Trimmed) = 1) then
      begin
        Lines[I] := Key + ' = ' + ValueText;
        Exit;
      end;
    end;
  end;
end;

procedure UpdateEnvFile(const EnvPath, Key, Value: String);
var
  Lines: TArrayOfString;
  I: Integer;
  Found: Boolean;
begin
  if Value = '' then
    Exit;
  SetArrayLength(Lines, 0);
  if FileExists(EnvPath) then
    LoadStringsFromFile(EnvPath, Lines);
  Found := False;
  for I := 0 to GetArrayLength(Lines) - 1 do
  begin
    if Pos(Key + '=', Trim(Lines[I])) = 1 then
    begin
      Lines[I] := Key + '=' + Value;
      Found := True;
    end;
  end;
  if not Found then
  begin
    I := GetArrayLength(Lines);
    SetArrayLength(Lines, I + 1);
    Lines[I] := Key + '=' + Value;
  end;
  if GetArrayLength(Lines) = 0 then
  begin
    SetArrayLength(Lines, 1);
    Lines[0] := Key + '=' + Value;
  end;
  SaveStringsToUTF8File(EnvPath, Lines, False);
end;

procedure ApplyInstallerSettings;
var
  DataDir, ConfigPath, EnvPath, Model, BaseUrl, Key, Phrase, LangCode: String;
  Lines: TArrayOfString;
  Idx, StartSec, SilenceMs: Integer;
begin
  // Never overwrite settings of an existing user installation.
  if ConfigExistedBefore then
    Exit;
  DataDir := ExpandConstant('{localappdata}\MyDive');
  ConfigPath := AddBackslash(DataDir) + 'config.toml';
  EnvPath := AddBackslash(DataDir) + '.env';
  if not FileExists(ConfigPath) then
    Exit;
  LoadStringsFromFile(ConfigPath, Lines);

  Idx := LlmProviderCombo.ItemIndex;
  Model := Trim(ModelEdit.Text);
  BaseUrl := Trim(BaseUrlEdit.Text);
  Key := Trim(ApiKeyEdit.Text);
  if Idx = 1 then
  begin
    ReplaceTomlValue(Lines, 'llm', 'active', '"openrouter"');
    ReplaceTomlValue(Lines, 'llm.openrouter', 'model', TomlQuote(Model));
    ReplaceTomlValue(Lines, 'llm.openrouter', 'base_url', TomlQuote(BaseUrl));
    UpdateEnvFile(EnvPath, 'OPENROUTER_API_KEY', Key);
  end
  else if Idx = 2 then
  begin
    ReplaceTomlValue(Lines, 'llm', 'active', '"local"');
    ReplaceTomlValue(Lines, 'llm.local', 'model', TomlQuote(Model));
    ReplaceTomlValue(Lines, 'llm.local', 'base_url', TomlQuote(BaseUrl));
    UpdateEnvFile(EnvPath, 'LOCAL_LLM_API_KEY', Key);
  end
  else
  begin
    ReplaceTomlValue(Lines, 'llm', 'active', '"opencode"');
    ReplaceTomlValue(Lines, 'llm.opencode', 'model', TomlQuote(Model));
    ReplaceTomlValue(Lines, 'llm.opencode', 'base_url', TomlQuote(BaseUrl));
    UpdateEnvFile(EnvPath, 'OPENCODE_API_KEY', Key);
  end;

  case TtsCombo.ItemIndex of
    1: begin
      ReplaceTomlValue(Lines, 'tts', 'active', '"piper"');
      ReplaceTomlValue(Lines, 'tts.piper', 'voice', '"ru_RU-dmitri-medium"');
    end;
    2: begin
      ReplaceTomlValue(Lines, 'tts', 'active', '"macvox"');
      ReplaceTomlValue(Lines, 'tts.macvox', 'voice', '"hazel"');
    end;
    3: begin
      ReplaceTomlValue(Lines, 'tts', 'active', '"sapi"');
    end;
  else
    begin
      ReplaceTomlValue(Lines, 'tts', 'active', '"piper"');
      ReplaceTomlValue(Lines, 'tts.piper', 'voice', '"ru_RU-irina-medium"');
    end;
  end;

  Phrase := Lowercase(Trim(WakePhraseEdit.Text));
  ReplaceTomlValue(Lines, 'wake.vosk', 'phrase', TomlQuote(Phrase));
  ReplaceTomlValue(Lines, 'wake.vosk', 'aliases', '[' + TomlQuote(Phrase) + ']');
  StartSec := StrToIntDef(Trim(StartTimeoutEdit.Text), 6);
  SilenceMs := StrToIntDef(Trim(SilenceMsEdit.Text), 1200);
  ReplaceTomlValue(Lines, 'audio', 'start_timeout_s', IntToStr(StartSec));
  ReplaceTomlValue(Lines, 'audio', 'silence_ms', IntToStr(SilenceMs));

  // The language chosen during installation applies to both the interface
  // and speech recognition (local faster-whisper and OpenAI STT).
  LangCode := LanguageCodeAt(LanguageCombo.ItemIndex);
  ReplaceTomlValue(Lines, 'desktop', 'language', TomlQuote(LangCode));
  ReplaceTomlValue(Lines, 'stt.local_whisper', 'language', TomlQuote(LangCode));
  ReplaceTomlValue(Lines, 'stt.openai', 'language', TomlQuote(LangCode));

  SaveStringsToUTF8File(ConfigPath, Lines, False);
end;

const
  ResourceManifestUrl = 'https://github.com/ghzcool/mydive/releases/download/resources-v1/resources-manifest.json';

procedure InstallResources;
var
  ResultCode, Attempts, StaleAttempts, Percent, Downloaded, Total, Done: Integer;
  ScriptPath, DataDir, LogPath, Params, Skip, Detail, LabelText, ErrorText, LastDetail: String;
  ProgressPath, DonePath, MarkText: String;
  ProgressLines, DoneLines: TArrayOfString;
begin
  Skip := ExpandConstant('{param:SKIPRESOURCES|0}');
  if Skip = '1' then
    Exit;
  DataDir := ExpandConstant('{localappdata}\MyDive');
  LogPath := AddBackslash(DataDir) + 'logs\install-resources.log';
  ScriptPath := ExpandConstant('{tmp}\mydive-install-resources.ps1');
  if not FileExists(ScriptPath) then
    Exit;
  ProgressPath := AddBackslash(DataDir) + 'logs\install-resources.progress';
  DonePath := ProgressPath + '.done';
  DeleteFile(ProgressPath);
  DeleteFile(DonePath);
  Params := '/NoProfile /ExecutionPolicy Bypass -File "' + ScriptPath + '" -DataDir "' + DataDir + '" -ManifestUrl "' + ResourceManifestUrl + '" -Log "' + LogPath + '" -ProgressPath "' + ProgressPath + '"';
  ResourcesProgressPage.SetText('Скачивание ресурсов', 'Подготовка к загрузке…');
  ResourcesProgressPage.SetProgress(0, 0);
  ResourcesProgressPage.Show;
  LastDetail := '';
  ErrorText := '';
  Done := 0;
  try
    if not Exec('powershell.exe', Params, '', SW_HIDE, ewNoWait, ResultCode) then
    begin
      ErrorText := 'не удалось запустить загрузку ресурсов';
      Done := 1;
    end;
    Attempts := 0;
    StaleAttempts := 0;
    while (Done = 0) and (Attempts < 80000) and (StaleAttempts < 3000) do
    begin
      if FileExists(ProgressPath) then
      begin
        if LoadStringsFromFile(ProgressPath, ProgressLines) then
        begin
          if GetArrayLength(ProgressLines) >= 4 then
          begin
            Percent := StrToIntDef(Trim(ProgressLines[0]), -1);
            Downloaded := StrToIntDef(Trim(ProgressLines[1]), 0);
            Total := StrToIntDef(Trim(ProgressLines[2]), 0);
            LabelText := Trim(ProgressLines[3]);
            if (Percent >= 0) and (Total > 0) then
              ResourcesProgressPage.SetProgress(Percent, 100)
            else
              ResourcesProgressPage.SetProgress(0, 0);
            Detail := 'Загрузка моделей и компонентов MyDive';
            if Total > 0 then
              Detail := Format('%s: %d / %d МБ', [Detail, Downloaded, Total]);
            if Percent >= 0 then
              Detail := Format('%s (%d%%)', [Detail, Percent]);
            if LabelText <> '' then
              Detail := Detail + ' — ' + LabelText;
            if Detail <> LastDetail then
            begin
              ResourcesProgressPage.SetText('Скачивание ресурсов', Detail);
              LastDetail := Detail;
              StaleAttempts := 0;
            end;
          end;
        end;
      end;
      if FileExists(DonePath) then
      begin
        Done := 1;
        ErrorText := '';
        if LoadStringsFromFile(DonePath, DoneLines) then
        begin
          if GetArrayLength(DoneLines) >= 1 then
          begin
            MarkText := Trim(DoneLines[0]);
            if Copy(MarkText, 1, 2) = '1|' then
              ErrorText := Trim(Copy(MarkText, 3, Length(MarkText)));
          end;
        end;
      end;
      if Done = 0 then
      begin
        Sleep(200);
        Attempts := Attempts + 1;
        StaleAttempts := StaleAttempts + 1;
      end;
    end;
    if Done = 0 then
      ErrorText := 'превышено время ожидания загрузки ресурсов (лог: ' + LogPath + ')';
  finally
    ResourcesProgressPage.Hide;
  end;
  if (ErrorText <> '') and (not WizardSilent) then
    MsgBox('Ресурсы не загружены: ' + ErrorText + #13#10 + 'Приложение попробует догрузить их при запуске. Лог: ' + LogPath, mbError, MB_OK);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  // Stop any stable-diffusion.cpp runtime process before copying files (older app
  // versions may not have killed it yet).
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM sd-server.exe /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM sd-cli.exe /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    ApplyInstallerSettings;
    InstallResources;
  end;
end;

