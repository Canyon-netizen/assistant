; Research Assistant — Inno Setup installer script (Unicode, E-014)
; Run with Inno Setup Compiler 6.x:
;   iscc app.iss

#define MyAppName "Research Assistant"
#define MyAppVersion "1.1.1"
#define MyAppPublisher "Research Assistant"
#define MyAppExeName "Assistant.exe"
#define MyAppAssocName "Research Assistant"
#define MyAppURL "https://github.com/Canyon-netizen/assistant"

[Setup]
; Require admin only for per-machine install; we use per-user so no UAC needed
AppId={{C8F9E4B2-5A1D-4F6E-9C3B-8D7E0F1A2B3C}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={localappdata}\Programs\Assistant
DisableProgramGroupPage=yes
; License, info, finished pages only (no readme)
LicenseFile=..\..\LICENSE
InfoBeforeFile=..\..\DISCLAIMER.md
OutputDir=..\..\dist
OutputBaseFilename=AssistantSetup
#if FileExists(AddBackslash(SourcePath) + "icon.ico")
SetupIconFile=icon.ico
#endif
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
; Per-user install — no admin rights needed
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; For signed builds, define cert_thumb and register the signtool command with ISCC.
#ifdef cert_thumb
SignTool=signtool sign /sha1 {#cert_thumb} /fd sha256 /tr http://timestamp.digicert.com /td sha256 $f
#endif

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
#if FileExists(AddBackslash(CompilerPath) + "Languages\ChineseSimplified.isl")
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
#endif

[CustomMessages]
#if FileExists(AddBackslash(CompilerPath) + "Languages\ChineseSimplified.isl")
chinesesimplified.LaunchApp=运行 Research Assistant
chinesesimplified.CreateDesktopIcon=创建桌面快捷方式
#endif
english.LaunchApp=Launch Research Assistant
english.CreateDesktopIcon=Create Desktop Shortcut

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; All files from PyInstaller onedir output
Source: "..\..\dist\Assistant\*.*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; NOTE: Don't use "Flags: ignoreversion" on any shared system files

[Icons]
; Start Menu
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Comment: "Local-first research assistant for scientists"
Name: "{autoprograms}\{#MyAppName}\Uninstall"; Filename: "{uninstallexe}"
; Desktop shortcut (optional, controlled by Task)
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; Uninstaller registration (HKCU — no admin required)
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Uninstall\{#MyAppName}"; ValueType: string; ValueName: "DisplayName"; ValueData: "{#MyAppName}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Uninstall\{#MyAppName}"; ValueType: string; ValueName: "DisplayVersion"; ValueData: "{#MyAppVersion}"
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Uninstall\{#MyAppName}"; ValueType: string; ValueName: "DisplayIcon"; ValueData: "{app}\{#MyAppExeName}"
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Uninstall\{#MyAppName}"; ValueType: string; ValueName: "Publisher"; ValueData: "{#MyAppPublisher}"
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Uninstall\{#MyAppName}"; ValueType: string; ValueName: "UninstallString"; ValueData: """{app}\Uninstall.exe"""
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Uninstall\{#MyAppName}"; ValueType: string; ValueName: "InstallLocation"; ValueData: "{app}"
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Uninstall\{#MyAppName}"; ValueType: string; ValueName: "URLInfoAbout"; ValueData: "{#MyAppURL}"
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Uninstall\{#MyAppName}"; ValueType: dword; ValueName: "NoModify"; ValueData: 1
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Uninstall\{#MyAppName}"; ValueType: dword; ValueName: "NoRepair"; ValueData: 1

[Run]
; Launch app after install (optional)
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchApp}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Remove autostart entry on uninstall
Filename: "taskkill"; Parameters: "/F /IM Assistant.exe"; Flags: runhidden; RunOnceId: "KillApp"

[Code]
// Custom code: clean up app data on uninstall (preserve user data option)
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  UserDataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    UserDataDir := ExpandConstant('{localappdata}\Assistant');
    // Remove app directory (user data stays unless user explicitly deletes)
    DelTree(ExpandConstant('{app}'), True, True, True);
    // Optionally remove app data: DelTree(UserDataDir, True, True, True);
  end;
end;
