; Inno Setup script for Locator2-Setup.exe. Built by .github/workflows/windows.yml after
; PyInstaller has made dist\Locator2; by hand:  iscc /DAppVersion=1.2.3 packaging\windows\locator2.iss
;
; Installs for the current user only (no administrator rights, no UAC prompt) into
; %LOCALAPPDATA%\Programs\Locator2. The boards are kept apart, in %LOCALAPPDATA%\Locator2,
; so updating or uninstalling never touches them.

#ifndef AppVersion
  #define AppVersion "0.0.0.0"
#endif

[Setup]
AppId={{6F1C2B7E-4E0B-4C59-9E3A-1B7D2C8A9F41}
AppName=Locator2
AppVersion={#AppVersion}
AppVerName=Locator2 {#AppVersion}
AppPublisher=Locator2
AppPublisherURL=https://github.com/ChuckyGang/Locator2
AppSupportURL=https://github.com/ChuckyGang/Locator2/issues
VersionInfoVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\Locator2
DefaultGroupName=Locator2
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\dist
OutputBaseFilename=Locator2-Setup
SetupIconFile=locator2.ico
UninstallDisplayIcon={app}\Locator2.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; Close a running Locator2 before files are replaced.
CloseApplications=yes
RestartApplications=no

[Tasks]
Name: desktopicon; Description: "Put an icon on the desktop"; GroupDescription: "Icons:"

[InstallDelete]
; An update replaces the whole program: drop files the new version no longer has.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\..\dist\Locator2\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Locator2"; Filename: "{app}\Locator2.exe"; Comment: "PCB net viewer: open it, then add your boards in the browser"
Name: "{autodesktop}\Locator2"; Filename: "{app}\Locator2.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Locator2.exe"; Description: "Start Locator2 now"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Messages]
FinishedLabel=Locator2 is installed. It runs in a small window and opens in your web browser; close the window to stop it.%n%nYour boards are kept in AppData\Local\Locator2 in your user folder and stay there if you uninstall.
