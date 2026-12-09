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

    def __post_init__(self):
        d = np.diff(self.xy, axis=0)
        self.seg = np.hypot(d[:, 0], d[:, 1])
        self.s = np.concatenate([[0.0], np.cumsum(self.seg)])
        self.length = float(self.s[-1])
        t = np.gradient(self.xy, axis=0)
        t /= np.maximum(1e-9, np.hypot(t[:, 0], t[:, 1]))[:, None]
        self.tan = t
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
# 2 つのコーナー群（1〜2 / 3〜4）と 2 本の直線からなる基本形。競馬場ごとに次を設定する:
#   after_goal: ゴールから 1 コーナー入口までの直線（m, 目安）
#   k34       : 3〜4 コーナーの半径 ÷ 1〜2 コーナーの半径（形の非対称さ）
#   ease      : コーナーの入口・出口の緩和曲線の割合（大きいほどゆるやかに曲がり始める）
# 最後の直線（公表値）は 4 コーナーの曲線の中心部が終わる点からゴールまでとして扱う（出口の緩和区間を含む）。
# 1〜2 コーナーの半径・角度と向正面の長さは、閉じること＋一周距離（公表値）から解く。
SHAPES = {
    "05": dict(after_goal=110.0, k34=1.2, ease=0.4,
               widths={"A": (31, 41), "B": (28, 38), "C": (25, 35), "D": (22, 32)}, dirt_width=25.0,
               note="東京: 最後の直線 525.9m・一周 2083.1m（A）・幅員 31〜41m（A）は公表値。"
                    "3〜4 コーナーを 1〜2 コーナーより大きくゆるやかにした模式図。"),
}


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
    pts[-1] = pts[0]
    return pts, goal_after_start, dict(R12=r.x[0], R34=r.x[0] * cfg["k34"], a12=r.x[1], back=r.x[2]), float(np.max(np.abs(r.fun)))


@dataclass
class CourseMap:
    jyo_cd: str
    venue: str
    direction: str                      # 左 / 右
    turf_lines: dict = field(default_factory=dict)   # コース区分 → Line（距離測定線＝内柵沿い）
    turf_width: dict = field(default_factory=dict)   # コース区分 → (最小, 最大) 幅員
    dirt_line: Line | None = None
    dirt_width: float = 25.0
    outer_edge: Line | None = None      # 芝の外柵
    goal_xy: np.ndarray | None = None
    shape_note: str = ""
    solved: dict = field(default_factory=dict)

    def line(self, surface: str, letter: str = "A") -> Line:
        if surface == "ダ":
            return self.dirt_line
        return self.turf_lines.get((letter or "A")[:1]) or self.turf_lines["A"]

    def width(self, surface: str, letter: str = "A") -> float:
        if surface == "ダ":
            return self.dirt_width
        lo, hi = self.turf_width.get((letter or "A")[:1], (25, 35))
        return float(lo)

    def bounds(self, margin=30.0):
        xy = self.outer_edge.xy
        return xy.min(0) - margin, xy.max(0) + margin


@lru_cache(maxsize=16)
def course_map(jyo_cd: str) -> CourseMap:
    db = _db()[jyo_cd]
    cfg = SHAPES.get(jyo_cd)
    if cfg is None:
        raise NotImplementedError(f"{db['name']}のコース図はまだ作成していません")
    lay = db["turf"][0]
    circA, straight = lay["circ"]["A"], lay["straight"]["A"]
    pts, goal_s, solved, err = solve_shape(cfg, circA, straight)
    # 4 コーナー出口付近が左下、正面直線が下（スタンド側）になる向き。右回りの場は左右反転する。
    direction = cfg.get("direction", "左")
    if direction == "右":
        pts = pts * np.array([-1.0, 1.0])
    pts = pts - (pts.min(0) + pts.max(0)) / 2
    base = Line(pts, True, 0.0, 1.0 if direction == "左" else -1.0)
    base.goal_s = goal_s
    cm = CourseMap(jyo_cd, db["name"], direction, shape_note=cfg["note"], solved={**solved, "closure_err_m": err})
    widths = cfg["widths"]
    for letter, circ in lay["circ"].items():
        off = (circ - circA) / (2 * math.pi)
        cm.turf_lines[letter] = base if abs(off) < 1e-6 else base.offset(off)
        cm.turf_width[letter] = widths.get(letter, widths["A"])
    cm.outer_edge = base.offset(widths["A"][0] + 1.0)
    dc = db["dirt"]["circ"]
    cm.dirt_line = base.offset(-(circA - dc) / (2 * math.pi))
    cm.dirt_width = cfg["dirt_width"]
    cm.goal_xy = base.xy_goal()
    return cm
