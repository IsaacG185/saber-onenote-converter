; Windows installer, made with Inno Setup:
;   iscc /DAppVersion=1.0.0 packaging\installer.iss
; It installs for the current user only, so nobody needs administrator rights.

#ifndef AppVersion
  #error Pass the version with /DAppVersion=1.0.0
#endif

[Setup]
; Windows recognises updates by this ID, so never change it.
AppId={{6E0C3B0A-6B0E-4C53-9C1D-8C1B7F5A2D41}
AppName=Saber OneNote Converter
AppVersion={#AppVersion}
AppPublisher=Saber OneNote Converter contributors
VersionInfoVersion={#AppVersion}
DefaultDirName={autopf}\Saber OneNote Converter
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
DisableDirPage=yes
DisableReadyPage=yes
CloseApplications=force
SourceDir=..
OutputDir=.
OutputBaseFilename=Saber-OneNote-Converter-Windows-Setup
SetupIconFile=packaging\icon.ico
UninstallDisplayIcon={app}\Saber OneNote Converter.exe
UninstallDisplayName=Saber OneNote Converter
WizardStyle=modern
Compression=lzma2
SolidCompression=yes

[InstallDelete]
; Don't leave libraries from an older version behind.
Type: filesandordirs; Name: "{app}\_internal"
; The app's first name.
Type: files; Name: "{app}\Saber2OneNote.exe"
Type: files; Name: "{autoprograms}\Saber2OneNote.lnk"
Type: files; Name: "{autodesktop}\Saber2OneNote.lnk"

[Files]
Source: "dist\Saber OneNote Converter\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Tasks]
Name: desktopicon; Description: "Add a shortcut to the desktop"

[Icons]
Name: "{autoprograms}\Saber OneNote Converter"; Filename: "{app}\Saber OneNote Converter.exe"
Name: "{autodesktop}\Saber OneNote Converter"; Filename: "{app}\Saber OneNote Converter.exe"; Tasks: desktopicon

[Registry]
; Early versions started together with Windows.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "Saber2OneNote"; Flags: dontcreatekey deletevalue

[Run]
Filename: "{app}\Saber OneNote Converter.exe"; Description: "Start Saber OneNote Converter"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Forget the Microsoft sign-in. Notes and conversions are left alone.
Type: files; Name: "{%USERPROFILE}\.saber2onenote\login.json"
