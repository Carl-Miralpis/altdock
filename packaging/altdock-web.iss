; Small downloader. Needs Inno Setup 6.1 or newer. Built by packaging\build-web.ps1.
#ifndef SetupUrl
  #error Run packaging\build-web.ps1
#endif

[Setup]
AppName=AltDock
AppVersion=web
AppPublisher=Carl Von Alexi B. Miralpis
CreateAppDir=no
Uninstallable=no
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
MinVersion=10.0
SourceDir=..
OutputDir=release
OutputBaseFilename=altdock-web-setup
SetupIconFile=assets\altdock.ico
WizardStyle=modern
Compression=lzma2

[Run]
Filename: "{autopf}\AltDock\altdock.exe"; Parameters: "ui"; Description: "Open AltDock"; Flags: nowait postinstall skipifsilent

[Code]
var
  DownloadPage: TDownloadWizardPage;

function OnDownloadProgress(const Url, FileName: String; const Progress, ProgressMax: Int64): Boolean;
begin
  Result := True;
end;

procedure InitializeWizard;
begin
  DownloadPage := CreateDownloadPage(SetupMessage(msgWizardPreparing),
    'Downloading AltDock...', @OnDownloadProgress);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Code: Integer;
begin
  Result := True;
  if CurPageID <> wpReady then Exit;
  DownloadPage.Clear;
  // The download is rejected unless it matches this SHA-256.
  DownloadPage.Add('{#SetupUrl}', 'altdock-setup.exe', '{#SetupSha256}');
  DownloadPage.Show;
  try
    try
      DownloadPage.Download;
    except
      if not DownloadPage.AbortedByUser then
        SuppressibleMsgBox('Download failed: ' + GetExceptionMessage, mbCriticalError, MB_OK, IDOK);
      Result := False;
      Exit;
    end;
    if not Exec(ExpandConstant('{tmp}\altdock-setup.exe'), '/SILENT /NORESTART', '',
                SW_SHOW, ewWaitUntilTerminated, Code) or (Code <> 0) then
    begin
      SuppressibleMsgBox('The installer did not finish (code ' + IntToStr(Code) + ').',
        mbCriticalError, MB_OK, IDOK);
      Result := False;
    end;
  finally
    DownloadPage.Hide;
  end;
end;
