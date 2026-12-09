# PyInstaller 設定（Windows 64bit, onedir）。build.ps1 から呼ぶ。
# 同梱: vendor/ffmpeg（LGPL 版）, vendor/fonts（Noto Sans CJK JP, OFL）, docs（マニュアル等）
from pathlib import Path

root = Path(SPECPATH).parent
datas = [
    (str(root / "rrs" / "course" / "courses.json"), "rrs/course"),
    (str(root / "rrs" / "web" / "index.html"), "rrs/web"),
    (str(root / "rrs" / "license_pub.txt"), "rrs"),
    (str(root / "docs" / "manual.html"), "docs"),
    (str(root / "docs" / "FAQ.txt"), "docs"),
    (str(root / "docs" / "EULA.txt"), "docs"),
    (str(root / "docs" / "THIRD_PARTY_NOTICES.txt"), "docs"),
    (str(root / "vendor" / "ffmpeg"), "ffmpeg"),
    (str(root / "vendor" / "fonts"), "fonts"),
]
datas = [(s, d) for s, d in datas if Path(s).exists() and (Path(s).is_file() or any(Path(s).iterdir()))]
a = Analysis([str(root / "packaging" / "launcher.py")], pathex=[str(root)], datas=datas,
             hiddenimports=["win32com.client", "pythoncom", "scipy.interpolate", "scipy.ndimage", "cv2"],
             excludes=["tkinter", "matplotlib", "pandas", "IPython", "pytest"], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="RaceReplayStudio", console=True,
          icon=str(root / "packaging" / "app.ico") if (root / "packaging" / "app.ico").exists() else None,
          version=str(root / "packaging" / "version_info.txt"))
coll = COLLECT(exe, a.binaries, a.datas, name="RaceReplayStudio")
