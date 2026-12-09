"""真上から見たコース図の上で各馬を動かす描画（コースビュー）。

- 位置推定（reconstruct）は従来のまま。推定した「走った距離」を、コース形状（rrs.course.geometry）の
  距離測定線に沿った座標へ変換して描く。ゴール線上で残り 0m なので、走破距離とゴールが一致する。
- 横方向（内外）の位置は公式記録にないため、重なりを避ける「表示用の配置」で決める（画面に明記）。
- カメラは馬群を追い、馬群の広がりに合わせて拡大率を変える。全体図（ミニマップ）を常に表示する。
- 冒頭にコース全体を見せ、スタート地点へ寄る（約 3 秒）。
"""
from __future__ import annotations

import math

import cv2
import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import gaussian_filter1d, maximum_filter1d

from ..course.geometry import course_map
from .renderer import CREDIT, Renderer, font, sprite, text

TURF = (58, 128, 62)
TURF_CLOSED = (48, 104, 52)        # 仮柵で閉じている内側（A〜現在のコース区分の間）
DIRT = (150, 112, 74)
INFIELD = (34, 62, 40)
RAIL = (245, 245, 245)
NOTE_LANE = "横の位置（内外）は重なりを避けるための表示用の配置で、実際の位置ではありません。"
NOTE_POS2 = "位置は公式記録からの推定です。白い輪は公式記録の時点（ゴール・残り600m・先頭のハロン通過）。"
NOTE_MAP = "コース図は JRA 公表の数値（一周距離・直線距離・幅員）から作成した模式図です。"
INTRO = 3.0      # 冒頭のコース紹介（秒）
DT = 0.1         # 事前計算の時間刻み


class CourseRenderer(Renderer):
    def __init__(self, rec, opts):
        super().__init__(rec, opts)
        f = self.f
        if not f.course:
            raise ValueError("コース情報がありません")
        self.cm = course_map(f.course.jyo_cd)
        letter = getattr(f.course, "letter", "") or "A"
        self.letter = letter
        loop = getattr(f.course, "loop", "") or ""
        self.loop = loop if (loop in self.cm.turf or loop == "直線") else ""
        self.straight = self.loop == "直線"
        self.first_loop = getattr(f.course, "first_loop", "") or ""
        # 走路（スタート → ゴール → ゴール後）。距離→座標の変換はこの線で行う。
        self.line = self.cm.race_path(f.surface, letter, self.loop, f.distance, self.first_loop)
        # レースの回り（閉じた線。柵・仮柵の描画用）
        self.loop_line = self.cm.line(f.surface, letter, "" if self.straight else self.loop)
        self.loop_nm = self.cm.loop_name("外" if self.straight else self.loop)
        self.track_w = self.cm.width(f.surface, letter, self.loop)
        g = self.line.at_togo(0.0)
        edge = np.min(np.hypot(*(np.concatenate([e.xy for e in self.cm.outer_edges.values()]) - g).T))
        self.stand_off = max(self.track_w + 14.0, float(edge) + 14.0)   # スタンドはいちばん外の柵の外側
        self.t0 = -INTRO
        self.n = len(self.nums)
        k = self.k
        self.icon_px = (40 if self.portrait else 34) * k          # 馬番の円の直径（画面上）
        self.rot = self.portrait                                   # 縦長画面では地図を 90° 回す
        # 表示の枠（地図を描く範囲）
        if self.portrait:
            self.view = (0, 300 * k, self.W, self.H - 300 * k)
        else:
            self.view = (0, 150 * k, self.W, self.H - 120 * k)
        self.r_icon = self.icon_px / 2
        self.sp_c = {}
        dim_any = bool(self.hl) and opts.dim_others
        for i, u in enumerate(self.nums):
            hl = u in self.hl
            self.sp_c[i] = sprite(u, self.waku[i], self.r_icon * (1.15 if hl else 1.0), highlight=hl, dim=dim_any and not hl)
        self._precompute()
        self._geo = self._course_geometry()
        self._mini = None
        self._mini_pos, self._mini_hold = -1, 0
        self._plan = None              # 全体図の位置（並列書き出し用に事前に決める）
        self._hud_static = None
        self._build_minimap()

    # ------------------------------------------------------------ 座標
    def _w2v(self, xy):
        """地図座標 → 回転後の座標（縦長画面では 90° 回す）。"""
        xy = np.asarray(xy, float)
        if self.rot:
            return np.stack([-xy[..., 1], xy[..., 0]], -1)
        return xy

    def _to_screen(self, xy, cam, view=None):
        cx, cy, z = cam
        v = self._w2v(xy)
        vx0, vy0, vx1, vy1 = self.view if view is None else view
        sx = (v[..., 0] - cx) * z + (vx0 + vx1) / 2
        sy = (vy0 + vy1) / 2 - (v[..., 1] - cy) * z
        return np.stack([sx, sy], -1)

    # ------------------------------------------------------------ 事前計算（カメラ・横の配置）
    def _precompute(self):
        f, rec = self.f, self.rec
        ts = np.arange(self.t0, self.end + DT, DT)
        self.ts = ts
        D = np.array([np.minimum(rec.positions(max(0.0, t)), f.distance + 80) for t in ts])   # [T, n]
        self.D = D
        T, n = D.shape
        vx0, vy0, vx1, vy1 = self.view
        Wv, Hv = vx1 - vx0, vy1 - vy0
        w = self.track_w
        # 1) カメラ: 馬群（線上の点）を囲む範囲に合わせる
        C = self.line.at_togo(f.distance - D, w / 2)                # [T, n, 2]（コース幅の中央）
        V = self._w2v(C)
        lead_togo = f.distance - D.max(1)
        look = np.clip(D.max(1) * 0.4, 3.0, 40.0)                    # 先読み距離（発走直後は短く）
        ahead = self._w2v(self.line.at_togo(np.maximum(lead_togo - look, np.minimum(lead_togo, -15.0)), w / 2))
        V = np.concatenate([V, ahead[:, None, :]], axis=1)
        lo, hi = V.min(1), V.max(1)
        pad = w / 2 + 8.0
        bw, bh = hi[:, 0] - lo[:, 0] + 2 * pad, hi[:, 1] - lo[:, 1] + 2 * pad
        z = np.minimum(Wv * 0.82 / bw, Hv * 0.78 / bh)
        avail0 = max(2.0, w - 1.0)
        zmax = self.icon_px * 1.12 * n / avail0   # ゲートで全頭がコース幅に並ぶ拡大率
        zmin = self.icon_px / 7.0
        z = np.clip(z, zmin, zmax)
        cx, cy = (lo[:, 0] + hi[:, 0]) / 2, (lo[:, 1] + hi[:, 1]) / 2
        sig = 1.0 / DT
        lz = gaussian_filter1d(np.log(z), sig, mode="nearest")
        cx = gaussian_filter1d(cx, sig, mode="nearest")
        cy = gaussian_filter1d(cy, sig, mode="nearest")
        # 冒頭: コース全体 → スタート地点へ寄る
        blo, bhi = self.cm.bounds()
        blo = np.minimum(blo, self.line.xy.min(0) - 30)
        bhi = np.maximum(bhi, self.line.xy.max(0) + 30)
        corners = self._w2v(np.array([[blo[0], blo[1]], [bhi[0], bhi[1]], [blo[0], bhi[1]], [bhi[0], blo[1]]]))
        olo, ohi = corners.min(0), corners.max(0)
        zo = min(Wv * 0.92 / (ohi[0] - olo[0]), Hv * 0.92 / (ohi[1] - olo[1]))
        oc = (olo + ohi) / 2
        u = np.clip((ts - (self.t0 + 1.0)) / (INTRO - 1.0), 0, 1)
        u = u * u * (3 - 2 * u)
        # 横に並ぶ頭数に足りる列が取れる拡大率を下限にする（重なり防止）。
        # 拡大率 z のとき 1 列の幅は icon/z m。前後 1 列幅の範囲に並ぶ最大頭数 ≦ コース幅に取れる列数、となる最小の z。
        zg = self.icon_px * 1.13 * n / avail0
        zc = np.geomspace(zmin, zg, 28)
        Ds = np.sort(D, axis=1)
        need = np.full(T, zmin)
        for zi in zc[::-1]:
            lwi = self.icon_px * 1.12 / zi
            cnt = np.array([int(np.max(np.searchsorted(Ds[q], Ds[q] + lwi * 1.05) - np.arange(n))) for q in range(T)])
            ok = cnt <= np.floor(avail0 / lwi + 1e-6)
            need = np.where(ok, zi, need)
        # need は「条件を満たす最小の z」: 大きい方から順に調べて上書きした結果
        env = gaussian_filter1d(maximum_filter1d(np.log(need), int(1.5 / DT)), 0.5 / DT, mode="nearest")
        lz = np.maximum(lz, np.maximum(env, np.log(need)))
        lz = gaussian_filter1d(lz, 0.25 / DT, mode="nearest")
        lz = np.maximum(lz, np.log(need) - 0.02)
        i0 = int(np.searchsorted(ts, 0.0))
        cx0, cy0 = cx[i0], cy[i0]
        lz = np.where(ts < 0, np.log(zo) * (1 - u) + lz[i0] * u, lz)
        cx = np.where(ts < 0, oc[0] * (1 - u) + cx0 * u, cx)
        cy = np.where(ts < 0, oc[1] * (1 - u) + cy0 * u, cy)
        # 2) 横の配置（表示用）: 各馬は内柵へ寄ろうとし、画面上で円が重なる組は横へ押し広げる。
        #    前後（走った距離）は推定値のまま動かさない。横の並び順は保ち、柵の内側に収める。
        #    コース幅に収まりきらず円が重なる時間があれば、その前後だけ拡大率を上げてやり直す（最大 3 回）。
        lat, L = self._lateral(lz, D, ts, w, n, T)
        lz0 = lz.copy()
        live = (ts > 0) & (ts <= self.rec.end_time)
        parked = D >= f.distance + 79.0                               # ゴール後に止まった馬（重なりは数えない）
        for _ in range(3):
            ds = D[:, :, None] - D[:, None, :]
            dl = lat[:, :, None] - lat[:, None, :]
            dist = np.hypot(ds, dl)
            dist[:, np.arange(n), np.arange(n)] = 1e9
            dist[parked[:, :, None] & parked[:, None, :]] = 1e9
            ratio = dist.min(axis=(1, 2)) / L
            bad = live & (ratio < 0.97)
            if not bad.any():
                break
            boost = np.where(bad, np.log(0.99 / np.maximum(ratio, 0.3)), 0.0)
            boost = gaussian_filter1d(maximum_filter1d(boost, int(1.0 / DT)), 0.3 / DT, mode="nearest")
            lz = np.where(live, lz + boost, lz)
            # ただし馬群全体が画面に入る拡大率を超えない（画面外に出すより、わずかな重なりを許す）
            Vf = self._w2v(self.line.at_togo(f.distance - D, lat))
            span = Vf.max(1) - Vf.min(1)
            zfit = np.minimum(Wv / (span[:, 0] + 2.8 * self.r_icon / np.exp(lz)),
                              Hv / (span[:, 1] + 2.8 * self.r_icon / np.exp(lz)))
            zfit = gaussian_filter1d(np.log(np.maximum(zfit, 1e-3)), 0.3 / DT, mode="nearest")
            lz = np.maximum(lz0, np.minimum(lz, zfit))
            lat, L = self._lateral(lz, D, ts, w, n, T)
        # 3) 拡大している間も馬群全体が画面に入るよう、カメラの中心を馬群の範囲に寄せる
        Vf = self._w2v(self.line.at_togo(f.distance - D, lat))      # 各馬の位置（回転後）[T, n, 2]
        lof, hif = Vf.min(1), Vf.max(1)
        zf = np.exp(lz)
        mrg = self.r_icon * 1.4 / zf
        cs = []
        for ax, c, half in ((0, cx, Wv / 2 / zf - mrg), (1, cy, Hv / 2 / zf - mrg)):
            lo_c, hi_c = hif[:, ax] - half, lof[:, ax] + half
            fits = lo_c <= hi_c
            c2 = np.where(fits, np.clip(c, lo_c, hi_c), (lof[:, ax] + hif[:, ax]) / 2)
            c2 = gaussian_filter1d(c2, 0.3 / DT, mode="nearest")
            c2 = np.where(fits, np.clip(c2, lo_c, hi_c), c2)
            c2 = gaussian_filter1d(c2, 0.08 / DT, mode="nearest")
            cs.append(np.where(ts >= 0, c2, c))
        cx, cy = cs
        cx = np.where(ts < 0, oc[0] * (1 - u) + cx[i0] * u, cx)
        cy = np.where(ts < 0, oc[1] * (1 - u) + cy[i0] * u, cy)
        self.cam = np.stack([cx, cy, np.exp(lz)], 1)
        self.lat = lat

    def _lateral(self, lz, D, ts, w, n, T):
        zc = np.exp(lz)
        L = self.icon_px * 1.12 / zc                                  # 円が重ならない中心間の距離（m）
        gate_rank = np.argsort(np.argsort(self.nums))                # 馬番順（1 番が内）
        if self.straight:                                            # 直線コースは外（スタンド側）の柵へ寄る
            gate_rank = n - 1 - gate_rank
        lat = np.zeros((T, n))
        y = None
        pull = 2.0 * DT                                              # 内へ寄る速さ（m/刻み）
        for q in range(T):
            Lq = L[q]
            lo_y, hi_y = 0.6 + Lq / 2, max(0.6 + Lq / 2, w - 0.6 - Lq / 2)
            if ts[q] <= 0.0 or y is None:
                step = min(Lq, (hi_y - lo_y) / max(1, n - 1)) if n > 1 else 0
                y = lo_y + gate_rank * step
                lat[q] = y
                continue
            y = np.clip(y - pull, lo_y, hi_y)
            ds = D[q][:, None] - D[q][None, :]
            needm = np.sqrt(np.maximum(Lq * Lq - ds * ds, 0.0))      # 必要な横の間隔
            for _ in range(14):
                dy = y[:, None] - y[None, :]
                sg = np.sign(dy)
                sg[sg == 0] = np.sign(gate_rank[:, None] - gate_rank[None, :])[sg == 0]
                ov = needm - np.abs(dy)
                np.fill_diagonal(ov, 0.0)
                ov = np.maximum(ov, 0.0)
                if ov.max() < 0.01:
                    break
                y = y + 0.5 * np.sum(sg * ov, axis=1) * 0.9
                y = np.clip(y, lo_y, hi_y)
            else:
                # 押し広げで解けなかったとき（柵際で詰まったとき）: 内から順に、重なる相手の外側へずらす
                order = np.lexsort((gate_rank, y))
                for idx in range(1, n):
                    i = order[idx]
                    prev = order[:idx]
                    y[i] = max(y[i], float(np.max(y[prev] + needm[i, prev])))
                y = np.minimum(y, hi_y)
            lat[q] = y
        if self.straight:
            lat = w - lat
        sm = gaussian_filter1d(lat, 0.12 / DT, axis=0, mode="nearest")
        sm[ts <= 0] = lat[ts <= 0]
        return sm, L

    def _interp(self, arr, t):
        q = (t - self.t0) / DT
        i = int(np.clip(math.floor(q), 0, len(self.ts) - 2))
        a = float(np.clip(q - i, 0, 1))
        return arr[i] * (1 - a) + arr[i + 1] * a

    # ------------------------------------------------------------ 描画
    def _course_geometry(self):
        """描画に使う線（毎フレーム同じなので最初に 1 回だけ作る）。"""
        cm, f = self.cm, self.f
        g = {}
        g["inner"] = {nm: cm.turf[nm]["A"].offset(-1.5).xy for nm in cm.loops}
        g["outer"] = {nm: cm.outer_edges[nm].xy for nm in cm.loops}
        g["closed"] = None
        if f.surface != "ダ" and not self.straight and self.letter != "A":      # 仮柵で閉じている内側
            g["closed"] = self.loop_line.offset(-0.3).xy
        dl = cm.dirt_line
        g["dirt"] = (dl.offset(cm.dirt_width).xy, dl.offset(-0.5).xy)
        path, info, w = self.line, self.line.info, self.track_w
        ext = None
        if info.get("kind") == "pocket":
            ext = (0.0, f.distance - info["join_togo"] + 4.0)
        elif info.get("kind") == "straight":
            ext = (0.0, path.length)
        g["ext"] = None if ext is None else path.band(-0.6, w + 1.0, ext[0], ext[1])
        rails = []
        if self.straight:
            rails = [(path.offset(-0.6).xy, False), (path.offset(w + 1.0).xy, False)]
        elif f.surface != "ダ":
            rails = [(cm.outer_edges[self.loop_nm].xy, True), (self.loop_line.offset(-0.6).xy, True)]
        else:
            rails = [(g["dirt"][1], True), (g["dirt"][0], True)]
        if ext is not None and not self.straight:
            ss = np.arange(ext[0], ext[1], 1.0)
            for lat in (-0.6, w + 1.0):
                rails.append((path.at_togo(f.distance - ss, lat * np.ones_like(ss)), False))
        g["rails"] = rails
        return g

    def _draw_course(self, cam, img, rails=True, infield_a=230, view=None):
        """コース図（cv2 で塗る）。芝の各回り → ダート → ポケット・直線コース → 柵。"""
        cm, z, f, g = self.cm, cam[2], self.f, self._geo
        S = 16  # cv2 の小数点以下（shift=4）

        def poly(xy):
            return (self._to_screen(xy, cam, view) * S).astype(np.int32)

        def fill(contours, col):
            cv2.fillPoly(img, [poly(c) for c in contours], col, cv2.LINE_AA, 4)

        for nm in cm.loops:                                         # 内側（内馬場）
            fill([g["inner"][nm]], INFIELD + (infield_a,))
        for nm in cm.loops:                                         # 芝の帯
            fill([g["outer"][nm], g["inner"][nm]], TURF + (255,))
        if g["closed"] is not None:
            fill([g["closed"], g["inner"][self.loop_nm]], TURF_CLOSED + (255,))
        fill(list(g["dirt"]), DIRT + (255,))
        if g["ext"] is not None:
            fill([g["ext"]], (DIRT if f.surface == "ダ" else TURF) + (255,))
        if rails:
            th = max(1, int(round(min(4.0, 0.35 * z))))
            for xy, closed in g["rails"]:
                cv2.polylines(img, [poly(xy)], closed, RAIL + (255,), th, cv2.LINE_AA, 4)
        return img

    def _course_marks(self, dr, cam, D):
        """ゴール・スタート・ハロン棒・スタンド（模式）。"""
        k, f, race, z = self.k, self.f, self.line, cam[2]
        w = self.track_w

        def across(togo, a=-0.5, b=None):
            b = w + 1 if b is None else b
            p0 = race.at_togo(togo, a)
            p1 = race.at_togo(togo, b)
            return self._to_screen(np.array([p0, p1]), cam)

        # スタンド（正面直線の外側。模式）
        g_s = race.goal_s
        so = self.stand_off
        st = race.band(so, so + 46, g_s - 330, g_s + 70)
        pts = self._to_screen(st, cam)
        dr.polygon([tuple(p) for p in pts], fill=(70, 74, 80, 220))
        c = self._to_screen(race.at_togo(150, so + 23), cam)
        text(dr, tuple(c), "スタンド", 22 * k, (230, 230, 230, 230), anchor="mm", bold=False)
        # ハロン棒（残り距離）
        lead_t = f.distance - float(D.max())
        last_t = f.distance - float(D.min())
        for togo in range(200, int(f.distance), 200):
            if not (lead_t - 700 <= togo <= last_t + 150):   # 周回で同じ場所に重なる棒は、今走っている周回のものだけ
                continue
            a = across(togo, -2.5, -0.5)
            dr.line([tuple(a[0]), tuple(a[1])], fill=(255, 80, 80, 255), width=max(2, int(4 * k)))
            p = self._to_screen(race.at_togo(togo, -6.5), cam)
            if z > 2.0:
                text(dr, tuple(p), f"残り{togo}", 18 * k, (255, 255, 255, 220), anchor="mm", bold=False)
        # ゴール線
        g = across(0)
        dr.line([tuple(g[0]), tuple(g[1])], fill=(255, 60, 60, 255), width=max(3, int(5 * k)))
        p = self._to_screen(race.at_togo(0, w + 7), cam)
        text(dr, tuple(p), "ゴール", 24 * k, (255, 120, 120, 255), anchor="mm")
        # スタート（ゲート）
        s = across(f.distance, 0.2, w * 0.7)
        dr.line([tuple(s[0]), tuple(s[1])], fill=(230, 230, 230, 255), width=max(3, int(0.9 * z)))
        p = self._to_screen(race.at_togo(f.distance, -7.0), cam)
        text(dr, tuple(p), "スタート", 22 * k, (255, 255, 255, 240), anchor="mm")

    def _mini_boxes(self):
        k = self.k
        vx0, vy0, vx1, vy1 = self.view
        mw, mh = (380 * k, 300 * k) if self.portrait else (430 * k, 230 * k)
        m = 16 * k
        return mw, mh, [(vx1 - m - mw, vy1 - m - mh), (vx1 - m - mw, vy0 + m), (vx0 + m, vy1 - m - mh), (vx0 + m, vy0 + m)]

    def _mini_choose(self, scr, pos, hold):
        """全体図を置く隅（馬と重ならない隅）。6 フレーム続いたら移動（ちらつき防止）。"""
        k = self.k
        mw, mh, boxes = self._mini_boxes()
        cost = []
        for j, (bx, by) in enumerate(boxes):
            inside = np.sum((scr[:, 0] > bx - 40 * k) & (scr[:, 0] < bx + mw + 40 * k) & (scr[:, 1] > by - 40 * k) & (scr[:, 1] < by + mh + 40 * k))
            cost.append(inside * 10 + j * 0.5 - (3 if j == pos else 0))
        j = int(np.argmin(cost))
        if j != pos:
            hold += 1
            if hold >= 6 or pos < 0:
                pos, hold = j, 0
        else:
            hold = 0
        return pos, hold

    def _screen_pos(self, t):
        cam = tuple(self._interp(self.cam, t))
        D = self._interp(self.D, t)
        lat = self._interp(self.lat, t)
        P = self.line.at_togo(self.f.distance - D, lat)
        return cam, D, P, self._to_screen(P, cam)

    def plan(self, times):
        """書き出す全フレームの全体図の位置を先に決める（フレームを並列に描いても結果が同じになる）。"""
        pos, hold, plan = -1, 0, {}
        for t in times:
            pos, hold = self._mini_choose(self._screen_pos(t)[3], pos, hold)
            plan[round(t * 1000)] = pos
        self._plan = plan

    def _build_minimap(self):
        k, cm = self.k, self.cm
        mw, mh, _ = self._mini_boxes()
        lo, hi = cm.bounds(10)
        lo = np.minimum(lo, self.line.xy.min(0) - 10)
        hi = np.maximum(hi, self.line.xy.max(0) + 10)
        cn = self._w2v(np.array([[lo[0], lo[1]], [hi[0], hi[1]], [lo[0], hi[1]], [hi[0], lo[1]]]))
        vlo, vhi = cn.min(0), cn.max(0)
        zz = min((mw - 16 * k) / (vhi[0] - vlo[0]), (mh - 16 * k) / (vhi[1] - vlo[1]))
        self._mini_cam = cam = ((vlo[0] + vhi[0]) / 2, (vlo[1] + vhi[1]) / 2, zz)
        arr = np.zeros((int(mh), int(mw), 4), np.uint8)
        arr[...] = (12, 18, 14, 170)
        view = (0, 0, mw, mh)
        self._draw_course(cam, arr, rails=False, infield_a=255, view=view)
        mi = Image.fromarray(arr, "RGBA")
        d = ImageDraw.Draw(mi)
        for togo, lab, col in ((self.f.distance, "S", (255, 255, 255, 255)), (0, "G", (255, 90, 90, 255))):
            p = self._to_screen(self.line.at_togo(togo, self.track_w + 14), cam, view)
            d.ellipse((p[0] - 11 * k, p[1] - 11 * k, p[0] + 11 * k, p[1] + 11 * k), fill=(0, 0, 0, 200), outline=col, width=2)
            d.text(tuple(p), lab, font=font(int(14 * k)), fill=col, anchor="mm")
        self._mini = mi

    def _minimap(self, im, P, t, scr):
        from .renderer import WAKU_RGB
        k = self.k
        mw, mh, boxes = self._mini_boxes()
        key = round(t * 1000)
        if self._plan is not None and key in self._plan:
            pos = self._plan[key]
        else:
            self._mini_pos, self._mini_hold = self._mini_choose(scr, self._mini_pos, self._mini_hold)
            pos = self._mini_pos
        bx, by = boxes[max(0, pos)]
        box = (bx, by, bx + mw, by + mh)
        im.alpha_composite(self._mini, (int(box[0]), int(box[1])))
        d = ImageDraw.Draw(im)
        pts = self._to_screen(P, self._mini_cam, box)
        order = np.argsort(self._interp(self.D, t))
        for i in order:
            x, y = pts[i]
            u = self.nums[i]
            rr = (6 if u in self.hl else 4) * k
            col = WAKU_RGB.get(self.waku[i], (200, 200, 200))
            d.ellipse((x - rr, y - rr, x + rr, y + rr), fill=col + (255,),
                      outline=(255, 205, 60, 255) if u in self.hl else (0, 0, 0, 255), width=2 if u in self.hl else 1)
        d.rounded_rectangle(box, radius=10 * k, outline=(255, 255, 255, 120), width=max(1, int(2 * k)))
        text(d, (box[0] + 10 * k, box[1] + 6 * k), "全体図", 18 * k, (230, 230, 230, 230), bold=False)

    def _labels_c(self, im, labels, P_scr):
        """注目馬の名前: ほかの馬の円・ほかの名前と重ならない位置を探して置き、細い線でつなぐ。"""
        k = self.k
        dr = ImageDraw.Draw(im)
        size = (28 if self.portrait else 24) * k
        fnt = font(int(size))
        R = self.r_icon * 1.2
        icons = [(x - R, y - R, x + R, y + R) for x, y in P_scr]
        boxes = []

        def hit(b):
            for o in icons + boxes:
                if b[0] < o[2] and o[0] < b[2] and b[1] < o[3] and o[1] < b[3]:
                    return True
            vx0, vy0, vx1, vy1 = self.view
            return b[0] < vx0 + 4 or b[2] > vx1 - 4 or b[1] < vy0 or b[3] > vy1

        for i, x, y in labels:
            nm = self.names[i]
            pad = 7 * k
            w, h = dr.textlength(nm, font=fnt) + 2 * pad, size * 1.3
            cand = []
            for rad in (1.0, 1.7, 2.5, 3.4, 4.5):
                for ang in range(-90, 270, 30):
                    a = math.radians(ang)
                    d = R + rad * (h + 6 * k)
                    cx, cy = x + math.cos(a) * (d + w / 2 - h / 2), y + math.sin(a) * d
                    cand.append((cx - w / 2, cy - h / 2))
            box = None
            for bx, by in cand:
                b = (bx, by, bx + w, by + h)
                if not hit(b):
                    box = b
                    break
            if box is None:
                bx, by = cand[0]
                box = (bx, by, bx + w, by + h)
            boxes.append(box)
            cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            ex = min(max(x, box[0]), box[2])
            ey = min(max(y, box[1]), box[3])
            dr.line((x, y, ex, ey), fill=(255, 210, 80, 230), width=max(2, int(2 * k)))
            dr.rounded_rectangle(box, radius=int(8 * k), fill=(10, 14, 12, 225), outline=(255, 210, 80, 255), width=max(1, int(2 * k)))
            text(dr, (cx, cy), nm, size, (255, 230, 150, 255), anchor="mm", shadow=False)

    def frame(self, t: float) -> Image.Image:
        W, H, k, f = self.W, self.H, self.k, self.f
        cam, D, P, scr = self._screen_pos(t)                        # P: 各馬の地図座標、scr: 画面座標
        arr = np.zeros((H, W, 4), np.uint8)
        self._draw_course(cam, arr)
        im = Image.fromarray(arr, "RGBA")
        dr = ImageDraw.Draw(im)
        self._course_marks(dr, cam, D)
        # 公式記録の時点の輪（従来と同じ）
        rings = {}
        for te, u in self.ev_horse:
            if 0 <= t - te <= 0.5:
                rings[u] = (t - te) / 0.5
        recent = [(tp, dp) for tp, dp in self.ev_pole if 0 <= t - tp <= 1.2]
        lead_i = int(np.argmax(D))
        if recent and 0 <= t - recent[-1][0] <= 0.5:
            rings.setdefault(self.nums[lead_i], (t - recent[-1][0]) / 0.5)
        labels = []
        order = np.argsort(D)                                       # 後ろの馬から描き、前の馬を上に
        hl_last = sorted(order, key=lambda i: self.nums[i] in self.hl)
        for i in hl_last:
            x, y = scr[i]
            s = self.sp_c[i]
            im.alpha_composite(s, (int(round(x - s.width / 2)), int(round(y - s.height / 2))))
            u = self.nums[i]
            if u in rings:
                q = rings[u]
                rr = s.width / 2 * (1.0 + 0.7 * q)
                dr.ellipse((x - rr, y - rr, x + rr, y + rr), outline=(255, 255, 255, int(255 * (1 - q))), width=max(3, int(4 * k)))
            if self.o.show_names == "all" or (self.o.show_names == "highlight" and u in self.hl):
                labels.append((i, x, y))
        self._labels_c(im, labels, scr)
        # 画面外の馬
        vx0, vy0, vx1, vy1 = self.view
        off = [self.nums[i] for i in range(self.n) if not (vx0 <= scr[i][0] <= vx1 and vy0 <= scr[i][1] <= vy1)]
        self._hud(im, t, D, off)
        self._minimap(im, P, t, scr)
        self.stats["frames"] += 1
        return im

    def _make_static(self):
        """上の帯（題名・条件）と下の帯（注記・出典）。"""
        k, f, W, H = self.k, self.f, self.W, self.H
        canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dr = ImageDraw.Draw(canvas)
        top = 300 * k if self.portrait else 150 * k
        dr.rectangle((0, 0, W, top), fill=(10, 16, 12, 200))
        title = self.o.title or f.title
        hs = 50 if self.portrait else 44
        text(dr, (40 * k, 30 * k), title, hs * k)
        c = f.course
        dirn = "直線コース" if self.straight else {"左": "左回り", "右": "右回り"}.get(self.cm.direction, "")
        sub = f"{f.date.replace('-', '/')}  {c.describe() if c else f.venue} {f.distance}m"
        if f.surface != "ダ" and not self.straight:
            sub += f"（{self.letter}コース）"
        sub += f"  {dirn}"
        text(dr, (40 * k, (30 + hs + 12) * k), sub, 26 * k, bold=False)
        # 下の帯（注記・出典）
        bot = H - (300 * k if self.portrait else 120 * k)
        dr.rectangle((0, bot, W, H), fill=(10, 16, 12, 200))
        if self.portrait:
            lines = [NOTE_POS2[:NOTE_POS2.index("。") + 1], NOTE_POS2[NOTE_POS2.index("。") + 1:],
                     NOTE_LANE[:NOTE_LANE.index("、") + 1], NOTE_LANE[NOTE_LANE.index("、") + 1:], NOTE_MAP]
            for q, s in enumerate(lines):
                text(dr, (40 * k, bot + 22 * k + q * 34 * k), s, 22 * k, (200, 225, 255, 255), bold=False)
            text(dr, (40 * k, H - 50 * k), CREDIT, 21 * k, (235, 235, 235, 255), bold=False)
        else:
            text(dr, (40 * k, bot + 14 * k), NOTE_POS2, 20 * k, (200, 225, 255, 255), bold=False)
            text(dr, (40 * k, bot + 42 * k), NOTE_LANE + NOTE_MAP, 20 * k, (200, 225, 255, 255), bold=False)
            text(dr, (W - 40 * k, bot + 76 * k), CREDIT, 20 * k, (235, 235, 235, 255), anchor="ra", bold=False)
        a = np.asarray(canvas)[..., 3]
        full = np.where((a > 0).all(axis=1))[0]                  # 帯が横いっぱいに塗られた行
        mid = H // 2
        top_rows = full[full < mid]
        bot_rows = full[full >= mid]
        t0r, t1r = int(top_rows.min()), int(top_rows.max()) + 1
        b0r, b1r = int(bot_rows.min()), int(bot_rows.max()) + 1
        return ((t0r, t1r, canvas.crop((0, t0r, W, t1r))), (b0r, b1r, canvas.crop((0, b0r, W, b1r))))

    def _hud(self, im, t, D, off):
        k, f, W, H = self.k, self.f, self.W, self.H
        dr = ImageDraw.Draw(im)
        # 上の帯・下の帯の固定の文字（毎フレーム同じなので 1 回だけ描いて貼る）
        if self._hud_static is None:
            self._hud_static = self._make_static()
        (t0r, t1r, top_img), (b0r, b1r, bot_img) = self._hud_static
        im.paste(top_img, (0, t0r))
        lead = float(D.max())
        togo = max(0.0, f.distance - lead)
        if t < 0:
            msg = "まもなくスタート"
        elif togo > 0:
            msg = f"残り {togo:4.0f}m（推定）"
        else:
            msg = "ゴール"
        if self.portrait:
            text(dr, (40 * k, 190 * k), msg, 46 * k)
        else:
            text(dr, (W - 40 * k, 30 * k), msg, 44 * k, anchor="ra")
        recent = [(tp, dp) for tp, dp in self.ev_pole if 0 <= t - tp <= 1.2]
        if recent:
            dp = recent[-1][1]
            m2 = f"先頭が残り {f.distance - dp:.0f}m を通過（公式ハロンタイム）" if dp < f.distance else "先頭がゴール（公式）"
            if self.portrait:
                text(dr, (40 * k, 250 * k), m2, 24 * k, (180, 230, 255, 255), bold=False)
            else:
                text(dr, (W - 40 * k, 92 * k), m2, 24 * k, (180, 230, 255, 255), anchor="ra", bold=False)
        if off and t > 2:
            text(dr, (self.view[0] + 30 * k, self.view[3] - 40 * k), f"画面外: {len(off)}頭（全体図を参照）", 20 * k,
                 (255, 230, 150, 255), bold=False)
        # 区間の入れ替わり（従来の表示）
        msgs = [s for s in self.tickers if s.t_show <= t <= s.t_show + 4.0][:2]
        y0 = (self.view[1] + 20 * k)
        for q, s in enumerate(msgs):
            text(dr, (40 * k, y0 + q * 40 * k), f"{s.a_label}→{s.b_label}の間に {s.ahead}番が {s.behind}番の前へ", 26 * k, (255, 235, 150, 255))
        if msgs:
            text(dr, (40 * k, y0 + len(msgs) * 40 * k), "（公式の通過順・着順から。区間内のどの時点かは不明）", 18 * k, (255, 235, 150, 220), bold=False)
        im.paste(bot_img, (0, b0r))
        if self.o.edition != "pro":
            text(dr, (W - 30 * k, (130 if self.portrait else 100) * k if not self.portrait else 30 * k), "無料版", 30 * k,
                 (255, 255, 255, 150), anchor="ra", bold=True)
