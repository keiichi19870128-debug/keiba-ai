# Windows 64bit でのビルド手順（PowerShell）。費用のかかる処理・外部への送信はない。
#   1) Python 3.12 以上（64bit）と Inno Setup 6 をインストール
#   2) PS> powershell -ExecutionPolicy Bypass -File packaging\build.ps1
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

python -m venv .venv
.\.venv\Scripts\python -m pip install -U pip
.\.venv\Scripts\python -m pip install -r requirements-build.txt

# --- 同梱物（初回のみダウンロード） ---
New-Item -ItemType Directory -Force vendor\ffmpeg, vendor\fonts | Out-Null
function Get-ReleaseAsset($repo, $tag, $pattern) {
  $api = if ($tag) { "https://api.github.com/repos/$repo/releases/tags/$tag" } else { "https://api.github.com/repos/$repo/releases/latest" }
  $rel = Invoke-RestMethod $api -Headers @{ "User-Agent" = "build-script" }
  $a = $rel.assets | Where-Object { $_.name -match $pattern } | Select-Object -First 1
  if (-not $a) { throw "$repo に $pattern の配布物が見つかりません" }
  return $a.browser_download_url
}
if (-not (Test-Path vendor\ffmpeg\ffmpeg.exe)) {
  # LGPL 版（GPL の libx264 を含まない）。H.264 は Windows 標準の Media Foundation（h264_mf）を使う。
  $u = Get-ReleaseAsset "BtbN/FFmpeg-Builds" "latest" "^ffmpeg-n[0-9.]+-latest-win64-lgpl-[0-9.]+\.zip$"
  Invoke-WebRequest $u -OutFile vendor\ffmpeg.zip
  Expand-Archive vendor\ffmpeg.zip vendor\ffmpeg_x -Force
  Get-ChildItem vendor\ffmpeg_x -Recurse -Include ffmpeg.exe,ffprobe.exe | Copy-Item -Destination vendor\ffmpeg
  Get-ChildItem vendor\ffmpeg_x -Recurse -Include LICENSE.txt | Select-Object -First 1 | Copy-Item -Destination vendor\ffmpeg\LICENSE.txt
  Remove-Item vendor\ffmpeg.zip, vendor\ffmpeg_x -Recurse -Force
}
if (-not (Test-Path vendor\fonts\NotoSansCJKjp-Bold.otf)) {
  # Noto Sans CJK JP（SIL Open Font License）。取得できない場合は Windows の游ゴシック／メイリオで描画される。
  try {
    $u = Get-ReleaseAsset "notofonts/noto-cjk" $null "NotoSansCJKjp.*\.zip$|NotoSansJP.*\.zip$"
    Invoke-WebRequest $u -OutFile vendor\noto.zip
    Expand-Archive vendor\noto.zip vendor\noto_x -Force
    foreach ($w in "Bold", "Regular") {
      Get-ChildItem vendor\noto_x -Recurse -Include "*-$w.otf" | Where-Object { $_.Name -match "JP|jp" } | Select-Object -First 1 |
        Copy-Item -Destination "vendor\fonts\NotoSansCJKjp-$w.otf"
    }
    Get-ChildItem vendor\noto_x -Recurse -Include "LICENSE*", "OFL*" | Select-Object -First 1 | Copy-Item -Destination vendor\fonts\OFL.txt
    Remove-Item vendor\noto.zip, vendor\noto_x -Recurse -Force
  } catch { Write-Warning "Noto フォントを取得できませんでした: $_" }
}

# --- Sid（JRA-VAN の作者 ID・ソフトウェア ID）。未取得なら UNKNOWN のまま動く ---
if ($env:RRS_AUTHOR_ID -and $env:RRS_SOFTWARE_ID) {
  "AUTHOR_ID = `"$($env:RRS_AUTHOR_ID)`"`nSOFTWARE_ID = `"$($env:RRS_SOFTWARE_ID)`"`n" | Set-Content -Encoding utf8 rrs\_sid.py
} else { Write-Warning "RRS_AUTHOR_ID / RRS_SOFTWARE_ID が未設定のため Sid は UNKNOWN になります（申請版では必ず設定）" }

# --- 確認 ---
.\.venv\Scripts\python -m pytest -q tests
.\vendor\ffmpeg\ffmpeg.exe -hide_banner -encoders | Select-String "h264_mf|libvpx-vp9|prores_ks|qtrle"

# --- 実行ファイルとインストーラー ---
.\.venv\Scripts\pyinstaller --noconfirm --clean --distpath dist --workpath build packaging\rrs.spec
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" packaging\installer.iss
Write-Host "完成: dist\RaceReplayStudio_Setup_*.exe"
