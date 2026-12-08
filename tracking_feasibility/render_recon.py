"""再現データから、独自グラフィックのレース再現動画を書き出す（JRA の映像・音声は一切含まない）。

出力（--out フォルダ）:
  <name>.mp4         H.264 / 1920x1080 / 30fps（背景あり）
  <name>_alpha.webm  VP9 + アルファ（背景透過）。ブラウザ、OBS、DaVinci Resolve など向け
  <name>_alpha.mov   ProRes 4444 + アルファ（背景透過）。Premiere Pro / Final Cut / DaVinci 向け。容量が大きいので --prores-sec 秒だけ
  <name>_preview.png 確認用の静止画

表示ルール（実測と推定を混同させない）:
  実測 = 塗りつぶしの丸 / 推定 = 半透明 + 点線の輪 / データなし = コース上に描かず「データなし」欄に列挙
  横位置（内外）のデータが無いモードでは、内外は重なり回避のための表示配置であることを画面に明記する。

使い方:
  python render_recon.py results out       # 公式記録型データからの再現
  python render_recon.py overlay out       # トラッキング表示の解析結果からの再現（+ 先頭位置は公式ハロンタイム）
"""
import json
import math
import os
import subprocess
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import results_reconstruct as RR  # noqa: E402
import synth_race as S  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
W, H, FPS = 1920, 1080, 30
MAP_CX, MAP_CY, MAP_S = 960, 470, 1.62  # コース図の中心と縮尺(px/m)
BAR_X0, BAR_X1, BAR_Y = 170, 1750, 960
BAR_SPAN = 60.0
WHITE = (255, 255, 255, 255)


def map_xy(xy):
    # コース中心 (0, R) を画面中心に
    return (MAP_CX + xy[0] * MAP_S, MAP_CY - (xy[1] - S.R) * MAP_S)


def course_layer():
    img = np.zeros((H, W, 4), np.uint8)
    for lane, col, th in ((-1.0, (235, 235, 235, 255), 3), (28.0, (150, 150, 150, 200), 2)):
        pts = np.int32([map_xy(S.world_xy(u, lane)) for u in np.linspace(0, S.PERIM, 600)])
        cv2.polylines(img, [pts], True, col, th, cv2.LINE_AA)
    # ゴール板
    gx, gy = map_xy(S.world_xy(S.FINISH_U, -4))
    gx2, gy2 = map_xy(S.world_xy(S.FINISH_U, 30))
    cv2.line(img, (int(gx), int(gy)), (int(gx2), int(gy2)), (60, 60, 230, 255), 3, cv2.LINE_AA)
    cv2.putText(img, "GOAL", (int(gx) - 30, int(gy2) + 28), cv2.FONT_HERSHEY_DUPLEX, 0.7, (60, 60, 230, 255), 2, cv2.LINE_AA)
    # 位置バー
    cv2.line(img, (BAR_X0, BAR_Y), (BAR_X1, BAR_Y), (200, 200, 200, 220), 2, cv2.LINE_AA)
    for m in range(0, int(BAR_SPAN) + 1, 10):
        x = int(BAR_X1 - m / BAR_SPAN * (BAR_X1 - BAR_X0))
        cv2.line(img, (x, BAR_Y - 8), (x, BAR_Y + 8), (200, 200, 200, 220), 2)
        cv2.putText(img, f"-{m}m" if m else "TOP", (x - 22, BAR_Y + 34), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (220, 220, 220, 230), 1, cv2.LINE_AA)
    return img


def dashed_circle(img, c, r, col, th=2, seg=12):
    for k in range(seg):
        if k % 2 == 0:
            cv2.ellipse(img, c, (r, r), 0, k * 360 / seg, (k + 1) * 360 / seg, col, th, cv2.LINE_AA)


def icon(img, x, y, num, measured, r=17):
    wk = S.waku_of(num)
    b, g, rr = S.WAKU_BGR[wk]
    a = 255 if measured else 120
    c = (int(x), int(y))
    cv2.circle(img, c, r, (b, g, rr, a), -1, cv2.LINE_AA)
    if measured:
        cv2.circle(img, c, r, (255, 255, 255, 255), 2, cv2.LINE_AA)
    else:
        dashed_circle(img, c, r + 2, (255, 255, 255, 255), 2)
    txt = (0, 0, 0, 255) if wk in (1, 5, 8) else (255, 255, 255, 255)
    s = str(num)
    (tw, th), _ = cv2.getTextSize(s, cv2.FONT_HERSHEY_DUPLEX, 0.62, 2)
    cv2.putText(img, s, (int(x - tw / 2), int(y + th / 2)), cv2.FONT_HERSHEY_DUPLEX, 0.62, txt, 2, cv2.LINE_AA)


def text(img, s, org, scale=0.7, col=WHITE, th=2):
    # 日本語は Hershey フォントに無いため、画面内の表記は英語にする（素材として編集側で日本語テロップを載せる想定）
    cv2.putText(img, s, org, cv2.FONT_HERSHEY_DUPLEX, scale, (0, 0, 0, 160), th + 1, cv2.LINE_AA)
    cv2.putText(img, s, org, cv2.FONT_HERSHEY_DUPLEX, scale, col, th, cv2.LINE_AA)


def load(mode, race):
    T = np.load(os.path.join(HERE, race, "truth.npz"))
    facts = RR.official_facts(T)
    funcs, anchors, lead_t2d = RR.reconstruct(facts, S.N)
    end = float(np.nanmax(facts["finish"])) + 1.5
    nums = [int(x) for x in T["nums"]]
    if mode == "results":
        anc_t = {i: [a[0] for a in anchors[i] if a[2] == "実測"] for i in range(S.N)}

        def at(t):
            d = np.array([float(f(t)) for f in funcs])
            measured = np.array([any(abs(t - a) < 0.05 for a in anc_t[i]) for i in range(S.N)])
            cat = np.where(measured, 1, 2)
            return d, None, cat
        return at, end, nums, "results"
    R = np.load(os.path.join(HERE, race, "recon_overlay.npz"))
    cat10, val10, t10 = R["cat"], R["val"], R["t"]

    def at(t):
        f = t * S.FPS
        a = int(math.floor(f))
        b = min(a + 1, len(t10) - 1)
        a = min(a, len(t10) - 1)
        w = f - a
        cat = np.minimum(cat10[a], cat10[b])
        cat = np.where((cat10[a] == 0) | (cat10[b] == 0), 0, np.where((cat10[a] == 1) & (cat10[b] == 1), 1, 2))
        v = val10[a] * (1 - w) + val10[b] * w
        lead = float(min(lead_t2d(t), S.DIST)) if t > 0 else 0.0
        d = lead - v[:, 0]
        return d, v[:, 1], cat
    return at, end, nums, "overlay"


def render(mode, race, outdir, prores_sec=4.0):
    os.makedirs(outdir, exist_ok=True)
    at, end, nums, kind = load(mode, race)
    name = os.path.join(outdir, f"replay_{kind}")
    base = course_layer()
    bg = np.zeros((H, W, 3), np.uint8)
    bg[:] = (40, 70, 35)
    ff = ["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-"]
    p_webm = subprocess.Popen(ff + ["-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "3M", "-deadline", "realtime",
                                    "-cpu-used", "8", "-row-mt", "1", "-auto-alt-ref", "0", name + "_alpha.webm"], stdin=subprocess.PIPE)
    p_mp4 = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}",
                              "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                              "-pix_fmt", "yuv420p", name + ".mp4"], stdin=subprocess.PIPE)
    p_mov = subprocess.Popen(ff + ["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", name + "_alpha.mov"],
                             stdin=subprocess.PIPE)
    pr_start = max(0.0, end - 12.0)
    n_frames = int(end * FPS)
    stats = dict(frames=n_frames, measured=0, estimated=0, unknown=0)
    preview_at = None
    for k in range(n_frames):
        t = k / FPS
        d, lane, cat = at(t)
        img = base.copy()
        lead = np.nanmax(np.where(cat > 0, d, np.nan)) if (cat > 0).any() else 0.0
        order = np.argsort(np.nan_to_num(d, nan=-1e9))
        placed = []
        unknown = []
        for i in order:
            if cat[i] == 0 or not np.isfinite(d[i]):
                unknown.append(nums[i])
                continue
            dd = min(d[i], S.DIST + 40)
            u = (S.START_U + dd) % S.PERIM
            if lane is not None and np.isfinite(lane[i]):
                ln = lane[i]
            else:
                # 横位置データなし: 重なりを避けるための表示上の配置
                ln = 3.0
                for (pu, pl) in placed:
                    if abs(pu - dd) < 7.0 and abs(pl - ln) < 6.0:
                        ln = pl + 6.0
            placed.append((dd, ln))
            x, y = map_xy(S.world_xy(u, ln))
            icon(img, x, y, nums[i], cat[i] == 1, r=15)
            gap = lead - d[i]
            bx = BAR_X1 - min(gap, BAR_SPAN) / BAR_SPAN * (BAR_X1 - BAR_X0)
            by = BAR_Y - 30 - (12 if gap >= BAR_SPAN else 0)
            icon(img, bx, by, nums[i], cat[i] == 1, r=14)
        if k >= n_frames - 1 or True:
            stats["measured"] += int((cat == 1).sum())
            stats["estimated"] += int((cat == 2).sum())
            stats["unknown"] += int((cat == 0).sum())
        togo = max(0.0, S.DIST - lead)
        text(img, f"{togo:4.0f}m to go", (60, 70), 1.1)
        text(img, "SOLID = measured   DASHED = estimated (interpolated)", (60, 1050), 0.6, th=1)
        if kind == "results":
            text(img, "Lateral (inside/outside) position: NO DATA - spacing is for display only", (980, 1050), 0.6, (120, 220, 255, 255), 1)
        if unknown:
            text(img, "NO DATA: " + " ".join(str(n) for n in sorted(unknown)), (1300, 70), 0.75, (120, 200, 255, 255))
        text(img, "Reconstructed graphic - no official footage", (1300, 110), 0.55, th=1)
        rgba = cv2.cvtColor(img, cv2.COLOR_BGRA2RGBA)
        p_webm.stdin.write(rgba.tobytes())
        a = img[..., 3:4].astype(np.float32) / 255.0
        comp = (img[..., :3].astype(np.float32) * a + bg.astype(np.float32) * (1 - a)).astype(np.uint8)
        p_mp4.stdin.write(comp.tobytes())
        if pr_start <= t < pr_start + prores_sec:
            p_mov.stdin.write(rgba.tobytes())
        if preview_at is None and togo <= 450:
            preview_at = k
            cv2.imwrite(name + "_preview.png", comp)
        if False:
            cv2.imwrite(name + "_preview.png", comp)
    for p in (p_webm, p_mp4, p_mov):
        p.stdin.close()
        p.wait()
    return name, stats


def verify(name):
    """書き出したファイルの形式とアルファの有無を ffprobe と実デコードで確認する。"""
    out = {}
    for ext in (".mp4", "_alpha.webm", "_alpha.mov"):
        f = name + ext
        info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", f],
                                         capture_output=True, text=True).stdout)
        st = info["streams"][0]
        tags = st.get("tags", {})
        dec = ["-c:v", "libvpx-vp9"] if ext.endswith("webm") else []
        raw = subprocess.run(["ffmpeg", "-loglevel", "error", *dec, "-i", f, "-frames:v", "1", "-f", "rawvideo",
                              "-pix_fmt", "rgba", "-"], capture_output=True).stdout
        alpha = np.frombuffer(raw, np.uint8).reshape(-1, 4)[:, 3]
        out[os.path.basename(f)] = dict(codec=st["codec_name"], pix_fmt=st.get("pix_fmt"), alpha_mode=tags.get("alpha_mode") or tags.get("ALPHA_MODE"),
                                        size_MB=round(int(info["format"]["size"]) / 1e6, 1), duration_s=round(float(info["format"]["duration"]), 1),
                                        transparent_pixels_in_frame_1_pct=round(100 * float((alpha < 10).mean()), 1))
    return out


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "results"
    race = sys.argv[2] if len(sys.argv) > 2 else "out"
    name, stats = render(mode, race, os.path.join(HERE, race, "render"))
    res = dict(stats=stats, files=verify(name))
    json.dump(res, open(name + "_check.json", "w"), ensure_ascii=False, indent=2)
    print(json.dumps(res, ensure_ascii=False, indent=2))
