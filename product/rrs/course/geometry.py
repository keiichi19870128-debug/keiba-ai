"""コースの平面形状（真上から見たコース図）。

作り方（独自作成）:
- JRA が公表している数値（一周距離・直線距離・幅員・回り）だけを条件にして、直線と曲線（緩和曲線つき）
  をつないだ閉じた線を数値計算で作る。航空写真や JRA のコース図をなぞったものではない（模式図）。
- 競馬場ごとに「最後の直線の長さ」「ゴールから 1 コーナーまで」「1〜2 コーナーと 3〜4 コーナーの大きさの違い」
  「向正面の形」などの形の特徴を設定し、一周距離に合うよう曲線の半径と直線の長さを解く。
- 基準線は芝 A コースの距離測定線（内柵沿い）。B/C/D コースは一周距離の差から外側へ平行移動、
  ダートは内側へ平行移動して作る（JRA のコースは同心に近い配置のため）。
- 距離→座標: 「ゴールまでの残り距離」で線上の点を求める。ゴール線上で残り 0m になるので、走破距離と一致する。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np
from scipy.optimize import least_squares

from .courses import _db

STEP = 0.5  # 線を 0.5m 刻みの点列で持つ


# ------------------------------------------------------------------ 線の組み立て
def _integrate(segs, step=STEP):
    """segs: [("S", 長さ) | ("T", 角度deg(左が正), 半径, 緩和の割合)] を 0,0 から東向きにたどった点列。"""
    pts = [(0.0, 0.0)]
    x = y = h = 0.0
    for sg in segs:
        if sg[0] == "S":
            L = max(0.0, sg[1])
            n = max(1, int(math.ceil(L / step)))
            ds = L / n
            for _ in range(n):
                x += ds * math.cos(h)
                y += ds * math.sin(h)
                pts.append((x, y))
        else:
            _, ang, R, ease = sg
            th = math.radians(abs(ang))
            sgn = 1.0 if ang >= 0 else -1.0
            k = 1.0 / R
            lt = ease * th * R                      # 緩和区間の長さ（片側）
            lc = max(0.0, th * R - lt)              # 一定半径の区間
            L = lc + 2 * lt
            n = max(2, int(math.ceil(L / step)))
            ds = L / n
            for i in range(n):
                s = (i + 0.5) * ds
                kk = k * (s / lt if s < lt else (L - s) / lt if s > L - lt else 1.0) if lt > 0 else k
                h += sgn * kk * ds
                x += ds * math.cos(h)
                y += ds * math.sin(h)
                pts.append((x, y))
    return np.array(pts), h


# ------------------------------------------------------------------ 線（ループ・直線）
@dataclass
class Line:
    """距離を測る線（内柵沿い）。xy は点列、s は始点からの累積距離。"""
    xy: np.ndarray
    closed: bool
    goal_s: float = 0.0
    out_sign: float = 1.0          # 外側への法線の向き（左回り: 進行方向の右 = -1 回転）
    s0: object = None              # 距離の目盛り（指定がなければ点列の長さから）

    def __post_init__(self):
        if self.closed and self.s0 is None:     # 重なった点を除く（接線が乱れるため）
            keep = np.concatenate([[True], np.hypot(*np.diff(self.xy, axis=0).T) > 1e-6])
            xy = self.xy[keep]
            if np.hypot(*(xy[-1] - xy[0])) > 1e-6:
                xy = np.vstack([xy, xy[:1]])
            self.xy = xy
        d = np.diff(self.xy, axis=0)
        self.seg = np.hypot(d[:, 0], d[:, 1])
        self.s = np.concatenate([[0.0], np.cumsum(self.seg)]) if self.s0 is None else np.asarray(self.s0, float)
        self.length = float(self.s[-1])
        if self.closed:
            nxt = np.vstack([self.xy[1:], self.xy[1:2]])
            prv = np.vstack([self.xy[-2:-1], self.xy[:-1]])
            t = nxt - prv
        else:
            t = np.gradient(self.xy, axis=0)
        t /= np.maximum(1e-9, np.hypot(t[:, 0], t[:, 1]))[:, None]
        self.tan = t
        h = np.unwrap(np.arctan2(t[:, 1], t[:, 0]))
        self.curv = np.abs(np.gradient(h) / np.maximum(1e-6, np.gradient(self.s)))
        self.info = {}
        # 外向き法線: 左回り（反時計回り）なら進行方向の右側
        self.nrm = np.stack([t[:, 1], -t[:, 0]], axis=1) * self.out_sign

    def at_s(self, s):
        s = np.asarray(s, float)
        if self.closed:
            s = np.mod(s, self.length)
        else:
            s = np.clip(s, 0, self.length)
        x = np.interp(s, self.s, self.xy[:, 0])
        y = np.interp(s, self.s, self.xy[:, 1])
        nx = np.interp(s, self.s, self.nrm[:, 0])
        ny = np.interp(s, self.s, self.nrm[:, 1])
        n = np.maximum(1e-9, np.hypot(nx, ny))
        return np.stack([x, y], -1), np.stack([nx / n, ny / n], -1)

    def at_togo(self, togo, lateral=0.0):
        """ゴールまでの残り距離 → 座標。lateral は線から外側への距離（m）。"""
        p, n = self.at_s(self.goal_s - np.asarray(togo, float))
        return p + n * np.asarray(lateral, float)[..., None]

    def offset(self, d: float) -> "Line":
        """外側へ d m 平行移動した線（負なら内側）。"""
        xy = self.xy + self.nrm * d
        if self.closed:
            xy[-1] = xy[0]
        ln = Line(xy, self.closed, 0.0, self.out_sign)
        ln.goal_s = ln.project(self.xy_goal())
        return ln

    def xy_goal(self):
        return self.at_s(self.goal_s)[0]

    def project(self, p) -> float:
        """点 p に最も近い線上の位置 s（ゴール線の対応づけに使う）。"""
        i = int(np.argmin(np.hypot(self.xy[:, 0] - p[0], self.xy[:, 1] - p[1])))
        return float(self.s[i])

    def band(self, inner: float, outer: float, s0=None, s1=None):
        """線から inner〜outer m の帯（多角形）。"""
        if s0 is None:
            idx = slice(None)
            xy, nrm = self.xy, self.nrm
        else:
            ss = np.arange(s0, s1, STEP * 2)
            xy, nrm = self.at_s(ss)
        a = xy + nrm * inner
        b = xy + nrm * outer
        return np.concatenate([a, b[::-1]])


# ------------------------------------------------------------------ 競馬場の形の設定（模式図）
# 形は「直線」と「曲線（入口・出口に緩和曲線）」をつないだ閉じた線。条件（必ず満たす）:
#   - 一周距離（公表値）と一致し、線が閉じる
#   - 最後の直線（公表値）= 4 コーナーの一定半径の曲線が終わる点（出口の緩和区間を含む）からゴールまで
#   - 内回り・外回りは公表されている分岐・合流の位置関係（例: 京都は 3 コーナーで分かれ 4 コーナーで合流）に合わせて
#     共通部分を共有する
# 形の特徴（ゆるい条件）: コーナーの大きさの比、3〜4 コーナーのスパイラルカーブ（出口側を小さく）など。
# これらの条件から曲線の半径・角度・直線の長さを数値計算で解く。航空写真や JRA のコース図をなぞったものではない。
JRA_SRC = "JRA「コース紹介」の公表値（一周距離・直線距離・幅員・回り）"
SHAPES = {
    "01": dict(model="oval", direction="右", after_goal=90.0, ease=0.35, k3=1.0, k4=0.95,
               widths={"": {"A": (25, 27), "B": (22, 25.5), "C": (19, 25)}}, dirt_width=20.0,
               note="札幌: 一周 1640.9m（A）・直線 266.1m・幅員 25〜27m（A）は公表値。円に近い形の模式図。"),
    "02": dict(model="oval", direction="右", after_goal=80.0, ease=0.4, k3=1.05, k4=0.8,
               widths={"": {"A": (29, 29), "B": (25, 25), "C": (21, 22)}}, dirt_width=20.0,
               note="函館: 一周 1626.6m（A）・直線 262.1m・幅員 29m（A）は公表値。3〜4 コーナーのスパイラルカーブを模した模式図。"),
    "03": dict(model="oval", direction="右", after_goal=70.0, ease=0.4, k3=1.0, k4=0.8,
               widths={"": {"A": (25, 27), "B": (22.5, 25), "C": (20, 23)}}, dirt_width=20.0,
               note="福島: 一周 1600m（A）・直線 292.0m・幅員 25〜27m（A）は公表値。3〜4 コーナーのスパイラルカーブを模した模式図。"),
    "04": dict(model="split34", direction="左", after_goal=120.0, ease=0.4,
               loops={"内": dict(freeb=False, k3=1.0, k4=0.85), "外": dict(freeb=True, k3=1.0, k4=0.85)},
               widths={"内": {"A": (25, 25), "B": (21, 21)}, "外": {"A": (25, 25), "B": (21, 21)}}, dirt_width=20.0,
               straight_course=dict(width=25.0),
               note="新潟: 一周 1623m（内 A）/2223m（外 A）・直線 358.7m（内）/658.7m（外）・幅員 25m（A）は公表値。"
                    "外回りは向正面を延ばした形。直線 1000m は外回りの最後の直線を後ろへ延ばした模式図。"),
    "05": dict(model="tokyo", direction="左", after_goal=110.0, k34=1.2, ease=0.4,
               widths={"": {"A": (31, 41), "B": (28, 38), "C": (25, 35), "D": (22, 32)}}, dirt_width=25.0,
               note="東京: 最後の直線 525.9m・一周 2083.1m（A）・幅員 31〜41m（A）は公表値。"
                    "3〜4 コーナーを 1〜2 コーナーより大きくゆるやかにした模式図。"),
    "06": dict(model="split2", direction="右", after_goal=80.0, ease=0.35,
               loops={"内": dict(k2=1.0, k3=1.0), "外": dict(k2=1.6, k3=1.5)},
               widths={"内": {"A": (20, 32), "B": (17, 29), "C": (14, 26)}, "外": {"A": (24, 32), "B": (21, 29), "C": (18, 26)}},
               dirt_width=20.0,
               note="中山: 一周 1667.1m（内 A）/1839.7m（外 A）・直線 310m・幅員 20〜32m（内 A）は公表値。"
                    "内回りと外回りは 2 コーナーで分かれ 3 コーナーで合流する（公表の説明）模式図。"),
    "07": dict(model="oval", direction="左", after_goal=100.0, ease=0.4, k3=1.05, k4=0.8,
               widths={"": {"A": (28, 30), "B": (25, 27)}}, dirt_width=25.0,
               note="中京: 一周 1705.9m（A）・直線 412.5m・幅員 28〜30m（A）は公表値。3〜4 コーナーのスパイラルカーブを模した模式図。"),
    "08": dict(model="split34", direction="右", after_goal=120.0, ease=0.4,
               loops={"内": dict(freeb=True, k3=0.85, k4=1.0), "外": dict(freeb=True, k3=1.2, k4=1.0)},
               widths={"内": {"A": (27, 38), "B": (24, 35), "C": (21, 32), "D": (18, 29)},
                       "外": {"A": (24, 38), "B": (21, 35), "C": (18, 32), "D": (15, 29)}}, dirt_width=25.0,
               note="京都: 一周 1782.8m（内 A）/1894.3m（外 A）・直線 328.4m（内）/403.7m（外）・幅員は公表値。"
                    "内回りと外回りは 3 コーナーで分かれ 4 コーナーで合流する（公表の説明）模式図。"),
    "09": dict(model="split34", direction="右", after_goal=120.0, ease=0.4, wa=1.5,
               loops={"内": dict(freeb=False, k3=1.0, k4=1.0), "外": dict(freeb=True, k3=1.35, k4=1.0)},
               widths={"内": {"A": (24, 28), "B": (20, 25)}, "外": {"A": (24, 29), "B": (20, 25)}}, dirt_width=22.0,
               note="阪神: 一周 1689m（内 A）/2089m（外 A）・直線 356.5m（内）/473.6m（外）・幅員は公表値。"
                    "外回りは内回りの 3〜4 コーナーの外側を大きく回る模式図。"),
    "10": dict(model="oval", direction="右", after_goal=80.0, ease=0.4, k3=1.0, k4=0.8,
               widths={"": {"A": (30, 30), "B": (27, 27), "C": (24, 24)}}, dirt_width=24.0,
               note="小倉: 一周 1615.1m（A）・直線 293m・幅員 30m（A）は公表値。3〜4 コーナーのスパイラルカーブを模した模式図。"),
}


def _lt(ang, R, e):
    """片側の緩和区間の長さ。"""
    return e * math.radians(abs(ang)) * R


def _close(pts):
    """数値積分の端数（数 cm）を全周に少しずつ配って、継ぎ目に折れ目が出ないように閉じる。"""
    err = pts[-1] - pts[0]
    s = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(pts, axis=0).T))])
    return pts - err[None, :] * (s / s[-1])[:, None]


def _length(pts):
    return float(np.sum(np.hypot(*np.diff(pts, axis=0).T)))


# ---- 東京（最初に作った形。デザイン確定済みのため式を変えない）
def _shape_segments(cfg, straight, x):
    R12, a12, B = x
    e = cfg["ease"]
    lt34 = e * math.radians(360 - a12) * R12 * cfg["k34"]
    home = straight + cfg["after_goal"] - lt34
    return [("S", home), ("T", a12, R12, e), ("S", B), ("T", 360 - a12, R12 * cfg["k34"], e)], straight - lt34


def solve_shape(cfg, circ, straight):
    def resid(x):
        segs, _ = _shape_segments(cfg, straight, x)
        pts, _ = _integrate(segs, step=2.0)
        L = float(np.sum(np.hypot(*np.diff(pts, axis=0).T)))
        return [pts[-1, 0], pts[-1, 1], L - circ]

    r = least_squares(resid, [circ / 16, 180.0, circ / 5], bounds=([30.0, 150.0, 20.0], [600.0, 210.0, 3000.0]))
    segs, goal_after_start = _shape_segments(cfg, straight, r.x)
    pts, _ = _integrate(segs)
    pts = _close(pts)
    return pts, goal_after_start, dict(R12=r.x[0], R34=r.x[0] * cfg["k34"], a12=r.x[1], back=r.x[2]), float(np.max(np.abs(r.fun)))


# ---- 汎用（ゴールから東向きに出発し、ゴールへ戻る）
def _program(cfg, loops):
    """cfg と各回りの (一周, 直線) から、未知数の一覧・形の組み立て・ゆるい条件を返す。"""
    e, ag, model = cfg.get("ease", 0.4), cfg["after_goal"], cfg["model"]
    P = []          # (名前, 初期値, 下限, 上限)

    def add(n, x0, lo, hi):
        P.append((n, x0, lo, hi))

    names = list(loops)
    c0 = min(c for c, _ in loops.values())
    if model == "oval":
        add("R12", c0 / 15, 60, 900); add("a12", 180, 120, 240); add("B", c0 / 5, 0, 3000)
        add("R3", c0 / 15, 60, 900); add("m", 5, 0, 800); add("R4", c0 / 15, 60, 900)

        def build(p):
            out = {}
            for nm in names:
                c, st = loops[nm]
                A = 360 - p["a12"]
                ph = A / 2
                out[nm] = [("S", ag), ("T", p["a12"], p["R12"], e), ("S", p["B"]), ("T", ph, p["R3"], e), ("S", p["m"]),
                           ("T", A - ph, p["R4"], e), ("S", st - _lt(A - ph, p["R4"], e))]
            return out

        def priors(p):
            return [0.3 * (p["R3"] - cfg["k3"] * p["R12"]), 0.3 * (p["R4"] - cfg["k4"] * p["R3"]), 0.05 * p["m"],
                    0.3 * (p["a12"] - 180)]
    elif model == "split34":
        add("R12", c0 / 15, 60, 900); add("a12", 180, 120, 240); add("Bsh", c0 / 6, 0, 3000)
        for nm in names:
            if cfg["loops"][nm]["freeb"]:
                add(f"b{nm}", 20, 0, 1500)
            add(f"R3{nm}", c0 / 15, 60, 900); add(f"m{nm}", 5, 0, 800); add(f"R4{nm}", c0 / 15, 60, 900)

        def build(p):
            out = {}
            A = 360 - p["a12"]
            for nm in names:
                c, st = loops[nm]
                ph = A / 2
                out[nm] = [("S", ag), ("T", p["a12"], p["R12"], e), ("S", p["Bsh"] + p.get(f"b{nm}", 0.0)),
                           ("T", ph, p[f"R3{nm}"], e), ("S", p[f"m{nm}"]), ("T", A - ph, p[f"R4{nm}"], e),
                           ("S", st - _lt(A - ph, p[f"R4{nm}"], e))]
            return out

        def priors(p):
            r = [cfg.get("wa", 0.3) * (p["a12"] - 180)]
            for nm in names:
                lc = cfg["loops"][nm]
                r += [0.3 * (p[f"R3{nm}"] - lc["k3"] * p["R12"]), 0.3 * (p[f"R4{nm}"] - lc["k4"] * p[f"R3{nm}"]),
                      0.05 * p[f"m{nm}"], 0.02 * p.get(f"b{nm}", 0.0)]
            return r
    elif model == "split2":
        # 1 コーナー（共通）→ 2 コーナー・向正面・3 コーナー（回りごと）→ 4 コーナー・直線（共通）
        add("R1", c0 / 15, 60, 900); add("a1", 90, 30, 150); add("R4", c0 / 15, 60, 900); add("a4", 90, 30, 150)
        for nm in names:
            add(f"R2{nm}", c0 / 15, 60, 900); add(f"a2{nm}", 90, 30, 150); add(f"B{nm}", c0 / 5, 0, 3000)
            add(f"R3{nm}", c0 / 15, 60, 900)

        def build(p):
            out = {}
            for nm in names:
                c, st = loops[nm]
                a3 = 360 - p["a1"] - p[f"a2{nm}"] - p["a4"]
                out[nm] = [("S", ag), ("T", p["a1"], p["R1"], e), ("T", p[f"a2{nm}"], p[f"R2{nm}"], e), ("S", p[f"B{nm}"]),
                           ("T", a3, p[f"R3{nm}"], e), ("T", p["a4"], p["R4"], e), ("S", st - _lt(p["a4"], p["R4"], e))]
            return out

        def priors(p):
            r = [0.3 * (p["a1"] - 90), 0.3 * (p["a4"] - 90), 0.3 * (p["R4"] - p["R1"])]
            for nm in names:
                lc = cfg["loops"][nm]
                r += [1.0 * (p["a1"] + p[f"a2{nm}"] - 180), 0.3 * (p[f"R2{nm}"] - lc["k2"] * p["R1"]), 0.3 * (p[f"R3{nm}"] - lc["k3"] * p["R1"]),
                      0.3 * (p[f"a2{nm}"] - 90)]
            return r
    else:
        raise ValueError(model)
    return P, build, priors


def _solve(P, build, priors, targets, extra=None):
    names = [q[0] for q in P]

    def res(x, wp):
        p = dict(zip(names, x))
        out = []
        for nm, segs in build(p).items():
            pts, _ = _integrate(segs, step=2.0)
            out += [pts[-1, 0] - pts[0, 0], pts[-1, 1] - pts[0, 1], _length(pts) - targets[nm]]
        pr = list(priors(p))
        hard = []
        if extra:
            soft, hard = extra(p)
            pr += list(soft)
        return out + list(hard) + [wp * v for v in pr]

    lo = [q[2] for q in P]
    hi = [q[3] for q in P]
    r = least_squares(res, [q[1] for q in P], bounds=(lo, hi), args=(0.1,), x_scale="jac", max_nfev=4000)
    r = least_squares(res, r.x, bounds=(lo, hi), args=(1e-3,), x_scale="jac", max_nfev=4000)
    p = dict(zip(names, r.x))
    err = float(np.max(np.abs(res(r.x, 0.0)[: 3 * len(targets)])))
    return p, err


@dataclass
class CourseMap:
    jyo_cd: str
    venue: str
    direction: str                      # 左 / 右
    loops: list = field(default_factory=list)          # 芝の回り（"" / 内 / 外）
    turf: dict = field(default_factory=dict)           # 回り → コース区分 → Line（距離測定線＝内柵沿い）
    turf_width_: dict = field(default_factory=dict)    # 回り → コース区分 → (最小, 最大) 幅員
    outer_edges: dict = field(default_factory=dict)    # 回り → 芝の外柵
    dirt_line: Line | None = None
    dirt_width: float = 25.0
    straight_width: float = 0.0
    goal_xy: np.ndarray | None = None
    shape_note: str = ""
    solved: dict = field(default_factory=dict)
    checks: dict = field(default_factory=dict)

    # 互換（1 つの回りの場）
    @property
    def turf_lines(self):
        return self.turf[self.loops[0]]

    @property
    def turf_width(self):
        return self.turf_width_[self.loops[0]]

    @property
    def outer_edge(self):
        return self.outer_edges[self.loops[0]]

    def loop_name(self, loop: str = "") -> str:
        return loop if loop in self.turf else self.loops[0]

    def line(self, surface: str, letter: str = "A", loop: str = "") -> Line:
        if surface == "ダ":
            return self.dirt_line
        lines = self.turf[self.loop_name(loop)]
        return lines.get((letter or "A")[:1]) or lines["A"]

    def width(self, surface: str, letter: str = "A", loop: str = "") -> float:
        if surface == "ダ":
            return self.dirt_width
        if loop == "直線" and self.straight_width:
            return self.straight_width
        ws = self.turf_width_[self.loop_name(loop)]
        lo, hi = ws.get((letter or "A")[:1], ws["A"])
        return float(lo)

    def bounds(self, margin=30.0):
        xy = np.concatenate([e.xy for e in self.outer_edges.values()])
        return xy.min(0) - margin, xy.max(0) + margin

    # ---------------------------------------------------------- レースの走路（スタート → ゴール → ゴール後）
    def race_path(self, surface: str, letter: str, loop: str, distance: float, first_loop: str = "", after: float = 260.0):
        return _race_path(self, surface, (letter or "A")[:1], loop or "", float(distance), first_loop or "", after)


POCKET_STEP = 0.5


@lru_cache(maxsize=64)
def _race_path_cached(jyo_cd, surface, letter, loop, distance, first_loop, after):
    return _race_path(course_map(jyo_cd), surface, letter, loop, distance, first_loop, after)


def _race_path(cm, surface, letter, loop, distance, first_loop, after):
    """走路（開いた線）。ゴールまでの残り距離 togo で位置が決まる。
    - 最後の 1 周はレースの回り、それより前は first_loop（内→外 / 外→内 の場合）を通る。
    - スタート地点がカーブの途中に当たる距離は、カーブの接線方向へ延ばした引き込み線（ポケット）から発走する。
    - 新潟の直線コースは最後の直線をそのまま後ろへ延ばした線。"""
    D = distance
    togo = np.arange(D, -after - 1e-9, -POCKET_STEP)
    togo[-1] = -after
    w = cm.width(surface, letter, loop)
    info = dict(pocket=0.0, join_togo=None, kind="loop")
    if loop == "直線":
        L = cm.line("芝", "A", "外" if "外" in cm.turf else "")
        p0, _ = L.at_s(L.goal_s)
        t0 = np.interp(L.goal_s, L.s, L.tan[:, 0]), np.interp(L.goal_s, L.s, L.tan[:, 1])
        t0 = np.array(t0) / np.hypot(*t0)
        xy = p0[None, :] - togo[:, None] * t0[None, :]
        path = Line(xy, False, 0.0, L.out_sign, s0=D - togo)
        path.goal_s = D
        info.update(kind="straight")
        path.info = info
        return path
    Lr = cm.line(surface, letter, loop)
    Lf = cm.line(surface, letter, first_loop) if (first_loop and surface != "ダ") else Lr
    C = Lr.length

    def loop_pts(tg):
        tg = np.asarray(tg, float)
        out = np.zeros((len(tg), 2))
        a = tg <= C
        out[a] = Lr.at_s(Lr.goal_s - tg[a])[0]
        if (~a).any():
            out[~a] = Lf.at_s(Lf.goal_s - (tg[~a] - C))[0]
        return out

    G, sD = (Lr, Lr.goal_s - D) if D <= C else (Lf, Lf.goal_s - (D - C))
    pk = _pocket(G, sD, w)
    if pk is None:
        xy = loop_pts(togo)
    else:
        sj, P = pk
        pj, _ = G.at_s(sj)
        tj = np.array([np.interp(sj % G.length, G.s, G.tan[:, 0]), np.interp(sj % G.length, G.s, G.tan[:, 1])])
        tj /= np.hypot(*tj)
        tg_j = D - P
        xy = loop_pts(togo)
        m = togo > tg_j
        xy[m] = pj[None, :] - tj[None, :] * (togo[m] - tg_j)[:, None]
        info.update(pocket=float(P), join_togo=float(tg_j), kind="pocket")
    path = Line(xy, False, 0.0, Lr.out_sign, s0=D - togo)
    path.goal_s = D
    path.info = info
    return path


def _pocket(G: "Line", sD: float, w: float):
    """スタート地点 sD がカーブにかかるなら (合流点 s, 引き込み線の長さ) を返す。直線上なら None。"""
    def curv(s):
        return float(np.interp(np.mod(s, G.length), G.s, G.curv))

    if max(curv(s) for s in np.arange(sD - 5, sD + 30, 2.5)) < 1 / 1500:
        return None
    for P in np.arange(10.0, 900.0, 2.0):
        sj = sD + P
        if curv(sj) < 1 / 4000 and curv(sj + 8) < 1 / 4000:
            if P <= 60.0:
                return None                       # カーブの出口近く（本線との差 1m 程度）: 本線上から発走
            return sj, P                          # カーブを抜けた直線を、そのまま後ろへ延ばした引き込み線
        pj, _ = G.at_s(sj)
        tj = np.array([np.interp(np.mod(sj, G.length), G.s, G.tan[:, 0]), np.interp(np.mod(sj, G.length), G.s, G.tan[:, 1])])
        q = pj - tj / np.hypot(*tj) * P
        if np.min(np.hypot(G.xy[:, 0] - q[0], G.xy[:, 1] - q[1])) >= w + 15.0:
            return sj, P                          # カーブの途中から接線方向に出る引き込み線
    return None


def _clearance(inner: "Line", outer_rail: "Line") -> float:
    """outer_rail（ダートの外柵）から芝の内柵までの最小距離（m）。"""
    a = outer_rail.xy[::4]
    b = inner.xy
    d = np.min(np.hypot(a[:, None, 0] - b[None, ::4, 0], a[:, None, 1] - b[None, ::4, 1]), axis=1)
    return float(d.min())


@lru_cache(maxsize=16)
def course_map(jyo_cd: str) -> CourseMap:
    db = _db()[jyo_cd]
    cfg = SHAPES.get(jyo_cd)
    if cfg is None:
        raise NotImplementedError(f"{db['name']}のコース図はまだ作成していません")
    layouts = {lay["loop"]: lay for lay in db["turf"] if lay["loop"] != "直線"}
    direction = cfg["direction"]
    raw, goal_s, solved, errs = {}, {}, {}, []
    if cfg["model"] == "tokyo":
        lay = layouts[""]
        pts, g, sol, err = solve_shape(cfg, lay["circ"]["A"], lay["straight"]["A"])
        pts = pts - pts[0] + np.array([-g, 0.0])     # ゴールを原点に
        raw[""], goal_s[""] = pts, g
        solved, errs = sol, [err]
    else:
        targets = {nm: (lay["circ"]["A"], lay["straight"]["A"]) for nm, lay in layouts.items()}
        P, build, priors = _program(cfg, targets)
        p, err = _solve(P, build, priors, {k: v[0] for k, v in targets.items()})
        for nm, segs in build(p).items():
            pts, _ = _integrate(segs)
            raw[nm], goal_s[nm] = _close(pts), 0.0
        solved, errs = {k: round(float(v), 2) for k, v in p.items()}, [err]
    # ダート: 一番内側の芝の A コースを、一周距離（公表値）の差から内側へ同じ間隔で縮めた線（同心）。
    inner_nm = min(raw, key=lambda k: layouts[k]["circ"]["A"])
    dd = db["dirt"]
    dw = cfg["dirt_width"]
    gap = (layouts[inner_nm]["circ"]["A"] - dd["circ"]) / (2 * math.pi)
    # 右回りは左右反転。全体の中心を原点へ。
    sx = np.array([-1.0, 1.0]) if direction == "右" else np.array([1.0, 1.0])
    allp = np.concatenate([v * sx for v in raw.values()])
    ctr = (allp.min(0) + allp.max(0)) / 2
    osg = 1.0 if direction == "左" else -1.0
    cm = CourseMap(jyo_cd, db["name"], direction, shape_note=cfg["note"],
                   solved={**solved, "closure_err_m": max(errs)})
    for nm, pts in raw.items():
        base = Line(pts * sx - ctr, True, goal_s[nm], osg)
        lay = layouts[nm]
        cm.loops.append(nm)
        cm.turf[nm], cm.turf_width_[nm] = {}, {}
        ws = cfg["widths"][nm]
        for letter, circ in lay["circ"].items():
            off = (circ - lay["circ"]["A"]) / (2 * math.pi)
            cm.turf[nm][letter] = base if abs(off) < 1e-6 else base.offset(off)
            cm.turf_width_[nm][letter] = ws.get(letter, ws["A"])
        cm.outer_edges[nm] = base.offset(ws["A"][0] + 1.0)
    # 外回りを先に（描画順・既定の回り）
    cm.loops.sort(key=lambda k: {"外": 0, "": 1, "内": 2}[k])
    for _ in range(4):                       # 一周距離が公表値に一致するよう間隔を微調整
        dl = cm.turf[inner_nm]["A"].offset(-gap)
        gap += (dl.length - dd["circ"]) / (2 * math.pi)
    dl = cm.turf[inner_nm]["A"].offset(-gap)
    cm.dirt_line = dl
    cm.dirt_width = dw
    cm.goal_xy = cm.turf[cm.loops[0]]["A"].xy_goal()
    if cfg.get("straight_course"):
        cm.straight_width = cfg["straight_course"]["width"]
    cm.checks["dirt_clearance_m"] = round(_clearance(cm.turf[inner_nm]["A"], dl.offset(dw)), 2)
    return cm
