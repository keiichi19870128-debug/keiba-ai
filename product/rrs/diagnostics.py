"""動作環境の診断（問い合わせ対応の省力化）。

利用者が「診断情報をコピー」で問い合わせに貼れるテキストを作る。競馬データ・馬名・レース名・個人のパスは含めない。
"""
from __future__ import annotations

import os
import platform
import shutil
import struct
import sys

from . import config


def _jvlink_registry():
    """JV-Link の COM 登録（ProgID → CLSID → サーバーの場所）を調べる。Windows 以外では None。"""
    if sys.platform != "win32":
        return None
    import winreg  # noqa: PLC0415
    out = {"progid": False, "inproc32": None, "local": None, "views": []}
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"JVDTLab.JVLink\CLSID") as k:
            clsid = winreg.QueryValue(k, None)
            out["progid"] = True
    except OSError:
        return out
    for view, name in ((winreg.KEY_WOW64_64KEY, "64bit"), (winreg.KEY_WOW64_32KEY, "32bit")):
        for sub in ("InprocServer32", "LocalServer32"):
            try:
                with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"CLSID\{clsid}\{sub}", 0, winreg.KEY_READ | view) as k:
                    out["views"].append(f"{name}:{sub}")
            except OSError:
                pass
    return out


def check_jvlink() -> dict:
    py_bits = struct.calcsize("P") * 8
    reg = _jvlink_registry()
    if reg is None:
        return {"ok": False, "level": "info", "title": "JV-Link", "detail": "Windows 以外のため JV-Link は使えません（体験データのみ）"}
    if not reg["progid"]:
        return {"ok": False, "level": "error", "title": "JV-Link",
                "detail": "JV-Link がインストールされていません。JRA-VAN のサイトから JV-Link をインストールしてください。"}
    want = f"{py_bits}bit"
    if not any(v.startswith(want) for v in reg["views"]):
        return {"ok": False, "level": "error", "title": "JV-Link",
                "detail": f"本ソフトは {py_bits}bit 版です。{py_bits}bit 用の JV-Link が見つかりません（登録: {', '.join(reg['views']) or 'なし'}）。"
                          "JV-Link を最新版（64bit 対応版）に更新してください。"}
    try:
        from .jvdata.jvlink import create_com  # noqa: PLC0415
        create_com()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "level": "error", "title": "JV-Link", "detail": f"JV-Link を起動できません（{type(e).__name__}）"}
    return {"ok": True, "level": "ok", "title": "JV-Link", "detail": f"利用できます（{', '.join(reg['views'])}）"}


def check_ffmpeg() -> dict:
    from .render.export import encoders, ffmpeg_path  # noqa: PLC0415
    enc = encoders()
    if not enc:
        return {"ok": False, "level": "error", "title": "動画エンコーダ", "detail": "FFmpeg が見つかりません。再インストールしてください。"}
    need = {"MP4": {"h264_mf", "libopenh264", "libx264"}, "透過WebM": {"libvpx-vp9"}, "透過MOV": {"prores_ks", "qtrle"}}
    miss = [k for k, v in need.items() if not (enc & v)]
    h = [e for e in ("h264_mf", "libopenh264", "libx264") if e in enc]
    return {"ok": not miss, "level": "ok" if not miss else "error", "title": "動画エンコーダ",
            "detail": ("すべての形式を書き出せます" if not miss else f"書き出せない形式: {', '.join(miss)}") + f"（H.264: {h[0] if h else 'なし'}"
                      + ("・同梱" if "ffmpeg" in os.path.dirname(ffmpeg_path()).lower() else "") + "）"}


def check_fonts() -> dict:
    from .render.renderer import font  # noqa: PLC0415
    f = font(24)
    name = " ".join(f.getname()) if hasattr(f, "getname") else "default"
    ok = "Noto" in name or "Yu" in name or "Meiryo" in name or "Gothic" in name
    return {"ok": ok, "level": "ok" if ok else "warn", "title": "日本語フォント", "detail": name}


def check_disk() -> dict:
    out = config.output_dir()
    free = shutil.disk_usage(out).free / 1e9
    return {"ok": free > 5, "level": "ok" if free > 5 else "warn", "title": "空き容量",
            "detail": f"出力先ドライブの空き {free:.1f} GB" + ("" if free > 5 else "（透過 MOV は 1 本で数 GB になることがあります）")}


def run_all() -> list:
    res = []
    for fn in (check_jvlink, check_ffmpeg, check_fonts, check_disk):
        try:
            res.append(fn())
        except Exception as e:  # noqa: BLE001
            res.append({"ok": False, "level": "error", "title": fn.__name__, "detail": f"{type(e).__name__}"})
    return res


def report_text(extra: dict | None = None) -> str:
    """問い合わせ用の診断テキスト（競馬データ・馬名・個人のパスを含めない）。"""
    from . import license as L  # noqa: PLC0415
    lic = L.current()
    lines = [f"{config.APP_NAME} {config.VERSION} ({config.SID_VERSION})",
             f"OS: {platform.platform()}  Python {platform.python_version()} {struct.calcsize('P') * 8}bit",
             f"版: {'有料版' if lic.is_pro else '無料版'}  ライセンスID: {lic.license_id or '-'}",
             f"Sid 設定: {'登録済みID' if config.SID != 'UNKNOWN' else 'UNKNOWN'}"]
    for r in run_all():
        lines.append(f"[{r['level']}] {r['title']}: {r['detail']}")
    for k, v in (extra or {}).items():
        lines.append(f"{k}: {v}")
    home = os.path.expanduser("~")
    return "\n".join(lines).replace(home, "%USERPROFILE%")
