"""レース展開アニメーションの描画（独自グラフィック。JRA の映像・音声・画像・ロゴは使わない）。

表示の約束（推定と事実の区別）
- アイコンの位置はすべて推定。公式記録に基づく時点（各馬のゴール、上がり3F の起点＝残り600m、
  先頭のハロン通過）だけ、アイコンの周りに白い輪を出す。
- 横（Shorts は縦）の軸は「先頭からの差（m）」。段の重なり回避は配置のためだけで、内外の位置ではない（常に明記）。
- 前後の入れ替わりの文字表示は、公式の順位（コーナー通過順・着順）で確認できる区間単位の事実だけ。
- 走破タイム・ラップなど元データの数値は画面に出さない（JV-Data の再配布を避けるため）。
- 出典表記は必ず入れる（外せない）。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .. import config
from ..model.reconstruct import Reconstruction

WAKU_RGB = {1: (255, 255, 255), 2: (30, 30, 30), 3: (220, 40, 40), 4: (30, 90, 220),
            5: (240, 220, 40), 6: (40, 160, 60), 7: (250, 140, 30), 8: (250, 150, 190)}
CREDIT = "出典：レース展開アニメーター（JRA-VAN Data Lab. のデータをもとに推定）"
NOTE_POS = "位置は公式記録からの推定です。白い輪は公式記録の時点（ゴール・残り600m・先頭のハロン通過）。"
NOTE_ROWS = "段の上下は重なりを避けるための配置で、内外の位置ではありません。"

_FONT_CANDIDATES = {
    True: ["fonts/NotoSansCJKjp-Bold.otf", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", "C:/Windows/Fonts/YuGothB.ttc", "C:/Windows/Fonts/meiryob.ttc"],
    False: ["fonts/NotoSansCJKjp-Regular.otf", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "C:/Windows/Fonts/YuGothM.ttc", "C:/Windows/Fonts/meiryo.ttc"],
}
_font_cache = {}


def font(size: int, bold: bool = True):
    key = (size, bold)
    if key not in _font_cache:
        for c in _FONT_CANDIDATES[bold]:
            p = config.resource_path(c) if not c.startswith(("/", "C:")) else c
            try:
                _font_cache[key] = ImageFont.truetype(str(p), size, index=0)
                break
            except OSError:
                continue
        else:
            _font_cache[key] = ImageFont.load_default()
    return _font_cache[key]


def text(draw, xy, s, size, fill=(255, 255, 255, 255), anchor="la", bold=True, shadow=True):
    x, y = xy
    f = font(int(size), bold)
    if shadow:
        draw.text((x + 2, y + 2), s, font=f, fill=(0, 0, 0, 170), anchor=anchor)
    draw.text((x, y), s, font=f, fill=fill, anchor=anchor)


def sprite(num, waku, r, highlight=False, dim=False):
    s = int(r * 2 + 16)
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    c = WAKU_RGB.get(waku, (200, 200, 200))
    a = 110 if dim else 235
    o = 8
    d.ellipse((o, o, s - o, s - o), fill=c + (a,))
    if highlight:
        d.ellipse((2, 2, s - 3, s - 3), outline=(255, 205, 60, 255), width=max(4, int(r * 0.18)))
    else:
        for k in range(0, 360, 30):  # 点線の縁 = 推定位置
            d.arc((4, 4, s - 5, s - 5), k, k + 15, fill=(255, 255, 255, 120 if dim else 220), width=3)
    tc = (0, 0, 0, 255) if waku in (1, 5, 8) else (255, 255, 255, 255)
    d.text((s / 2, s / 2), str(num), font=font(int(r * 1.05)), fill=tc if not dim else tc[:3] + (170,), anchor="mm")
    return im


@dataclass
class RenderOptions:
    layout: str = "landscape"          # landscape（1920x1080）/ shorts（1080x1920）
    width: int = 1920
    height: int = 1080
    fps: int = 30
    highlight: list = field(default_factory=list)
    dim_others: bool = True
    show_names: str = "highlight"      # highlight / all / none
    edition: str = "free"              # free（無料版）/ pro
    span_m: float | None = None
    title: str | None = None
    view: str = "course"               # course（コース図）/ line（従来の直線表示）

    @staticmethod
    def for_layout(layout: str, edition: str = "free", **kw):
        if layout == "shorts":
            w, h = (1080, 1920) if edition == "pro" else (720, 1280)
        else:
            w, h = (1920, 1080) if edition == "pro" else (1280, 720)
        return RenderOptions(layout=layout, width=w, height=h, edition=edition, **kw)


class Renderer:
    def __init__(self, rec: Reconstruction, opts: RenderOptions):
        self.rec, self.o = rec, opts
        self.f = rec.facts
        self.W, self.H = opts.width, opts.height
        self.portrait = opts.layout == "shorts"
        self.k = (self.W / 1080) if self.portrait else (self.W / 1920)
        self.nums = rec.nums
        hs = {h.umaban: h for h in self.f.horses}
        self.names = [hs[u].name for u in self.nums]
        self.waku = [hs[u].wakuban or 8 for u in self.nums]
        self.hl = set(opts.highlight)
        self.end = rec.end_time + 2.0
        r = int((30 if self.portrait else 26) * self.k)
        self.r = r
        dim_any = bool(self.hl) and opts.dim_others
        self.sp = {}
        for i, u in enumerate(self.nums):
            hl = u in self.hl
            rr = int(r * 1.25) if hl else r
            self.sp[i] = sprite(u, self.waku[i], rr, highlight=hl, dim=dim_any and not hl)
        # 先頭からの差の表示幅
        if opts.span_m:
            self.span = opts.span_m
        else:
            ts = np.arange(0, rec.end_time, 0.5)
            gaps = [self._gaps(t).max() for t in ts]
            self.span = float(np.clip(np.percentile(gaps, 90) * 1.15, 25, 120))
        ev = rec.measured_events
        self.ev_horse = [(e.t, e.umaban) for e in ev if e.umaban is not None]
        self.ev_pole = [(e.t, e.d) for e in ev if e.kind == "leader_pole"]
        self.tickers = self._pick_tickers()
        self.stats = dict(frames=0)

    # ---------------------------------------------------------------- データ
    def _positions(self, t):
        return np.minimum(self.rec.positions(max(0.0, t)), self.f.distance + 30)

    def _gaps(self, t):
        d = self._positions(t)
        return np.clip(d.max() - d, 0, None)

    def _pick_tickers(self):
        facts = self.rec.segment_facts
        if self.hl:
            facts = [s for s in facts if s.ahead in self.hl or s.behind in self.hl]
        else:
            top = {h.umaban for h in self.f.horses if h.finish_pos and h.finish_pos <= 3}
            facts = [s for s in facts if s.ahead in top]
        # 同じ区間で多すぎる場合は前の方の馬（着順）を優先して 3 件まで
        out, by_seg = [], {}
        for s in facts:
            by_seg.setdefault((s.a_label, s.b_label), []).append(s)
        fp = {h.umaban: (h.finish_pos or 99) for h in self.f.horses}
        for seg, lst in by_seg.items():
            lst.sort(key=lambda s: (fp.get(s.ahead, 99), fp.get(s.behind, 99)))
            out += lst[:3]
        return out

    # ---------------------------------------------------------------- 描画
    def frame(self, t: float) -> Image.Image:
        W, H, k = self.W, self.H, self.k
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dr = ImageDraw.Draw(im)
        f = self.f
        d = self._positions(t)
        lead = float(d.max())
        title = self.o.title or f.title
        sub = f"{f.date.replace('-', '/')}  {f.course.describe() if f.course else f.venue} {f.distance}m"
        hs = 44 if not self.portrait else 52
        text(dr, (50 * k, 36 * k), title, hs * k)
        text(dr, (50 * k, (36 + hs + 14) * k), sub, 26 * k, bold=False)
        togo = max(0.0, f.distance - lead)
        rx = W - 50 * k
        ry = 36 * k if not self.portrait else (36 + hs + 60) * k
        anchor = "ra" if not self.portrait else "la"
        if self.portrait:
            rx = 50 * k
        text(dr, (rx, ry), f"残り {togo:4.0f}m（推定）" if togo > 0 else "ゴール", 40 * k, anchor=anchor)
        # 先頭のハロン通過（公式ハロンタイムの時点）
        recent = [(tp, dp) for tp, dp in self.ev_pole if 0 <= t - tp <= 1.2]
        if recent:
            dp = recent[-1][1]
            msg = f"先頭が残り {f.distance - dp:.0f}m を通過（公式ハロンタイム）" if dp < f.distance else "先頭がゴール（公式）"
            text(dr, (rx, ry + 54 * k), msg, 24 * k, (180, 230, 255, 255), anchor=anchor, bold=False)
        self._progress_bar(dr, lead)
        place = self._place(d)
        # 公式記録の時点の輪
        rings = {}
        for te, u in self.ev_horse:
            if 0 <= t - te <= 0.5:
                rings[u] = (t - te) / 0.5
        lead_i = int(np.argmax(d))
        if recent and 0 <= t - recent[-1][0] <= 0.5:
            rings.setdefault(self.nums[lead_i], (t - recent[-1][0]) / 0.5)
        order = np.argsort(-d)
        labels = []
        for i in order[::-1]:
            x, y, gap = place[i]
            s = self.sp[i]
            im.alpha_composite(s, (int(x - s.width / 2), int(y - s.height / 2)))
            u = self.nums[i]
            if u in rings:
                q = rings[u]
                rr = s.width / 2 * (1.0 + 0.6 * q)
                dr.ellipse((x - rr, y - rr, x + rr, y + rr), outline=(255, 255, 255, int(255 * (1 - q))), width=max(3, int(5 * k)))
            show = self.o.show_names == "all" or (self.o.show_names == "highlight" and u in self.hl)
            if show:
                labels.append((i, x, y, s))
            if gap > self.span:
                lab = f"+{gap - self.span:.0f}m"
                if self.portrait:
                    text(dr, (x - s.width / 2 - 4 * k, y), lab, 18 * k, (255, 220, 120, 255), anchor="rm", bold=False)
                else:
                    text(dr, (x, y + s.height / 2 + 2 * k), lab, 18 * k, (255, 220, 120, 255), anchor="ma", bold=False)
        self._labels(im, labels, place)
        self._tickers(dr, t)
        self._footer(dr, im)
        self.stats["frames"] += 1
        return im

    def _labels(self, im, labels, place):
        """馬名は最後に描き、背景の板を付ける。ほかの馬のアイコンやラベルと重ならない位置を順に探す。"""
        k = self.k
        dr = ImageDraw.Draw(im)
        size = (26 if self.portrait else 24) * k
        fnt = font(int(size))
        rr = self.r * 1.25
        icons = {i: (x - rr, y - rr, x + rr, y + rr) for i, (x, y, _) in place.items()}
        boxes = []

        def hit(box, own):
            return any(box[0] < b[2] and b[0] < box[2] and box[1] < b[3] and b[1] < box[3]
                       for j, b in list(icons.items()) if j != own) or \
                any(box[0] < b[2] and b[0] < box[2] and box[1] < b[3] and b[1] < box[3] for b in boxes)

        for i, x, y, s in labels:
            nm = self.names[i]
            pad = 6 * k
            w, h = dr.textlength(nm, font=fnt) + 2 * pad, size * 1.25
            half = s.width / 2 + 8 * k
            if self.portrait:
                cands = [(x + half, y - h / 2), (x - half - w, y - h / 2)]
                for st in range(1, 6):
                    cands += [(x + half, y - h / 2 + sg * st * (h + 4 * k)) for sg in (-1, 1)]
            else:
                cands = [(x - w / 2, y - half - h), (x - w / 2, y + half), (x + half, y - h / 2), (x - half - w, y - h / 2)]
                for st in range(1, 6):
                    cands += [(x - w / 2, y - half - h - st * (h + 4 * k)), (x - w / 2, y + half + st * (h + 4 * k))]
            box = None
            for bx, by in cands:
                c = (bx, by, bx + w, by + h)
                if c[0] >= 0 and c[2] <= self.W and not hit(c, i):
                    box = c
                    break
            box = box or (cands[0][0], cands[0][1], cands[0][0] + w, cands[0][1] + h)
            boxes.append(box)
            # ラベルと馬を細い線でつなぐ（離れた位置に置いたとき用）
            cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            if abs(cx - x) > w / 2 + half or abs(cy - y) > h + half:
                dr.line((x, y, cx, cy), fill=(255, 210, 80, 200), width=max(1, int(2 * k)))
            dr.rounded_rectangle(box, radius=int(8 * k), fill=(10, 14, 12, 210), outline=(255, 210, 80, 255), width=max(1, int(2 * k)))
            text(dr, (cx, cy), nm, size, (255, 230, 150, 255), anchor="mm", shadow=False)

    def _axis_geom(self):
        k = self.k
        if self.portrait:
            # 縦軸: 上が先頭、下へ行くほど後ろ
            return dict(a0=360 * k, a1=self.H - 330 * k, cross0=150 * k, cross_step=(2.5 * self.r + 8 * k))
        return dict(a0=self.W - 150 * k, a1=150 * k, cross0=740 * k, cross_step=-(2.5 * self.r + 8 * k))

    def _place(self, d):
        g = self._axis_geom()
        k = self.k
        lead = d.max()
        order = np.argsort(-d)
        taken, place = [], {}
        for i in order:
            gap = float(lead - d[i])
            a = g["a0"] + min(gap, self.span) / self.span * (g["a1"] - g["a0"])
            ri = self.sp[i].width / 2
            row = 0
            while any(abs(a - pa) < 1.08 * (ri + pr_) and pr == row for pa, pr, pr_ in taken):
                row += 1
            taken.append((a, row, ri))
            c = g["cross0"] + (row + 0.5) * g["cross_step"] + (0 if self.portrait else -40 * k)
            place[i] = (c, a, gap) if self.portrait else (a, c, gap)
        return place

    def _progress_bar(self, dr, lead):
        """距離の進み具合（0→ゴール）と「先頭からの差」の目盛り。最後の直線（公表値）を色分けする。
        コーナー位置は推定値のため表示しない。"""
        f, k, W = self.f, self.k, self.W
        if self.portrait:
            x0, x1, y = 50 * k, W - 50 * k, 300 * k
        else:
            x0, x1, y = 50 * k, W - 50 * k, 190 * k
        dr.rounded_rectangle((x0, y, x1, y + 12 * k), radius=6 * k, fill=(255, 255, 255, 60))
        if f.course and f.course.straight and not f.course.straight_course:
            xs = x0 + (1 - f.course.straight / f.distance) * (x1 - x0)
            dr.rounded_rectangle((xs, y, x1, y + 12 * k), radius=6 * k, fill=(120, 200, 255, 90))
            text(dr, (x1, y + 18 * k), f"最後の直線 {f.course.straight:.0f}m（JRA 公表値）", 18 * k, (190, 225, 255, 255), anchor="ra", bold=False)
        xp = x0 + min(1.0, lead / f.distance) * (x1 - x0)
        dr.rounded_rectangle((x0, y, max(x0 + 12 * k, xp), y + 12 * k), radius=6 * k, fill=(255, 255, 255, 200))
        # 軸
        g = self._axis_geom()
        step = 5 if self.span <= 40 else 10 if self.span <= 90 else 20
        if self.portrait:
            ax = 110 * k
            dr.line((ax, g["a0"], ax, g["a1"]), fill=(230, 230, 230, 230), width=max(2, int(3 * k)))
            for m in range(0, int(self.span) + 1, step):
                yy = g["a0"] + m / self.span * (g["a1"] - g["a0"])
                dr.line((ax - 10 * k, yy, ax + 10 * k, yy), fill=(230, 230, 230, 230), width=max(2, int(2 * k)))
                text(dr, (ax - 16 * k, yy), "先頭" if m == 0 else f"-{m}m", 20 * k, anchor="rm", bold=False)
        else:
            ay = 790 * k
            dr.line((g["a1"], ay, g["a0"], ay), fill=(230, 230, 230, 230), width=max(2, int(3 * k)))
            for m in range(0, int(self.span) + 1, step):
                xx = g["a0"] + m / self.span * (g["a1"] - g["a0"])
                dr.line((xx, ay - 10 * k, xx, ay + 10 * k), fill=(230, 230, 230, 230), width=max(2, int(2 * k)))
                text(dr, (xx, ay + 16 * k), "先頭" if m == 0 else f"-{m}m", 20 * k, anchor="ma", bold=False)

    def _tickers(self, dr, t):
        k = self.k
        msgs = [s for s in self.tickers if s.t_show <= t <= s.t_show + 4.0][:2]
        if not msgs:
            return
        x = 50 * k
        y0 = (240 if not self.portrait else 1520) * k
        for q, s in enumerate(msgs):
            text(dr, (x, y0 + q * 42 * k), f"{s.a_label}→{s.b_label}の間に {s.ahead}番が {s.behind}番の前へ", 28 * k, (255, 235, 150, 255))
        text(dr, (x, y0 + len(msgs) * 42 * k), "（公式の通過順・着順から。区間内のどの時点かは不明）", 18 * k, (255, 235, 150, 220), bold=False)

    def _footer(self, dr, im):
        k, W, H = self.k, self.W, self.H
        if self.portrait:
            y = H - 230 * k
            text(dr, (50 * k, y), NOTE_POS[:NOTE_POS.index('。') + 1], 20 * k, (200, 225, 255, 255), bold=False)
            text(dr, (50 * k, y + 30 * k), NOTE_POS[NOTE_POS.index('。') + 1:], 20 * k, (200, 225, 255, 255), bold=False)
            text(dr, (50 * k, y + 60 * k), NOTE_ROWS, 20 * k, (200, 225, 255, 255), bold=False)
            text(dr, (50 * k, y + 110 * k), CREDIT, 19 * k, (235, 235, 235, 255), bold=False)
        else:
            y = H - 110 * k
            text(dr, (50 * k, y), NOTE_POS, 20 * k, (200, 225, 255, 255), bold=False)
            text(dr, (50 * k, y + 30 * k), NOTE_ROWS, 20 * k, (200, 225, 255, 255), bold=False)
            text(dr, (W - 50 * k, y + 64 * k), CREDIT, 19 * k, (235, 235, 235, 255), anchor="ra", bold=False)
        if self.o.edition != "pro":
            text(dr, (W - 30 * k, 30 * k if self.portrait else 130 * k), "無料版", 30 * k, (255, 255, 255, 150),
                 anchor="ra", bold=True)


def make_renderer(rec, opts: RenderOptions):
    """表示方式に応じた描画器。コース図を作れない場合（コース情報がないなど）は従来の直線表示にする。"""
    if opts.view == "course":
        from .course_view import CourseRenderer  # noqa: PLC0415
        try:
            return CourseRenderer(rec, opts)
        except (NotImplementedError, ValueError, KeyError):
            pass
    return Renderer(rec, opts)
