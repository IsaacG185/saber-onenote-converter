; Windows installer, made with Inno Setup:
;   iscc /DAppVersion=1.0.0 packaging\installer.iss
; It installs for the current user only, so nobody needs administrator rights.

#ifndef AppVersion
  #error Pass the version with /DAppVersion=1.0.0
#endif

[Setup]
; Windows recognises updates by this ID, so never change it.
AppId={{6E0C3B0A-6B0E-4C53-9C1D-8C1B7F5A2D41}
AppName=Saber2OneNote
AppVersion={#AppVersion}
AppPublisher=Saber2OneNote contributors
VersionInfoVersion={#AppVersion}
DefaultDirName={autopf}\Saber2OneNote
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
DisableDirPage=yes
DisableReadyPage=yes
CloseApplications=force
SourceDir=..
OutputDir=.
OutputBaseFilename=Saber2OneNote-Windows-Setup
SetupIconFile=packaging\icon.ico
UninstallDisplayIcon={app}\Saber2OneNote.exe
UninstallDisplayName=Saber2OneNote
WizardStyle=modern
Compression=lzma2
SolidCompression=yes

[InstallDelete]
; Don't leave libraries from an older version behind.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\Saber2OneNote\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Tasks]
Name: desktopicon; Description: "Add a shortcut to the desktop"

[Icons]
Name: "{autoprograms}\Saber2OneNote"; Filename: "{app}\Saber2OneNote.exe"
Name: "{autodesktop}\Saber2OneNote"; Filename: "{app}\Saber2OneNote.exe"; Tasks: desktopicon

[Registry]
; The app adds this itself when sync is turned on; uninstalling removes it.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "Saber2OneNote"; Flags: dontcreatekey uninsdeletevalue

[Run]
Filename: "{app}\Saber2OneNote.exe"; Description: "Start Saber2OneNote"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Forget the Microsoft sign-in. Notes and conversions are left alone.
Type: files; Name: "{%USERPROFILE}\.saber2onenote\login.json"
