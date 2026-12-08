"""GⅠ 各馬ラップ型データ → レース再現動画素材（独自グラフィック）。JRA の映像・音声・画像は使わない。

入力（dict / JSON）:
  title, venue, surface, distance, credit,
  horses: [{num, name, laps:[区間ラップ(秒) ...], diffs:[各棒での先頭差(秒) ...]（任意）}]
  leader: [先頭の各棒通過時刻の累計(秒)]（任意。無ければ各馬ラップから求める）

表示ルール:
  - 位置は「先頭からの距離差」を横軸にした帯で示す。縦方向の段は重なり回避のためだけで、内外を表さない（画面に明記）。
  - 各馬がハロン棒を通過した瞬間 = 実測（JRA 参考値）→ 塗りつぶし＋白枠で一瞬強調。それ以外 = 推定（補間）→ 半透明＋点線。
  - 追い抜きは「隣り合う棒で通過順が 0.1 秒を超えて入れ替わった」ものだけを、その区間を明示して表示する（区間内の時刻は出さない）。
  - 内外・区間内の追い抜きの瞬間など、データに無いものは表示しない。

出力: mp4（背景色 or グリーンバック）、webm（VP9 アルファ）、mov（ProRes 4444 アルファ）、mov（QuickTime Animation アルファ）、png 連番 zip
"""
import json
import math
import os
import shutil
import subprocess
import sys
import zipfile

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(__file__))
import lap_recon as LR  # noqa: E402

FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
FONT_R = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
WAKU_RGB = {1: (255, 255, 255), 2: (30, 30, 30), 3: (220, 40, 40), 4: (30, 90, 220),
            5: (240, 220, 40), 6: (40, 160, 60), 7: (250, 140, 30), 8: (250, 150, 190)}
FORMATS = ("mp4", "greenback_mp4", "webm", "mov_prores", "mov_animation", "png_zip")


def font(size, bold=True):
    return ImageFont.truetype(FONT if bold else FONT_R, size, index=0)


def waku_table(n):
    """JRA の枠順の割り当て（頭数が 8 を超えると外枠から 2 頭ずつ、さらに 3 頭ずつ）。"""
    if n <= 8:
        return {k: k for k in range(1, n + 1)}
    per = [n // 8] * 8
    for k in range(n % 8):
        per[7 - k] += 1
    out, num = {}, 1
    for w in range(8):
        for _ in range(per[w]):
            out[num] = w + 1
            num += 1
    return out


# ------------------------------------------------------------------ 入力の読み取りと検証
def parse_table(text):
    """CSV/TSV/空白区切りの表。1 行 1 頭: 馬番, 馬名, 値1, 値2, ...（見出し行は自動で読み飛ばす）"""
    rows = []
    for line in text.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        for sep in ("\t", ","):
            if sep in line:
                cells = [c.strip() for c in line.split(sep)]
                break
        else:
            cells = line.split()
        if not cells[0].isdigit():
            continue  # 見出し行
        rows.append(cells)
    return rows


def build_race(meta, laps_text, diffs_text=""):
    """フォーム入力から race dict を作り、検証結果（errors, warnings）も返す。"""
    errors, warnings = [], []
    try:
        dist = int(meta.get("distance", 0))
    except ValueError:
        dist = 0
    if dist < 1000 or dist > 3600:
        errors.append("距離は 1000〜3600m で入力してください。")
        return None, errors, warnings
    P = LR.poles(dist)
    horses = []
    rows_all = parse_table(laps_text)
    seen = [int(c[0]) for c in rows_all]
    dup = sorted({x for x in seen if seen.count(x) > 1})
    if dup:
        errors.append("馬番が重複しています: " + ", ".join(map(str, dup)))
    for cells in rows_all:
        num = int(cells[0])
        name = cells[1] if len(cells) > 1 and not _isnum(cells[1]) else ""
        vals = [c for c in cells[1:] if _isnum(c)]
        laps = [float(v) for v in vals]
        if len(laps) != len(P):
            errors.append(f"{num}番: 区間ラップが {len(laps)} 個です（{dist}m は {len(P)} 個必要）。")
            continue
        for k, v in enumerate(laps):
            lo, hi = (5.0, 20.0) if k == 0 else (9.0, 16.5)
            if not lo <= v <= hi:
                warnings.append(f"{num}番 {k + 1}区間目のラップ {v} 秒は通常の範囲外です。入力ミスがないか確認してください。")
        horses.append(dict(num=num, name=name, laps=laps))
    if len(horses) < 2 and not dup:
        errors.append("2 頭以上のデータが必要です。")
    if diffs_text.strip():
        dmap = {int(c[0]): [float(v) for v in c[1:] if _isnum(v)] for c in parse_table(diffs_text)}
        for h in horses:
            d = dmap.get(h["num"])
            if d is None:
                warnings.append(f"{h['num']}番の先頭差がありません。区間ラップの累計を使います。")
            elif len(d) != len(P):
                errors.append(f"{h['num']}番: 先頭差が {len(d)} 個です（{len(P)} 個必要）。")
            else:
                h["diffs"] = d
    race = dict(title=meta.get("title") or "レース再現", venue=meta.get("venue", ""), surface=meta.get("surface", ""),
                distance=dist, credit=meta.get("credit", ""), horses=horses)
    if not errors:
        T = pass_times(race)
        cum = np.array([np.cumsum(h["laps"]) for h in horses])
        dev = np.abs(cum - T).max()
        if dev > 0.35:
            warnings.append(f"区間ラップの累計と（先頭差から求めた）通過時刻が最大 {dev:.2f} 秒ずれています。丸めの範囲を超えています。")
        ties = (np.abs(T[:, -1][:, None] - T[:, -1][None]) < 0.05).sum() - len(horses)
        if ties:
            warnings.append("ゴールで同タイムの馬がいます。0.1 秒単位では前後を区別できないため、同列に表示します。")
    return race, errors, warnings


def _isnum(s):
    try:
        float(s)
        return True
    except ValueError:
        return False


def pass_times(race):
    hs = race["horses"]
    if all("diffs" in h for h in hs):
        leader = race.get("leader")
        if leader is None:
            cum = np.array([np.cumsum(h["laps"]) for h in hs])
            leader = cum.min(0)  # 先頭の通過時刻 = 各棒での最小値
        return np.array(leader)[None] + np.array([h["diffs"] for h in hs])
    return np.array([np.cumsum(h["laps"]) for h in hs])


# ------------------------------------------------------------------ 描画部品
def sprite(num, waku, measured, r):
    s = r * 2 + 12
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    c = WAKU_RGB[waku]
    a = 255 if measured else 140
    box = (6, 6, 6 + 2 * r, 6 + 2 * r)
    d.ellipse(box, fill=c + (a,))
    if measured:
        d.ellipse((3, 3, s - 4, s - 4), outline=(255, 255, 255, 255), width=4)
    else:
        for k in range(0, 360, 30):
            d.arc((3, 3, s - 4, s - 4), k, k + 15, fill=(255, 255, 255, 230), width=3)
    tc = (0, 0, 0, 255) if waku in (1, 5, 8) else (255, 255, 255, 255)
    f = font(int(r * 1.05))
    d.text((s / 2, s / 2), str(num), font=f, fill=tc, anchor="mm")
    return im


def text_img(draw, xy, s, size, fill=(255, 255, 255, 255), anchor="la", bold=True):
    f = font(size, bold)
    x, y = xy
    draw.text((x + 2, y + 2), s, font=f, fill=(0, 0, 0, 170), anchor=anchor)
    draw.text((x, y), s, font=f, fill=fill, anchor=anchor)


# ------------------------------------------------------------------ 本体
class Renderer:
    def __init__(self, race, W=1920, H=1080, fps=30, method="M5", span_m=None, flip_thr=0.3):
        self.race, self.W, self.H, self.fps = race, W, H, fps
        self.k = W / 1920
        hs = race["horses"]
        self.nums = [h["num"] for h in hs]
        self.names = [h.get("name", "") for h in hs]
        wk = waku_table(max(self.nums))
        self.waku = [wk.get(n, 8) for n in self.nums]
        self.dist = race["distance"]
        self.P = LR.poles(self.dist)
        self.T = pass_times(race)
        f = dict(poles=self.P, leader=self.T.min(0), diff=self.T - self.T.min(0), laps=None)
        self.funcs, _ = LR.reconstruct(f, method)
        self.end = float(self.T[:, -1].max()) + 2.5
        tt = np.arange(0, self.end, 1 / fps)
        D = np.stack([fn(tt) for fn in self.funcs], 1)
        gaps = np.clip(D.max(1, keepdims=True) - D, 0, None)
        self.span = span_m or float(np.clip(np.percentile(gaps.max(1), 90) * 1.15, 25, 120))
        r = int(26 * self.k)
        self.r = r
        self.sp = {(i, m): sprite(self.nums[i], self.waku[i], m, r) for i in range(len(hs)) for m in (True, False)}
        self.flips = LR.segment_flips(None, self.T, flip_thr)
        self.stats = dict(frames=0, measured=0, estimated=0)

    def frame(self, t):
        W, H, k = self.W, self.H, self.k
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dr = ImageDraw.Draw(im)
        n = len(self.nums)
        d = np.array([float(fn(t)) for fn in self.funcs])
        d = np.minimum(d, self.dist + 40)
        racing = d < self.dist
        lead = d.max()
        # 実測: このフレームの前後半フレーム以内にハロン棒を通過
        meas = np.zeros(n, bool)
        for i in range(n):
            meas[i] = bool(np.any(np.abs(self.T[i] - t) <= 0.5 / self.fps)) or t <= 0.5 / self.fps
        # 見出し
        text_img(dr, (60 * k, 40 * k), self.race["title"], int(46 * k))
        sub = " ".join(x for x in (self.race.get("venue"), self.race.get("surface"), f"{self.dist}m") if x)
        text_img(dr, (60 * k, 104 * k), sub, int(28 * k), bold=False)
        togo = max(0.0, self.dist - lead)
        passed = self.P[self.P <= lead + 1e-6]
        text_img(dr, (W - 60 * k, 40 * k), f"残り {togo:4.0f}m", int(46 * k), anchor="ra")
        if len(passed):
            text_img(dr, (W - 60 * k, 104 * k), f"先頭の通過: {self.dist - passed[-1]:.0f}m 地点（実測）", int(26 * k), (180, 230, 255, 255), anchor="ra", bold=False)
        # 帯（先頭からの距離差）
        x1, x0 = W - 140 * k, 140 * k
        y_axis = 760 * k
        dr.line((x0, y_axis, x1, y_axis), fill=(230, 230, 230, 230), width=max(2, int(3 * k)))
        step = 5 if self.span <= 40 else 10 if self.span <= 90 else 20
        for m in range(0, int(self.span) + 1, step):
            x = x1 - m / self.span * (x1 - x0)
            dr.line((x, y_axis - 10 * k, x, y_axis + 10 * k), fill=(230, 230, 230, 230), width=max(2, int(2 * k)))
            text_img(dr, (x, y_axis + 18 * k), "先頭" if m == 0 else f"-{m}m", int(22 * k), anchor="ma", bold=False)
        # 重なり回避の段組み（前の馬から順に）
        order = np.argsort(-d)
        rows = []
        place = {}
        for i in order:
            gap = lead - d[i]
            x = x1 - min(gap, self.span) / self.span * (x1 - x0)
            row = 0
            while any(abs(x - px) < 2.2 * self.r for px, prow in rows if prow == row):
                row += 1
            rows.append((x, row))
            place[i] = (x, y_axis - 70 * k - row * (2 * self.r + 14 * k), gap)
        for i in order[::-1]:
            x, y, gap = place[i]
            s = self.sp[(i, bool(meas[i]))]
            im.alpha_composite(s, (int(x - s.width / 2), int(y - s.height / 2)))
            # 直前 0.4 秒以内にハロン棒を通過した馬: 広がる白い輪（＝その瞬間に通過時刻が記録されている）
            past = self.T[i][self.T[i] <= t]
            if len(past) and t - past[-1] <= 0.4:
                q = (t - past[-1]) / 0.4
                rr = self.r * (1.25 + 0.9 * q)
                dr.ellipse((x - rr, y - rr, x + rr, y + rr), outline=(255, 255, 255, int(255 * (1 - q))), width=max(2, int(4 * k)))
            if gap > self.span:
                text_img(dr, (x, y + self.r + 2 * k), f"+{gap - self.span:.0f}m", int(18 * k), (255, 220, 120, 255), anchor="ma", bold=False)
        self.stats["frames"] += 1
        self.stats["measured"] += int(meas.sum())
        self.stats["estimated"] += int((~meas).sum())
        # 追い抜き（区間単位の事実）: 両馬が区間終わりの棒を通過してから 4 秒表示
        msgs = []
        for kseg, i, j in self.flips:
            t_known = max(self.T[i, kseg + 1], self.T[j, kseg + 1])
            if t_known <= t <= t_known + 4.0:
                a = self.dist - self.P[kseg]
                b = self.dist - self.P[kseg + 1]
                msgs.append(f"残り{a:.0f}→{b:.0f}m の区間で {self.nums[i]}番が {self.nums[j]}番の前へ")
        for q, mtxt in enumerate(msgs[:3]):
            text_img(dr, (60 * k, (170 + 44 * q) * k), mtxt, int(30 * k), (255, 235, 150, 255))
        if msgs:
            text_img(dr, (60 * k, (170 + 44 * min(3, len(msgs))) * k), "（区間内のどの時点かはデータにありません）", int(20 * k), (255, 235, 150, 220), bold=False)
        # 凡例・注記
        yl = H - 120 * k
        im.alpha_composite(self.sp[(0, True)].resize((int(40 * k), int(40 * k))), (int(60 * k), int(yl - 4 * k)))
        text_img(dr, (110 * k, yl), "実測（ハロン棒の通過時点。直後に白い輪）", int(24 * k), bold=False)
        im.alpha_composite(self.sp[(0, False)].resize((int(40 * k), int(40 * k))), (int(620 * k), int(yl - 4 * k)))
        text_img(dr, (670 * k, yl), "推定（棒と棒の間を補間した位置）", int(24 * k), bold=False)
        text_img(dr, (60 * k, yl + 46 * k), "縦の段は重なりを避けるための配置です。内外の位置は表していません（データなし）。", int(22 * k), (190, 225, 255, 255), bold=False)
        if self.race.get("credit"):
            text_img(dr, (W - 60 * k, yl + 46 * k), self.race["credit"], int(20 * k), (220, 220, 220, 255), anchor="ra", bold=False)
        return im

    def render(self, outdir, formats=("mp4", "webm", "mov_prores"), bg=(24, 40, 30), t_from=0.0, t_to=None,
               progress=None, basename="replay"):
        os.makedirs(outdir, exist_ok=True)
        W, H, fps = self.W, self.H, self.fps
        t_to = self.end if t_to is None else min(t_to, self.end)
        n_frames = int((t_to - t_from) * fps)
        base = ["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W}x{H}", "-r", str(fps), "-i", "-"]
        enc = {
            "webm": (["-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "4M", "-deadline", "good", "-cpu-used", "5",
                      "-row-mt", "1", "-auto-alt-ref", "0"], f"{basename}_alpha.webm"),
            "mov_prores": (["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-alpha_bits", "16",
                            "-vendor", "apl0"], f"{basename}_alpha_prores4444.mov"),
            "mov_animation": (["-c:v", "qtrle", "-pix_fmt", "argb"], f"{basename}_alpha_animation.mov"),
        }
        procs, files = {}, {}
        for fmt in formats:
            if fmt in enc:
                args, name = enc[fmt]
                procs[fmt] = subprocess.Popen(base + args + [os.path.join(outdir, name)], stdin=subprocess.PIPE)
                files[fmt] = name
        for fmt, name, color in (("mp4", f"{basename}.mp4", bg), ("greenback_mp4", f"{basename}_greenback.mp4", (0, 177, 64))):
            if fmt in formats:
                procs[fmt] = subprocess.Popen(base[:7] + ["rgb24"] + base[8:] + ["-c:v", "libx264", "-preset", "medium", "-crf", "18",
                                                                                 "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                                                                                 os.path.join(outdir, name)], stdin=subprocess.PIPE)
                procs[fmt].bgcol = np.array(color, np.float32)
                files[fmt] = name
        png_dir = None
        if "png_zip" in formats:
            png_dir = os.path.join(outdir, f"{basename}_png")
            os.makedirs(png_dir, exist_ok=True)
        preview_t = None
        for q in range(n_frames):
            t = t_from + q / fps
            im = self.frame(t)
            arr = np.asarray(im)
            for fmt, p in procs.items():
                if fmt in ("mp4", "greenback_mp4"):
                    a = arr[..., 3:4].astype(np.float32) / 255
                    comp = arr[..., :3] * a + p.bgcol * (1 - a)
                    p.stdin.write(comp.astype(np.uint8).tobytes())
                else:
                    p.stdin.write(arr.tobytes())
            if png_dir:
                im.save(os.path.join(png_dir, f"{q:05d}.png"), compress_level=3)
            lead_togo = self.dist - max(float(fn(t)) for fn in self.funcs)
            if preview_t is None and lead_togo <= 400:
                preview_t = t
                bgim = Image.new("RGBA", im.size, tuple(int(c) for c in bg) + (255,))
                bgim.alpha_composite(im)
                bgim.convert("RGB").save(os.path.join(outdir, f"{basename}_preview.png"))
            if progress and q % 15 == 0:
                progress(q / n_frames)
        for p in procs.values():
            p.stdin.close()
            p.wait()
        if png_dir:
            zname = f"{basename}_alpha_png.zip"
            with zipfile.ZipFile(os.path.join(outdir, zname), "w", zipfile.ZIP_STORED) as z:
                for fn in sorted(os.listdir(png_dir)):
                    z.write(os.path.join(png_dir, fn), f"{basename}_png/{fn}")
            shutil.rmtree(png_dir)
            files["png_zip"] = zname
        if progress:
            progress(1.0)
        return files


def check_file(path):
    """ffprobe と実デコードで形式・透過を確認。"""
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
                                     capture_output=True, text=True).stdout or "{}")
    if not info.get("streams"):
        return {"error": "読めません"}
    st = info["streams"][0]
    dec = ["-c:v", "libvpx-vp9"] if path.endswith(".webm") else []
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", *dec, "-ss", "3", "-i", path, "-frames:v", "1", "-f", "rawvideo",
                          "-pix_fmt", "rgba", "-"], capture_output=True).stdout
    a = np.frombuffer(raw, np.uint8).reshape(-1, 4)[:, 3] if raw else np.array([255])
    return dict(codec=st.get("codec_name"), profile=st.get("profile"), pix_fmt=st.get("pix_fmt"),
                alpha_mode=st.get("tags", {}).get("alpha_mode"), w=st.get("width"), h=st.get("height"),
                fps=st.get("r_frame_rate"), duration_s=round(float(info["format"]["duration"]), 2),
                size_MB=round(int(info["format"]["size"]) / 1e6, 1),
                transparent_px_pct=round(100 * float((a < 10).mean()), 1),
                partial_alpha_px_pct=round(100 * float(((a >= 10) & (a < 245)).mean()), 2))


def sample_race(seed=2024, dist=2400, n=18, title="合成データ（検証用）GⅠ 想定 2400m"):
    """自作の合成データ（実在のレースではない）を、JRA の PDF と同じ粒度で作る。"""
    t, trav, fin = LR.simulate(seed, dist, n)
    f = LR.make_facts(t, trav, dist, noise_s=0.05, seed=seed)
    names = ["サンプル" + chr(0x30A2 + 2 * i) for i in range(n)]  # 架空の馬名
    horses = [dict(num=i + 1, name=names[i], laps=[float(x) for x in f["laps"][i]], diffs=[float(x) for x in f["diff"][i]]) for i in range(n)]
    return dict(title=title, venue="合成コース", surface="芝", distance=dist, credit="データ: 自作の合成データ（実在のレースではありません）",
                horses=horses), (t, trav)


def race_to_text(race):
    P = LR.poles(race["distance"])
    head = "馬番,馬名," + ",".join(f"{race['distance'] - p + 200 if k else race['distance']:.0f}-{race['distance'] - p:.0f}" for k, p in enumerate(P))
    laps = "\n".join([head] + [f"{h['num']},{h['name']}," + ",".join(f"{x:.1f}" for x in h["laps"]) for h in race["horses"]])
    diffs = "\n".join(["馬番," + ",".join(f"残り{race['distance'] - p:.0f}m" for p in P)] +
                      [f"{h['num']}," + ",".join(f"{x:.1f}" for x in h["diffs"]) for h in race["horses"] if "diffs" in h])
    return laps, diffs


if __name__ == "__main__":
    # 使い方: python lap_render.py [出力フォルダ]  … 合成サンプルを全形式で書き出し、形式と透過を検証する
    race, _ = sample_race()
    R = Renderer(race)
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "out", "lap_render")
    files = R.render(out, formats=FORMATS)
    chk = {v: check_file(os.path.join(out, v)) for k, v in files.items() if k != "png_zip"}
    with zipfile.ZipFile(os.path.join(out, files["png_zip"])) as z:
        names = z.namelist()
        im = Image.open(z.open(names[len(names) // 2]))
        a = np.asarray(im)[..., 3]
        chk[files["png_zip"]] = dict(frames=len(names), mode=im.mode, size=im.size, transparent_px_pct=round(100 * float((a < 10).mean()), 1))
    res = dict(stats=R.stats, end_s=R.end, files=chk)
    json.dump(res, open(os.path.join(out, "check.json"), "w"), ensure_ascii=False, indent=1)
    print(json.dumps(res, ensure_ascii=False, indent=1))
