"""JV-Data の事実から、各馬の位置（スタートからの走行距離）を時間の関数として推定する。

方式
- M0: 前回検証の方式（時刻を横軸に「先頭からの差（m）」を PCHIP で補間）。比較用。
- M6: 本製品の方式。距離を横軸に「先頭との時間差 g_i(d)」を補間する。
    1) 先頭馬の時刻曲線 L(d): 公式ハロンタイムを必ず通り、発走時の速度 0 から加速する（M3 と同じ考え方）
    2) 各馬の g_i(d) の拠り所:
       - 発走 d=0 で 0（ゲートは同時。出遅れはデータに無いので表せない）
       - コーナー: 公式の通過順と差の記号 → 先頭からの差（馬身→m→秒）。コーナー位置は推定
       - 残り 600m: 公式の上がり3F から、その馬が残り 600m を通過した時刻（公式記録から計算）
       - ゴール: 公式の走破タイム（0.1 秒単位）と着差（馬身）
    3) 各ハロン棒で「最も早く通過した馬＝先頭」となるよう補正（公式ハロンタイムは先頭馬の記録のため）
    4) 時刻は距離について単調増加（逆走しない）
戻り値の positions(t) は各馬の走行距離。どの時点が公式記録に基づく点かは measured_events に入れる。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.interpolate import CubicHermiteSpline, PchipInterpolator

from .facts import LEN_M, RaceFacts, poles


@dataclass
class MeasuredEvent:
    umaban: int | None   # None = 先頭馬（誰かは問わない）
    t: float
    d: float
    kind: str            # "leader_pole" / "l3f_start" / "finish"


@dataclass
class SegmentFact:
    a_label: str
    b_label: str
    t_show: float
    ahead: int
    behind: int


@dataclass
class Reconstruction:
    facts: RaceFacts
    method: str
    nums: list
    grid_d: np.ndarray
    T: np.ndarray                    # (頭数, 距離グリッド) 各距離を通過した推定時刻
    measured_events: list = field(default_factory=list)
    segment_facts: list = field(default_factory=list)

    @property
    def end_time(self) -> float:
        return float(np.nanmax(self.T[:, -1]))

    def positions(self, t: float) -> np.ndarray:
        out = np.empty(len(self.nums))
        D = self.grid_d[-1]
        for i in range(len(self.nums)):
            Ti = self.T[i]
            if t >= Ti[-1]:
                v = (self.grid_d[-1] - self.grid_d[-21]) / max(1e-6, Ti[-1] - Ti[-21])
                out[i] = D + (t - Ti[-1]) * v
            else:
                out[i] = np.interp(t, Ti, self.grid_d)
        return out

    def pass_time(self, i: int, d: float) -> float:
        return float(np.interp(d, self.grid_d, self.T[i]))


def _leader_curve(P, Lk, start_fix=True):
    """先頭の d(t) を Hermite 補間し、距離グリッド上の時刻 L(d) を返す関数を作る。"""
    tt = np.concatenate([[0.0], Lk])
    dd = np.concatenate([[0.0], P])
    slopes = PchipInterpolator(tt, dd).derivative()(tt)
    if start_fix:
        slopes[0] = 0.0
        avg = (dd[1] - dd[0]) / (tt[1] - tt[0])
        slopes[1] = max(slopes[1], min(2.0 * avg, slopes[2] if len(slopes) > 2 else 2 * avg))
    h = CubicHermiteSpline(tt, dd, slopes)
    ts = np.linspace(0, tt[-1], int(tt[-1] * 50) + 2)
    ds = np.maximum.accumulate(h(ts))

    def L(d):
        return np.interp(d, ds + np.arange(len(ds)) * 1e-9, ts)

    def v(d):
        t0 = L(d)
        return float(h.derivative()(t0))
    return L, v


def _finish_gap(h, winner_time, v_fin):
    tb = h.finish_time - winner_time
    if h.margin_cum_len is not None:
        mb = h.margin_cum_len * LEN_M / v_fin
        if abs(mb - tb) <= 0.15:
            return mb
    return tb


def reconstruct(f: RaceFacts, method: str = "M6", grid_step: float = 1.0, opts: dict | None = None) -> Reconstruction:
    o = dict(start_fix=True, pole_correct=True, interp="pchip", gap_space="time")
    o.update(opts or {})
    runners = [h for h in f.runners() if h.finish_time is not None]
    nums = [h.umaban for h in runners]
    D = float(f.distance)
    P = poles(f.distance)
    Lk = f.leader_pass
    grid = np.arange(0.0, D + 1e-9, grid_step)
    v_fin = 200.0 / f.leader_laps[-1]
    winner_time = min(h.finish_time for h in runners)
    T = np.zeros((len(runners), len(grid)))

    if method == "M0":
        L, vL = _leader_curve(P, Lk, start_fix=False)
        st = np.concatenate([[0.0], Lk])
        sd = np.concatenate([[0.0], P])
        lead_t2d = PchipInterpolator(st, sd)
        v_last = 200.0 / (st[-1] - st[-2])

        def lead_d(x):
            x = np.asarray(x, float)
            return np.where(x <= st[-1], lead_t2d(np.minimum(x, st[-1])), D + (x - st[-1]) * v_last)
        for i, h in enumerate(runners):
            a = [(0.0, 0.0)]
            for c in f.corners:
                if h.umaban in c.gap_len:
                    dc = D - c.togo
                    a.append((float(L(dc)), dc - c.gap_len[h.umaban] * LEN_M))
            if h.l3f:
                a.append((h.finish_time - h.l3f, D - 600))
            a.append((h.finish_time, D))
            a.sort()
            tt = np.array([x[0] for x in a])
            gg = np.array([float(lead_d(x[0])) - x[1] for x in a])
            keep = np.concatenate([[True], np.diff(tt) > 1e-6])
            gi = PchipInterpolator(tt[keep], gg[keep], extrapolate=True)
            ts = np.linspace(0, h.finish_time + 1, 4000)
            ds = np.maximum.accumulate(lead_d(ts) - gi(ts))
            T[i] = np.interp(grid, ds + np.arange(len(ds)) * 1e-9, ts)
    else:
        L, vL = _leader_curve(P, Lk, start_fix=o["start_fix"])
        Lg = L(grid)
        G = np.zeros_like(T)
        vgrid = np.maximum(1.0, np.gradient(grid, Lg)) if o["gap_space"] == "metre" else None
        if vgrid is not None:
            vgrid[0] = max(vgrid[1], 1.0)
        for i, h in enumerate(runners):
            a = {0.0: 0.0}
            for c in f.corners:
                if h.umaban in c.gap_len:
                    dc = D - c.togo
                    a[dc] = c.gap_len[h.umaban] * LEN_M / max(1.0, vL(dc))
            if h.l3f:
                a[D - 600] = (h.finish_time - h.l3f) - float(L(D - 600))
            a[D] = _finish_gap(h, winner_time, v_fin)
            xs = np.array(sorted(a))
            ys = np.array([a[x] for x in xs])
            if o["gap_space"] == "metre":   # 先頭からの差を「m」で補間し、時間差に戻す
                vx = np.array([max(1.0, vL(x)) if x > 0 else 0.0 for x in xs])
                ys = ys * vx
            gi = PchipInterpolator(xs, ys)(grid) if (len(xs) > 2 and o["interp"] == "pchip") else np.interp(grid, xs, ys)
            if o["gap_space"] == "metre":
                gi = gi / vgrid
            G[i] = gi
        # 各ハロン棒で最小の差を 0 に（公式ハロンタイムは先頭馬の記録）。公式記録の点（残り600m・ゴール）は動かさない
        corr = []
        for p in P:
            k = int(round(p / grid_step))
            m = float(G[:, k].min())
            corr.append(0.0 if (not o["pole_correct"] or abs(p - (D - 600)) < 1 or abs(p - D) < 1) else m)
        c = np.interp(grid, np.concatenate([[0.0], P]), np.concatenate([[0.0], corr]))
        G = np.maximum(G - c[None, :], 0.0)
        T = Lg[None, :] + G
    # 単調増加にする（同じ距離に戻らない）
    T = np.maximum.accumulate(T + np.arange(T.shape[1])[None, :] * 1e-7, axis=1)
    rec = Reconstruction(f, method, nums, grid, T)
    rec.measured_events = measured_events(f, runners, Lk, P)
    rec.segment_facts = segment_facts(f, runners, rec)
    return rec


def measured_events(f, runners, Lk, P):
    ev = [MeasuredEvent(None, float(t), float(p), "leader_pole") for t, p in zip(Lk, P)]
    for h in runners:
        if h.l3f and f.distance > 600:
            ev.append(MeasuredEvent(h.umaban, float(h.finish_time - h.l3f), float(f.distance - 600), "l3f_start"))
        ev.append(MeasuredEvent(h.umaban, float(h.finish_time), float(f.distance), "finish"))
    return sorted(ev, key=lambda e: e.t)


def segment_facts(f, runners, rec):
    """公式の順位（コーナー通過順 → 次のコーナー → 着順）から、区間で前後が入れ替わった組を事実として作る。
    区間内のどの時点かは分からないので、区間の終わり（その地点の推定通過時刻）に表示する。"""
    finish_order = [h.umaban for h in sorted(runners, key=lambda h: h.finish_pos or 99)]
    cps = [(f"{c.corner}コーナー", c.order, c.togo) for c in f.corners] + [("ゴール", finish_order, 0.0)]
    out = []
    for (la, oa, _ta), (lb, ob, tb) in zip(cps, cps[1:]):
        ra = {n: k for k, n in enumerate(oa)}
        rb = {n: k for k, n in enumerate(ob)}
        common = [n for n in oa if n in rb]
        t_show = rec.end_time if lb == "ゴール" else float(np.interp(f.distance - tb, rec.grid_d, rec.T.min(0)))
        for x in common:
            for y in common:
                if ra[x] > ra[y] and rb[x] < rb[y]:
                    out.append(SegmentFact(la, lb, t_show, x, y))
    return out
