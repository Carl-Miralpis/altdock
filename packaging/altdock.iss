#ifndef AppVersion
  #error Run packaging\build.ps1, which passes /DAppVersion
#endif

[Setup]
; Never change AppId after your first release, or upgrades install side by side.
AppId={{7C1E5B0A-3F4D-4E8B-9A26-D1B7C0A5E942}
AppName=AltDock
UninstallDisplayName=AltDock
AppVersion={#AppVersion}
AppPublisher=Carl Von Alexi B. Miralpis
VersionInfoVersion={#AppVersion}
SourceDir=..
OutputDir=release
OutputBaseFilename=altdock-{#AppVersion}-setup
SetupIconFile=assets\altdock.ico
UninstallDisplayIcon={app}\altdock.exe
LicenseFile=LICENSE
PrivilegesRequired=lowest
DefaultDirName={autopf}\AltDock
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\altdock\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "LICENSE"; DestDir: "{app}"
Source: "README.md"; DestDir: "{app}"

[Icons]
Name: "{autoprograms}\AltDock"; Filename: "{app}\altdock.exe"; Parameters: "ui"
Name: "{autodesktop}\AltDock"; Filename: "{app}\altdock.exe"; Parameters: "ui"; Tasks: desktopicon

[Registry]
; Writes nothing on install; removes the app's "Start with Windows" entry on uninstall.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "altdock"; Flags: dontcreatekey uninsdeletevalue

[Run]
Filename: "{app}\altdock.exe"; Parameters: "ui"; Description: "Open AltDock"; Flags: nowait postinstall skipifsilent

[Code]
procedure QuitRunningApp;
var
  Code: Integer;
begin
  if FileExists(ExpandConstant('{app}\altdock.exe')) then
  begin
    Exec(ExpandConstant('{app}\altdock.exe'), 'quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
    Sleep(5000);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  QuitRunningApp;
  Result := '';
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if Step = usUninstall then
    QuitRunningApp;
  if (Step = usPostUninstall) and DirExists(ExpandConstant('{userappdata}\altdock')) then
    if SuppressibleMsgBox('Also delete your saved accounts and settings?',
       mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
      DelTree(ExpandConstant('{userappdata}\altdock'), True, True, True);
end;
