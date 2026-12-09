"""製品の設定値。"""
import os
import sys
from pathlib import Path

APP_NAME = "レース展開アニメーター"
APP_NAME_ASCII = "RaceReplayStudio"
VERSION = "0.9.0"

# JV-Link の Sid（JRA-VAN ソフト登録の手順: 作者ID/ソフトウェアID/ソフト名/バージョン）
# 作者 ID・ソフトウェア ID は JRA-VAN の作者登録後に発行される。発行までは仕様書のとおり "UNKNOWN" を使う。
AUTHOR_ID = os.environ.get("RRS_AUTHOR_ID", "")        # 例 SAxxxxxx（未取得）
SOFTWARE_ID = os.environ.get("RRS_SOFTWARE_ID", "")    # 例 SDxxxxxx（未取得）
SID_SOFT_NAME = "RaceReplayStudio"                      # 半角英数字・_・. のみ。ソフト名＋バージョンで 45byte 以内
SID_VERSION = "Ver." + VERSION + "_x64"


def make_sid(author_id: str = AUTHOR_ID, software_id: str = SOFTWARE_ID) -> str:
    if not (author_id and software_id):
        return "UNKNOWN"
    sid = f"{author_id}/{software_id}/{SID_SOFT_NAME}/{SID_VERSION}"
    assert len(SID_SOFT_NAME + SID_VERSION) <= 45 and all(c.isalnum() or c in "_." for c in SID_SOFT_NAME + SID_VERSION)
    return sid


SID = make_sid()


def data_dir() -> Path:
    """利用者の PC 内の作業フォルダ（Windows: %LOCALAPPDATA%\\RaceReplayStudio）。サーバーへは送らない。"""
    base = os.environ.get("LOCALAPPDATA") if sys.platform == "win32" else os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))
    p = Path(os.environ.get("RRS_DATA_DIR", Path(base) / APP_NAME_ASCII))
    p.mkdir(parents=True, exist_ok=True)
    return p


def output_dir() -> Path:
    p = Path(os.environ.get("RRS_OUTPUT_DIR", Path.home() / "Videos" / APP_NAME_ASCII))
    p.mkdir(parents=True, exist_ok=True)
    return p


def resource_path(*parts) -> Path:
    """PyInstaller で固めた場合も同梱リソースを見つける。"""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base.joinpath(*parts)
