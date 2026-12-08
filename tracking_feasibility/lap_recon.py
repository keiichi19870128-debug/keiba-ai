"""GⅠ「各馬ラップタイム」型データからの位置再現アルゴリズムと、その精度検証。

JRA は GⅠ（障害を除く）について、トラッキングシステムで算出した各馬の 200m ごとのラップ（参考値）と、
各ハロン棒を通過した時点での先頭馬とのタイム差（0.1 秒単位、ポジションマップ）を、原則レース翌日に PDF で公開する。
出典: JRA「各馬ラップタイムデータ・ポジションマップの見方」 https://www.jra.go.jp/datafile/seiseki/laptime/mikata.html
（本環境からは原文に接続できず、検索エンジン経由の抜粋で確認）

このデータから分かること / 分からないこと:
  分かる（実測・参考値）: 各馬が各ハロン棒（200m ごと）を通過した時刻 ＝ その時刻にその馬がその距離にいた
  分かる（実測から導出）: 各ハロン棒での通過順 ＝ その地点での順位。隣り合う棒の間で通過順が入れ替わっていれば、
                          その 200m 区間のどこかで追い抜きがあった
  分からない: 棒と棒の間の正確な位置（→補間＝推定）、区間内の追い抜きの瞬間、区間内で 2 回入れ替わった場合、
              内外の位置（JRA 自身が「内外は読み取れない」と注記）

本ファイルの内容:
  simulate()       自作の合成レース（正解の軌跡）。GⅠ の距離 1200〜3200m
  make_facts()     正解から JRA の PDF と同じ粒度のデータを作る（0.1 秒丸め、任意で測位誤差を加える）
  reconstruct()    データから各馬の走行距離 d(t) を復元する（M1 線形 / M2 PCHIP / M3 PCHIP＋発走時速度0）
  recon_results()  比較用: 前回の「公式成績のみ」方式（M0）
  evaluate()       位置誤差・順位・追い抜き（イベント単位）を比較
"""
import json
import math
import os
import sys

import numpy as np
from scipy.interpolate import CubicHermiteSpline, PchipInterpolator

HERE = os.path.dirname(os.path.abspath(__file__))
FPS = 20
N = 18
LEN = 2.4  # 1 馬身 ≈ 2.4m
SYMBOL_MID = {"(": 0.4, ",": 1.5, "-": 3.5, "=": 6.0}


# ------------------------------------------------------------------ 合成レース
def simulate(seed, dist, n=N):
    """正解の軌跡 trav[t, i]（各馬がゴール方向に進んだ距離, m）。内外のロスはコース進行に反映済みとみなす。"""
    rng = np.random.default_rng(seed)
    dt = 1.0 / FPS
    cruise = 17.4 - 0.45 * (dist - 1200) / 1000  # 距離が長いほど巡航速度が下がる
    early = rng.normal(0, 0.03, n)
    late = rng.normal(0, 0.03, n)
    kick_at = rng.uniform(0.55, 0.85, n)  # スパート開始位置（割合）は馬ごとに違う
    stamina = rng.normal(0, 0.012, n)
    delay = rng.exponential(0.12, n) + (rng.random(n) < 0.06) * rng.uniform(0.4, 1.5, n)  # ゲートの出（出遅れを含む）
    ramp = rng.uniform(2.5, 4.5, n)  # 巡航速度に達するまでの時間（線形に加速）
    ou = np.zeros(n)
    trav = np.zeros(n)
    out_t, out_d = [], []
    t = 0.0
    fin = np.full(n, np.nan)
    while (np.isnan(fin).any() or t < np.nanmax(fin) + 1.5) and t < 400:
        prog = np.clip(trav / dist, 0, 1.2)
        acc = np.clip((t - delay) / ramp, 0, 1)  # 発走後の加速（速度 0 から、馬ごとに違う）
        lp = np.clip((prog - kick_at) / (1 - kick_at), 0, 1)
        ep = np.clip(1 - prog / 0.3, 0, 1)
        fat = np.clip((prog - 0.8) / 0.2, 0, 1) * (0.05 - stamina)
        ou += -0.4 * ou * dt + 0.012 * math.sqrt(dt) * rng.normal(size=n)
        v = cruise * acc * (1 + early * ep + (0.06 + late) * lp - fat + ou)
        v = np.where(np.isnan(fin), v, np.maximum(v * 0.97, 5))
        trav = trav + v * dt
        t += dt
        newly = np.isnan(fin) & (trav >= dist)
        fin[newly] = t - (trav[newly] - dist) / v[newly]
        out_t.append(t)
        out_d.append(trav.copy())
    return np.concatenate([[0.0], out_t]), np.vstack([np.zeros(n), out_d]), fin


def cross_time(t, d, x):
    k = int(np.searchsorted(d, x))
    if k == 0:
        return 0.0
    if k >= len(d):
        return np.nan
    return t[k - 1] + (x - d[k - 1]) / (d[k] - d[k - 1]) * (t[k] - t[k - 1])


def poles(dist):
    """ハロン棒の位置（発走地点からの距離）。最初の区間は距離が 200 で割り切れない分だけ短い。"""
    first = dist % 200 or 200
    return np.arange(first, dist + 1e-6, 200.0)


# ------------------------------------------------------------------ 公表データの模擬
def make_facts(t, trav, dist, noise_s=0.0, seed=0):
    """JRA の各馬ラップ PDF と同じ粒度の値を作る。
    pass_true[i, k]: 各馬の各棒の通過時刻（正解）
    laps[i, k]: 各馬の区間ラップ（0.1 秒丸め）
    diff[i, k]: 各棒での先頭馬とのタイム差（0.1 秒丸め）
    leader[k]: 先頭馬の通過時刻（レースのハロンタイム累計, 0.1 秒丸め）
    noise_s: 測位誤差の想定（通過時刻に加える正規ノイズの標準偏差, 秒）
    """
    rng = np.random.default_rng(seed)
    P = poles(dist)
    n = trav.shape[1]
    pt = np.array([[cross_time(t, trav[:, i], p) for p in P] for i in range(n)])
    noisy = pt + rng.normal(0, noise_s, pt.shape) if noise_s > 0 else pt.copy()
    noisy = np.maximum.accumulate(noisy, axis=1)
    lead = noisy.min(0)
    laps = np.round(np.diff(np.concatenate([np.zeros((n, 1)), noisy], 1), axis=1), 1)
    diff = np.round(noisy - lead[None], 1)
    leader = np.round(lead, 1)
    return dict(poles=P, pass_true=pt, laps=laps, diff=diff, leader=leader, finish=np.round(pt[:, -1], 1))


def pass_times_from_facts(f, source="diff"):
    """公表値から各馬の各棒の通過時刻を求める。
    source="diff": 先頭のハロンタイム＋先頭差（誤差は 0.1 秒以内に収まる）
    source="laps": 各馬の区間ラップの累積（丸め誤差が累積する）
    """
    if source == "laps":
        return np.cumsum(f["laps"], axis=1)
    return f["leader"][None] + f["diff"]


# ------------------------------------------------------------------ 復元アルゴリズム
def _monotone_fix(x):
    return np.maximum.accumulate(x)


def _fit_start(T1, D1, v1):
    """d(t)=V(t-τ(1-e^{-t/τ})) が d(T1)=D1, d'(T1)=v1 を満たす V, τ。解けなければ τ を区間平均から決める。"""
    avg = D1 / T1
    v1 = max(v1, avg * 1.02)
    lo, hi = 1e-3, T1
    for _ in range(80):  # τ について二分法: g(τ)=D1/V(τ) - (T1-τ(1-e^{-T1/τ}))、V(τ)=v1/(1-e^{-T1/τ})
        mid = (lo + hi) / 2
        V = v1 / (1 - math.exp(-T1 / mid))
        g = V * (T1 - mid * (1 - math.exp(-T1 / mid))) - D1
        if g > 0:
            lo = mid
        else:
            hi = mid
    tau = (lo + hi) / 2
    V = v1 / (1 - math.exp(-T1 / tau))
    return V, tau


def _reconstruct_m5(P, T):
    """M5（順位整合型）: 各馬の通過時刻を T_i(d) = 先頭の時刻 L(d) + 先頭差 g_i(d) と分け、
    L(d) は先頭（各棒での最速通過）を M3 と同じ方法で滑らかに、g_i(d) は棒と棒の間で直線にする。
    同じ距離で比べた前後関係は g の大小で決まり、直線どうしは区間内で高々 1 回しか交わらないため、
    「隣の棒で通過順が入れ替わった組」以外は追い抜きが生じない（根拠のない追い抜きを作らない）。"""
    lead = T.min(0)
    tt = np.concatenate([[0.0], np.maximum.accumulate(lead)])
    dd = np.concatenate([[0.0], P])
    p = PchipInterpolator(tt, dd)
    sl = p.derivative()(tt)
    sl[0] = 0.0
    avg = (dd[1] - dd[0]) / (tt[1] - tt[0])
    sl[1] = max(sl[1], min(2.0 * avg, sl[2] if len(sl) > 2 else 2 * avg))
    h = CubicHermiteSpline(tt, dd, sl)
    tg = np.arange(0, tt[-1] + 1e-9, 0.005)
    dl = np.maximum.accumulate(h(tg))
    dgrid = np.arange(0, P[-1] + 1e-9, 0.25)
    L = np.interp(dgrid, dl, tg)
    v_end = (dd[-1] - dd[-2]) / (tt[-1] - tt[-2])
    funcs = []
    for i in range(T.shape[0]):
        g = np.interp(dgrid, dd, np.concatenate([[0.0], T[i] - lead]))
        Ti = np.maximum.accumulate(L + g)
        Ti = Ti + np.arange(len(Ti)) * 1e-9
        v_i = 200.0 / max(1e-3, T[i, -1] - T[i, -2]) if T.shape[1] > 1 else v_end

        def fn(x, Ti=Ti, v_i=v_i):
            x = np.asarray(x, float)
            return np.where(x <= Ti[-1], np.interp(x, Ti, dgrid), dgrid[-1] + (x - Ti[-1]) * v_i)
        funcs.append(fn)
    return funcs


def reconstruct(f, method="M3", source="diff"):
    """各馬の d(t) 関数（配列 t を受けて距離を返す）を返す。
    M1: 棒と棒の間を一定速度とみなす（線形補間）
    M2: 単調な 3 次補間（PCHIP）。区間の速度変化を滑らかにつなぐ
    M3: M2 に「発走時の速度は 0」という物理的な境界条件を加える（最初の区間の加速を表現）
    M4: M2 の最初の区間だけ、速度 0 から指数的に加速するモデル d=V(t-τ(1-e^(-t/τ))) に置き換える。
        V と τ は「最初の棒の通過時刻」と「そこでの速度（PCHIP の傾き）」の 2 条件から解く（モデルによる推定）
    いずれも棒の通過時刻は必ず通る（＝実測点は動かさない）。
    """
    P = f["poles"]
    T = pass_times_from_facts(f, source)
    if method == "M5":
        return _reconstruct_m5(P, T), T
    n = T.shape[0]
    funcs = []
    for i in range(n):
        tt = _monotone_fix(np.concatenate([[0.0], T[i]]))
        dd = np.concatenate([[0.0], P])
        keep = np.concatenate([[True], np.diff(tt) > 1e-6])
        tt, dd = tt[keep], dd[keep]
        v_end = (dd[-1] - dd[-2]) / (tt[-1] - tt[-2])
        if method == "M1":
            def fn(x, tt=tt, dd=dd, v_end=v_end):
                x = np.asarray(x, float)
                return np.where(x <= tt[-1], np.interp(x, tt, dd), dd[-1] + (x - tt[-1]) * v_end)
        else:
            p = PchipInterpolator(tt, dd)
            slopes = p.derivative()(tt)
            if method == "M3":
                slopes[0] = 0.0
                # 最初の区間で速度 0 から加速して区間平均速度を満たすよう、区間終端の傾きを調整
                avg = (dd[1] - dd[0]) / (tt[1] - tt[0])
                slopes[1] = max(slopes[1], min(2.0 * avg, slopes[2] if len(slopes) > 2 else 2 * avg))
            h = CubicHermiteSpline(tt, dd, slopes)
            start = None
            if method == "M4":
                start = _fit_start(tt[1], dd[1], slopes[1])

            def fn(x, h=h, tt=tt, dd=dd, v_end=v_end, start=start):
                x = np.asarray(x, float)
                y = np.where(x <= tt[-1], h(np.clip(x, tt[0], tt[-1])), dd[-1] + (x - tt[-1]) * v_end)
                if start is not None:
                    V, tau = start
                    xs = np.clip(x, 0, None)
                    y = np.where(x < tt[1], V * (xs - tau * (1 - np.exp(-xs / tau))), y)
                return y
        funcs.append(fn)
    return funcs, T


def recon_results(t, trav, dist):
    """比較用 M0: 前回の方式（公式成績のみ: 先頭ハロンタイム・コーナー通過順＋馬身差区分・上がり3F・走破タイム）。"""
    n = trav.shape[1]
    P = poles(dist)
    lead_pass = np.array([cross_time(t, trav.max(1), p) for p in P])
    st = np.round(np.concatenate([[0.0], lead_pass]), 1)
    sd = np.concatenate([[0.0], P])
    lead_t2d = PchipInterpolator(st, sd)
    lead_d2t = PchipInterpolator(sd, st)
    v_last = 200.0 / (st[-1] - st[-2])

    def lead_d(x):
        x = np.asarray(x, float)
        return np.where(x <= st[-1], lead_t2d(np.minimum(x, st[-1])), dist + (x - st[-1]) * v_last)

    fin = np.round([cross_time(t, trav[:, i], dist) for i in range(n)], 1)
    t600 = np.array([cross_time(t, trav[:, i], dist - 600) for i in range(n)])
    l3f = np.round(fin - t600, 1)
    corner_togo = [c for c in (2000, 1600, 1200, 800, 480) if c < dist - 150][-4:]
    anchors = {i: [(0.0, 0.0)] for i in range(n)}
    for togo in corner_togo:
        d_lead = dist - togo
        tc = float(lead_d2t(d_lead))
        k = int(np.searchsorted(t, tc))
        order = np.argsort(-trav[k])
        cum = 0.0
        for pos, i in enumerate(order):
            if pos > 0:
                g = (trav[k, order[pos - 1]] - trav[k, i]) / LEN
                sym = "(" if g < 1 else "," if g < 2 else "-" if g < 5 else "="
                cum += SYMBOL_MID[sym]
            anchors[i].append((tc, d_lead - cum * LEN))
    funcs = []
    for i in range(n):
        a = sorted(anchors[i] + [(float(fin[i] - l3f[i]), dist - 600), (float(fin[i]), dist)])
        tt = np.array([x[0] for x in a])
        gg = np.array([float(lead_d(x[0])) - x[1] for x in a])
        keep = np.concatenate([[True], np.diff(tt) > 1e-6])
        gi = PchipInterpolator(tt[keep], gg[keep], extrapolate=True)
        funcs.append(lambda x, gi=gi: lead_d(x) - gi(x))
    return funcs


# ------------------------------------------------------------------ 評価
def overtake_events(t, D, hyst=0.5):
    """追い抜きイベント (時刻, 抜いた馬, 抜かれた馬)。差が ±hyst m を超えて入れ替わったものだけ数える。"""
    n = D.shape[1]
    ev = []
    for i in range(n):
        for j in range(i + 1, n):
            g = D[:, i] - D[:, j]
            state = 0
            last_cross = None
            for k in range(len(t)):
                s = 1 if g[k] > hyst else -1 if g[k] < -hyst else 0
                if s == 0:
                    if last_cross is None and k > 0 and np.sign(g[k]) != np.sign(g[k - 1]):
                        last_cross = t[k]
                    continue
                if state != 0 and s != state:
                    tc = last_cross if last_cross is not None else t[k]
                    ev.append((tc, i, j) if s > 0 else (tc, j, i))
                state = s
                last_cross = None
    return ev


def match_events(gt, rc, tol):
    used = set()
    hit = 0
    for (tg, a, b) in gt:
        best = None
        for k, (tr, c, d) in enumerate(rc):
            if k in used or (c, d) != (a, b):
                continue
            if abs(tr - tg) <= tol and (best is None or abs(tr - tg) < abs(rc[best][0] - tg)):
                best = k
        if best is not None:
            used.add(best)
            hit += 1
    return hit


def segment_flips(f, T, thr=0.1):
    """事実として言える追い抜き: 隣り合う棒で通過順が入れ替わった組（差が丸め幅 0.1 秒を超えるものだけ）。"""
    n, K = T.shape
    out = []
    for k in range(K - 1):
        for i in range(n):
            for j in range(n):
                if i == j:
                    continue
                if T[i, k] - T[j, k] > thr + 1e-9 and T[j, k + 1] - T[i, k + 1] > thr + 1e-9:
                    out.append((k, i, j))  # 区間 k→k+1 で i が j を抜いた
    return out


def evaluate_race(seed, dist, noise_s=0.0, methods=("M0", "M1", "M2", "M3", "M4", "M5")):
    t, trav, fin = simulate(seed, dist)
    f = make_facts(t, trav, dist, noise_s=noise_s, seed=seed + 1000)
    end = np.nanmax(f["finish"])
    m = t <= end
    tt = t[m]
    gt = trav[m]
    racing = gt < dist
    gt_eval = np.where(racing, gt, dist)
    ev_gt = {h: overtake_events(tt, gt_eval, hyst=h) for h in (0.5, LEN)}
    res = {}
    for meth in methods:
        if meth == "M0":
            funcs = recon_results(t, trav, dist)
        else:
            funcs, _ = reconstruct(f, meth)
        rec = np.minimum(np.stack([fn(tt) for fn in funcs], 1), dist + 30)
        e = np.abs(rec - gt)
        err = e[racing]
        e_start = e[racing & (gt < 200)]
        e_rest = e[racing & (gt >= 200)]
        ok = tot = 0
        for k in range(0, len(tt), 4):
            idx = np.where(racing[k])[0]
            g, r = gt[k, idx], rec[k, idx]
            dg, dr = g[:, None] - g[None], r[:, None] - r[None]
            mask = np.triu(np.abs(dg) >= 1.0, 1)
            tot += mask.sum()
            ok += ((dg > 0) == (dr > 0))[mask].sum()
        rec_eval = np.where(racing, rec, dist)
        r = dict(err_med=float(np.median(err)), err_p95=float(np.percentile(err, 95)), err_max=float(err.max()),
                 start_med=float(np.median(e_start)), start_p95=float(np.percentile(e_start, 95)),
                 rest_med=float(np.median(e_rest)), rest_p95=float(np.percentile(e_rest, 95)),
                 order_acc=float(ok / tot))
        for h in (0.5, LEN):
            ev_rc = overtake_events(tt, rec_eval, hyst=h)
            r[f"ev_gt_{h}"] = len(ev_gt[h])
            r[f"ev_rc_{h}"] = len(ev_rc)
            r[f"ev_hit_{h}"] = match_events(ev_gt[h], ev_rc, tol=2.0)
            # 根拠のない追い抜き: 同じ組（同じ向き）の追い抜きが正解の前後 8 秒（≒1区間）以内に無いもの
            r[f"ev_unsup_{h}"] = sum(1 for (tr, a, b) in ev_rc if not any(c == a and d == b and abs(tg - tr) <= 8.0 for (tg, c, d) in ev_gt[h]))
        res[meth] = r
    T = pass_times_from_facts(f)
    for thr in (0.1, 0.2, 0.3):
        flips = segment_flips(f, T, thr)
        for h in (0.5, LEN):
            correct = 0
            covered = set()
            for k, i, j in flips:
                t0, t1 = f["pass_true"][i, k] - 1.0, f["pass_true"][i, k + 1] + 1.0
                hits = [q for q, (tc, a, b) in enumerate(ev_gt[h]) if a == i and b == j and t0 <= tc <= t1]
                correct += bool(hits)
                covered.update(hits[:1])
            res[f"flips_{h}_{thr}"] = dict(n=len(flips), correct=correct, covered=len(covered), gt_events=len(ev_gt[h]))
    flips = segment_flips(f, T, 0.1)
    for h in (0.5, LEN):
        correct = 0
        covered = set()
        for k, i, j in flips:
            t0, t1 = f["pass_true"][i, k] - 1.0, f["pass_true"][i, k + 1] + 1.0
            hits = [q for q, (tc, a, b) in enumerate(ev_gt[h]) if a == i and b == j and t0 <= tc <= t1]
            correct += bool(hits)
            covered.update(hits[:1])
        res[f"flips_{h}"] = dict(n=len(flips), correct=correct, covered=len(covered), gt_events=len(ev_gt[h]))
    return res


def _job(args):
    sd, dist, noise = args
    return evaluate_race(sd * 100 + dist // 100, dist, noise_s=noise)


def main():
    from multiprocessing import Pool
    dists = [1200, 1600, 2000, 2400, 3200]
    seeds = list(range(1, 9))
    out = {}
    for noise in (0.0, 0.05, 0.1):
        with Pool(4) as p:
            rs = p.map(_job, [(sd, d, noise) for d in dists for sd in seeds])
        summ = {}
        for meth in ("M0", "M1", "M2", "M3", "M4", "M5"):
            L = [r[meth] for r in rs]
            mean = lambda k: round(float(np.mean([x[k] for x in L])), 2)
            row = {
                "位置誤差_全体_中央値m": mean("err_med"), "位置誤差_全体_p95m": mean("err_p95"),
                "位置誤差_最初の200m_中央値m": mean("start_med"), "位置誤差_最初の200m_p95m": mean("start_p95"),
                "位置誤差_200m以降_中央値m": mean("rest_med"), "位置誤差_200m以降_p95m": mean("rest_p95"),
                "位置誤差_最悪値m": round(float(np.max([x["err_max"] for x in L])), 1),
                "2頭の前後関係_正解率%": round(100 * float(np.mean([x["order_acc"] for x in L])), 2),
            }
            for h, name in ((0.5, "追い抜き(0.5m以上)"), (LEN, "追い抜き(1馬身以上)")):
                g = sum(x[f"ev_gt_{h}"] for x in L)
                c = sum(x[f"ev_rc_{h}"] for x in L)
                hit = sum(x[f"ev_hit_{h}"] for x in L)
                row[f"{name}_正解の件数"] = int(g)
                row[f"{name}_再現率%(同じ組・±2秒)"] = round(100 * hit / max(1, g), 1)
                row[f"{name}_適合率%"] = round(100 * hit / max(1, c), 1)
                row[f"{name}_時刻ずれ込みの誤り/レース"] = round((c - hit) / len(L), 1)
                row[f"{name}_根拠のない追い抜き/レース(8秒以内に同じ組の追い抜き無し)"] = round(sum(x[f"ev_unsup_{h}"] for x in L) / len(L), 2)
            summ[meth] = row
        for h, name in ((0.5, "0.5m以上"), (LEN, "1馬身以上")):
            F = [r[f"flips_{h}"] for r in rs]
            summ[f"区間単位で事実として示せる追い抜き({name}の正解に対して)"] = {
                "件数": int(sum(x["n"] for x in F)),
                "正しかった%": round(100 * sum(x["correct"] for x in F) / max(1, sum(x["n"] for x in F)), 1),
                "正解の追い抜きのうち示せた%": round(100 * sum(x["covered"] for x in F) / max(1, sum(x["gt_events"] for x in F)), 1),
            }
        for thr in (0.1, 0.2, 0.3):
            F = [r[f"flips_{LEN}_{thr}"] for r in rs]
            summ[f"区間フリップ_しきい値{thr}秒(1馬身以上の正解に対して)"] = {
                "件数/レース": round(sum(x["n"] for x in F) / len(F), 1),
                "正しかった%": round(100 * sum(x["correct"] for x in F) / max(1, sum(x["n"] for x in F)), 1),
                "正解の追い抜きのうち示せた%": round(100 * sum(x["covered"] for x in F) / max(1, sum(x["gt_events"] for x in F)), 1)}
        out[f"測位誤差{noise}秒"] = summ
        print(f"noise={noise}", json.dumps(summ, ensure_ascii=False, indent=1), flush=True)
    out["条件"] = dict(距離=dists, 各距離のレース数=len(seeds), 頭数=N, 正解の時間分解能=f"{FPS}fps",
                     丸め="区間ラップ・先頭差・ハロンタイムとも0.1秒", 測位誤差="通過時刻に加える正規ノイズの標準偏差。JRAは誤差の大きさを公表していないため感度分析",
                     方式="M0=前回(公式成績のみ) M1=線形 M2=PCHIP M3=PCHIP+発走時速度0 M4=PCHIP+最初の区間を指数加速モデル M5=順位整合型（先頭の時刻＋先頭差を距離方向に直線補間）")
    os.makedirs(os.path.join(HERE, "out"), exist_ok=True)
    json.dump(out, open(os.path.join(HERE, "out", "lap_recon_results.json"), "w"), ensure_ascii=False, indent=2)


if __name__ == "__main__":
    sys.exit(main())
