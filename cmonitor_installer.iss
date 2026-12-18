[Setup]
AppName=Cmonitor
AppVersion=1.0.0
AppPublisher=Cmonitor
DefaultDirName={autopf}\Cmonitor
DefaultGroupName=Cmonitor
OutputBaseFilename=Setup_Cmonitor_v1.0
Compression=lzma2/ultra64
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "dist\run\run.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "dist\run\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Cmonitor"; Filename: "{app}\run.exe"
Name: "{autodesktop}\Cmonitor"; Filename: "{app}\run.exe"; Tasks: desktopicon

[Run]
; run.exe wajib Administrator (uac_admin=True di run.spec). Entri postinstall dijalankan sebagai user biasa,
; jadi pakai shellexec supaya Windows memunculkan prompt UAC (tanpa ini: "CreateProcess failed; code 740").
Filename: "{app}\run.exe"; Description: "Jalankan Controller Cmonitor"; Flags: nowait postinstall skipifsilent shellexec

[UninstallRun]
; Server otomatis (Task Scheduler "Cmonitor Server", dibuat lewat Pengaturan Server di panel kontrol):
; dihentikan lalu dihapus. Kalau task-nya tidak ada, schtasks hanya gagal tanpa mengganggu uninstall.
Filename: "{sys}\schtasks.exe"; Parameters: "/End /TN ""Cmonitor Server"""; Flags: runhidden; RunOnceId: "CmonitorServerEnd"
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""Cmonitor Server"" /F"; Flags: runhidden; RunOnceId: "CmonitorServerDelete"
