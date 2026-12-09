#define MyAppName "EmailManager"
#define MyAppVersion "1.8.0"
#define MyAppPublisher "Luiz Brunca"
#define MyAppURL "https://github.com/LuizBrunca/EmailManager"
#define MyAppExeName "emailmanager.exe"

[Setup]
AppId={{7C5C9E2A-3B7F-4E7D-9C4F-5E1B6A9F2D3C}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=installer_output
OutputBaseFilename=EmailManager-Setup-{#MyAppVersion}
SetupIconFile=app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; The language picked here also becomes the app's language (see [Registry]).
ShowLanguageDialog=yes
CloseApplications=yes
RestartApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "dist\emailmanager.exe"; DestDir: "{app}"; Flags: ignoreversion

[InstallDelete]
; Up to 1.7.x the uninstall shortcut name was always English; it is now
; translated, so drop the old one (it is recreated below if still English).
Type: files; Name: "{group}\Uninstall {#MyAppName}.lnk"

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{userdesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; The app registers this URI scheme itself at startup (used by the "Mark as read"
; button on notifications); this entry only makes sure uninstall removes it.
Root: HKCU; Subkey: "Software\Classes\emailmanager-action"; Flags: uninsdeletekey dontcreatekey
; App language: set from the installer language on a first install. An upgrade
; keeps the existing value, so a language changed later in Settings survives it.
Root: HKCU; Subkey: "Software\EmailManager"; ValueType: string; ValueName: "Language"; ValueData: "{language}"; Flags: createvalueifdoesntexist uninsdeletekey

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent
