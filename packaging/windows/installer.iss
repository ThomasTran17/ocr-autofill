; Inno Setup script for the offline Windows installer.
;
; Build the bundle first:
;   powershell -File scripts\build_windows.ps1
;   python scripts\build_offline_bundle.py ^
;       --app-dist dist\OCR-Autofill ^
;       --ollama-bin C:\path\to\ollama.exe ^
;       --platform windows ^
;       --archive
;
; Then compile this file with Inno Setup (ISCC.exe).  The bundle must exist at
; dist\offline\windows\OCR-Autofill (relative to the repository root).

#define AppName "OCR Autofill"
#define AppVersion "0.1.3"
#define BundleDir "..\..\dist\offline\windows\OCR-Autofill"

[Setup]
AppId={{8F4C2E4B-6B2A-4F5D-9C3E-1B7A9D2E5F10}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=OCR Autofill
DefaultDirName={autopf}\OCR Autofill
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=..\..\dist\installer
OutputBaseFilename=OCR-Autofill-Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
UninstallDisplayIcon={app}\OCR-Autofill.exe

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Tạo shortcut Desktop"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\OCR-Autofill.exe"
Name: "{group}\Gỡ cài đặt {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\OCR-Autofill.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\OCR-Autofill.exe"; Description: "Chạy {#AppName}"; Flags: nowait postinstall skipifsilent

; User data (configs/, output/, .browser_profile/) is intentionally left in
; place on uninstall so a reinstall/upgrade keeps the profile and audit logs.
