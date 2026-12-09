; Inno Setup 6 用。自己解凍形式のインストーラー（RaceReplayStudio_Setup_<版>.exe）を作る（JRA-VAN 登録基準 12）。
#define AppName "レース展開アニメーター"
#define AppNameAscii "RaceReplayStudio"
#define AppVersion "0.9.0"

[Setup]
AppId={{6B0E1D2C-8C7A-4E0B-9B57-52A1C0D7F3A1}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=（作者名：JRA-VAN 作者登録の名義に合わせて記入）
DefaultDirName={autopf}\{#AppNameAscii}
DefaultGroupName={#AppName}
OutputDir=..\dist
OutputBaseFilename={#AppNameAscii}_Setup_{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
LicenseFile=..\docs\EULA.txt
InfoBeforeFile=..\docs\install_notes.txt
WizardStyle=modern
PrivilegesRequiredOverridesAllowed=dialog

[Languages]
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"

[Tasks]
Name: "desktopicon"; Description: "デスクトップにアイコンを作る"; Flags: unchecked

[Files]
Source: "..\dist\RaceReplayStudio\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\RaceReplayStudio.exe"
Name: "{group}\使い方（マニュアル）"; Filename: "{app}\_internal\docs\manual.html"
Name: "{group}\アンインストール"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\RaceReplayStudio.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\RaceReplayStudio.exe"; Description: "今すぐ起動する"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; 取り込んだレース情報（利用者の PC 内の索引）も削除する。作った動画（ビデオ フォルダ）は残す。
Type: filesandordirs; Name: "{localappdata}\RaceReplayStudio\races.sqlite3"
Type: filesandordirs; Name: "{localappdata}\RaceReplayStudio\demo.sqlite3"
