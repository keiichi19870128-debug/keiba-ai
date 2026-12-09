"""動画ファイルへの書き出し（FFmpeg）。

- MP4（H.264）: Windows では OS 標準の Media Foundation エンコーダ（h264_mf）を優先する。
  同梱する FFmpeg は LGPL 構成（GPL の libx264 を含めない）を想定。開発環境では libx264 も使う。
- 透過 WebM: VP9 + アルファ（libvpx-vp9, yuva420p）。ブラウザ・OBS・CapCut 等向け。
- 透過 MOV: ProRes 4444（prores_ks, yuva444p10le）と QuickTime Animation（qtrle, argb）。
- アルファはストレート（非プリマルチプライド）。
- 書き出したファイルには元データ（タイム等）を埋め込まない（-map_metadata -1。タイトルと出典だけを入れる）。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import zipfile
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

from .renderer import CREDIT, Renderer

FORMATS = {
    "mp4": "MP4（H.264・背景あり）",
    "greenback_mp4": "MP4（グリーンバック）",
    "webm": "透過 WebM（VP9）",
    "mov_prores": "透過 MOV（ProRes 4444）",
    "mov_animation": "透過 MOV（QuickTime Animation）",
    "png_zip": "透過 PNG 連番（zip）",
}
FREE_FORMATS = ("mp4", "webm")


def ffmpeg_path() -> str:
    from .. import config
    bundled = config.resource_path("ffmpeg", "ffmpeg.exe")
    return str(bundled) if bundled.exists() else (shutil.which("ffmpeg") or "ffmpeg")


@lru_cache(maxsize=1)
def encoders() -> set:
    try:
        out = subprocess.run([ffmpeg_path(), "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return {line.split()[1] for line in out.splitlines() if line.startswith(" V")}


def h264_args() -> list:
    enc = encoders()
    if "h264_mf" in enc:   # Windows Media Foundation（OS 付属）
        return ["-c:v", "h264_mf", "-b:v", "8M", "-pix_fmt", "nv12"]
    if "libopenh264" in enc:
        return ["-c:v", "libopenh264", "-b:v", "8M", "-pix_fmt", "yuv420p"]
    if "libx264" in enc:   # 開発・検証用（GPL。製品の同梱 FFmpeg では使わない）
        return ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]
    raise RuntimeError("H.264 エンコーダが見つかりません（診断情報を確認してください）")


def _meta(title: str) -> list:
    return ["-map_metadata", "-1", "-metadata", f"title={title}", "-metadata", f"comment={CREDIT}"]


def render_files(r: Renderer, outdir: str | Path, formats=("mp4", "webm"), basename="race", bg=(24, 40, 30),
                 t_from: float | None = None, t_to: float | None = None, progress=None, cancel=None) -> dict:
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    if r.o.edition != "pro":
        formats = [f for f in formats if f in FREE_FORMATS]
    W, H, fps = r.W, r.H, r.o.fps
    t_from = getattr(r, "t0", 0.0) if t_from is None else t_from
    t_to = r.end if t_to is None else min(t_to, r.end)
    n = max(1, int((t_to - t_from) * fps))
    ff = ffmpeg_path()
    base_rgba = [ff, "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W}x{H}", "-r", str(fps), "-i", "-"]
    base_rgb = [ff, "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps), "-i", "-"]
    meta = _meta(r.o.title or r.f.title)
    spec = {
        "webm": (base_rgba, ["-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "4M", "-deadline", "good", "-cpu-used", "5",
                             "-row-mt", "1", "-auto-alt-ref", "0"], f"{basename}_alpha.webm"),
        "mov_prores": (base_rgba, ["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-alpha_bits", "16",
                                   "-vendor", "apl0"], f"{basename}_alpha_prores4444.mov"),
        "mov_animation": (base_rgba, ["-c:v", "qtrle", "-pix_fmt", "argb"], f"{basename}_alpha_animation.mov"),
        "mp4": (base_rgb, h264_args() + ["-movflags", "+faststart"], f"{basename}.mp4"),
        "greenback_mp4": (base_rgb, h264_args() + ["-movflags", "+faststart"], f"{basename}_greenback.mp4"),
    }
    procs, files, bgs = {}, {}, {"mp4": np.array(bg, np.float32), "greenback_mp4": np.array((0, 177, 64), np.float32)}
    for fmt in formats:
        if fmt in spec:
            b, args, name = spec[fmt]
            procs[fmt] = subprocess.Popen(b + args + meta + [str(outdir / name)], stdin=subprocess.PIPE)
            files[fmt] = name
    png_dir = outdir / f"{basename}_png" if "png_zip" in formats else None
    if png_dir:
        png_dir.mkdir(exist_ok=True)
    preview = None
    try:
        for q in range(n):
            if cancel and cancel():
                raise InterruptedError("キャンセルしました")
            t = t_from + q / fps
            im = r.frame(t)
            arr = np.asarray(im)
            for fmt, p in procs.items():
                if fmt in bgs:
                    a = arr[..., 3:4].astype(np.float32) / 255
                    p.stdin.write((arr[..., :3] * a + bgs[fmt] * (1 - a)).astype(np.uint8).tobytes())
                else:
                    p.stdin.write(arr.tobytes())
            if png_dir:
                im.save(png_dir / f"{q:05d}.png", compress_level=3)
            if preview is None and t >= (t_from + t_to) * 0.75:
                preview = Image.new("RGBA", im.size, tuple(bg) + (255,))
                preview.alpha_composite(im)
                preview.convert("RGB").save(outdir / f"{basename}_preview.png")
            if progress and q % 10 == 0:
                progress(q / n)
    finally:
        for p in procs.values():
            try:
                p.stdin.close()
            except OSError:
                pass
            p.wait()
    bad = [f for f, p in procs.items() if p.returncode != 0]
    if bad:
        raise RuntimeError(f"書き出しに失敗しました: {', '.join(FORMATS[b] for b in bad)}")
    if png_dir:
        zname = f"{basename}_alpha_png.zip"
        with zipfile.ZipFile(outdir / zname, "w", zipfile.ZIP_STORED) as z:
            for fn in sorted(os.listdir(png_dir)):
                z.write(png_dir / fn, f"{basename}_png/{fn}")
        shutil.rmtree(png_dir)
        files["png_zip"] = zname
    if progress:
        progress(1.0)
    return files


def check_alpha(path: str | Path) -> dict:
    """書き出したファイルを実際にデコードして、透明な画素があるか確かめる。"""
    path = str(path)
    dec = ["-c:v", "libvpx-vp9"] if path.endswith(".webm") else []
    raw = subprocess.run([ffmpeg_path(), "-loglevel", "error", *dec, "-ss", "2", "-i", path, "-frames:v", "1", "-f", "rawvideo",
                          "-pix_fmt", "rgba", "-"], capture_output=True).stdout
    if not raw:
        return {"ok": False}
    a = np.frombuffer(raw, np.uint8).reshape(-1, 4)[:, 3]
    return {"ok": True, "transparent_pct": round(100 * float((a < 10).mean()), 1)}
