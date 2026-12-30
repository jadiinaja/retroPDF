; Membuat retroPDF-Setup.exe dengan Inno Setup 6. Jalankan build.ps1 dulu.
#define Version "1.0.3"
#define Base GetEnv('LOCALAPPDATA') + "\retroPDF"

[Setup]
AppId={{0A8113CB-1CE8-4AA3-A3C9-4620D830C120}
AppName=retroPDF
AppVersion={#Version}
AppPublisher=jadiinaja
AppPublisherURL=https://github.com/jadiinaja/retroPDF
; dipasang per pengguna, tidak memerlukan hak admin
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\retroPDF
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
LicenseFile=LICENSE
SetupIconFile=assets\logo.ico
OutputDir={#Base}\release
OutputBaseFilename=retroPDF-Setup
UninstallDisplayIcon={app}\retroPDF.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ChangesAssociations=yes

[Tasks]
Name: "desktopicon"; Description: "Buat pintasan di Desktop"
Name: "openwith"; Description: "Tampilkan retroPDF di menu ""Buka dengan"" untuk berkas PDF"

[Files]
Source: "{#Base}\app\retroPDF\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\retroPDF"; Filename: "{app}\retroPDF.exe"
Name: "{autodesktop}\retroPDF"; Filename: "{app}\retroPDF.exe"; Tasks: desktopicon

[Registry]
; hanya menambah pilihan di "Buka dengan"; aplikasi PDF bawaan tidak diganti
Root: HKA; Subkey: "Software\Classes\retroPDF.pdf"; ValueType: string; ValueData: "Dokumen PDF"; Flags: uninsdeletekey; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\retroPDF.pdf\DefaultIcon"; ValueType: string; ValueData: "{app}\retroPDF.exe,0"; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\retroPDF.pdf\shell\open\command"; ValueType: string; ValueData: """{app}\retroPDF.exe"" ""%1"""; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\.pdf\OpenWithProgids"; ValueType: string; ValueName: "retroPDF.pdf"; ValueData: ""; Flags: uninsdeletevalue; Tasks: openwith

[Run]
Filename: "{app}\retroPDF.exe"; Description: "Jalankan retroPDF"; Flags: nowait postinstall skipifsilent
