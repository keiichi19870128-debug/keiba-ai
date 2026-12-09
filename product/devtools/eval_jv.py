"""【開発者専用】JV-Data だけから位置を推定する方式の精度検証。

A. 合成レース（正解あり・自作）: 正解の軌跡から JV-Data と同じ粒度の事実を作り、
   仕様書どおりの RA/SE レコード（バイト列）に組み立て → 読み取り → 推定、という製品と同じ経路で検証する。
B. 実データ（JRA 公表の各馬ラップ PDF から読み取った値。開発者の手元のみ・非公開）:
   各馬の各ハロン棒の通過時刻を「正解」とし、JV-Data に相当する事実（先頭のハロンタイム・走破タイム・上がり3F は
   PDF の公式記録欄、着差とコーナー通過順は正解から作成）から推定して比べる。
   注意: 実際の JV-Data のコーナー通過順・着差は使えていない（この環境では JV-Link を動かせない）。

使い方: python eval_jv.py [--real <dir with jc.json cc.json>] [--races N]
"""
from __future__ import annotations

import argparse
import json
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent / "tracking_feasibility"))

from rrs.course.courses import course_info  # noqa: E402
from rrs.jvdata import records as R  # noqa: E402
from rrs.model.facts import LEN_M, from_records, poles  # noqa: E402
from rrs.model.reconstruct import reconstruct  # noqa: E402

MARGIN_STEPS = [(0.05, "H  "), (0.1, "A  "), (0.25, "K  "), (0.5, " 12"), (0.75, " 34"), (1, "1  "), (1.25, "114"),
                (1.5, "112"), (1.75, "134"), (2, "2  "), (2.5, "212"), (3, "3  "), (3.5, "312"), (4, "4  "), (5, "5  "),
                (6, "6  "), (7, "7  "), (8, "8  "), (9, "9  "), (10, "Z  "), (99, "T  ")]
VENUE_FOR = {1200: ("06", "芝", "A"), 1600: ("05", "芝", "C"), 1800: ("07", "ダ", ""), 2000: ("05", "芝", "A"),
             2400: ("05", "芝", "C"), 3200: ("08", "芝", "A")}


def margin_code(lengths):
    for v, c in MARGIN_STEPS:
        if lengths <= v * 1.15 or v == 99:
            return c


def notation(order, gaps_len):
    """先頭からの馬番と前の馬との差（馬身）→ JV-Data の通過順位表記。"""
    def sym(g):
        return "(" if g < 1 else "," if g < 2 else "-" if g < 5 else "="
    groups, cur, seps = [], [order[0]], []
    for k in range(1, len(order)):
        s = sym(gaps_len[k])
        if s == "(":
            cur.append(order[k])
        else:
            groups.append(cur); seps.append(s); cur = [order[k]]
    groups.append(cur)
    out = ""
    for gi, g in enumerate(groups):
        part = ",".join(str(x) for x in g)
        out += (f"({part})" if len(g) > 1 else part)
        if gi < len(seps):
            out += seps[gi]
    return out[:70]


def build_records(dist, venue, surface, kubun, leader_laps, horses, corners, title="合成"):
    """horses: [(umaban, finish_pos, finish_time, l3f, margin_code)], corners: [(corner_no, notation)]"""
    ra = R.build_ra(record_spec="RA", data_kubun="7", year="2026", monthday="1129", jyo_cd=venue, kaiji="05", nichiji="08",
                    race_num="11", hondai=title, grade_cd="A", kyori=f"{dist:04d}",
                    track_cd="11" if surface == "芝" else "23", course_kubun=kubun, syusso_tosu=f"{len(horses):02d}",
                    laps=list(leader_laps), corners=[(c, 1, s) for c, s in corners])
    ses = []
    for (u, fp, ft, l3, mc) in horses:
        ses.append(R.build_se(record_spec="SE", data_kubun="7", year="2026", monthday="1129", jyo_cd=venue, kaiji="05",
                              nichiji="08", race_num="11", wakuban="1", umaban=f"{u:02d}", bamei=f"ウマ{u}",
                              ijyo_cd="0", kakutei_jyuni=f"{fp:02d}", time=R.fmt_time(ft), chakusa_cd=mc,
                              haron_l3=f"{int(round(l3 * 10)):03d}"))
    return R.parse_ra(ra), [R.parse_se(s) for s in ses]


# ------------------------------------------------------------------ A. 合成
def synth_case(seed, dist, geo_sd=30.0):
    import lap_recon as LR
    t, trav, fin = LR.simulate(seed, dist)
    n = trav.shape[1]
    P = poles(dist)
    lead_pass = np.array([LR.cross_time(t, trav.max(1), p) for p in P])
    cum = np.round(lead_pass, 1)
    laps = np.round(np.diff(np.concatenate([[0.0], cum])), 1)
    ft = np.array([LR.cross_time(t, trav[:, i], dist) for i in range(n)])
    order = np.argsort(ft)
    t600 = np.array([LR.cross_time(t, trav[:, i], dist - 600) for i in range(n)])
    v_fin = 200.0 / laps[-1]
    horses = []
    for pos, i in enumerate(order):
        mc = "   " if pos == 0 else margin_code((ft[i] - ft[order[pos - 1]]) * v_fin / LEN_M)
        horses.append((i + 1, pos + 1, round(ft[i], 1), round(ft[i] - t600[i], 1), mc))
    venue, surface, kubun = VENUE_FOR[dist]
    ci = course_info(venue, surface, dist, kubun)
    rng = np.random.default_rng(seed + 991)
    corners = []
    for cno, togo in ci.corner_togo.items():
        true_togo = togo + rng.normal(0, geo_sd)  # 実際のコーナー位置は推定と数十 m ずれうる
        tc = LR.cross_time(t, trav.max(1), dist - true_togo)
        k = int(np.searchsorted(t, tc))
        o = np.argsort(-trav[k])
        gaps = [0.0] + [(trav[k, o[j - 1]] - trav[k, o[j]]) / LEN_M for j in range(1, n)]
        corners.append((cno, notation([int(x) + 1 for x in o], gaps)))
    ra, ses = build_records(dist, venue, surface, kubun, laps, horses, corners)
    facts = from_records(ra, ses)
    return t, trav, ft, facts


def eval_positions(t, trav, ft, rec, nums):
    idx = [u - 1 for u in rec.nums]
    ts = np.arange(0.5, ft.max(), 0.25)
    err, err_start, err_rest, ok, tot = [], [], [], 0, 0
    for tt in ts:
        k = int(np.searchsorted(t, tt))
        if k >= len(t):
            break
        true = trav[k, idx]
        est = rec.positions(tt)
        alive = np.array([tt <= ft[i] for i in idx])
        e = np.abs(est - true)[alive]
        err += list(e)
        st = (true[alive] < 200)
        err_start += list(e[st]); err_rest += list(e[~st])
        tr, es = true[alive], est[alive]
        for a in range(len(tr)):
            for b in range(a + 1, len(tr)):
                if abs(tr[a] - tr[b]) >= 0.5:
                    tot += 1
                    ok += (tr[a] > tr[b]) == (es[a] > es[b])
    q = lambda x, p: round(float(np.percentile(x, p)), 2) if len(x) else None  # noqa: E731
    return dict(med=q(err, 50), p95=q(err, 95), max=round(float(np.max(err)), 1), start_med=q(err_start, 50), start_p95=q(err_start, 95),
                rest_med=q(err_rest, 50), rest_p95=q(err_rest, 95), order=round(100 * ok / max(1, tot), 2))


def _synth_job(args):
    seed, dist = args
    t, trav, ft, facts = synth_case(seed, dist)
    return {m: eval_positions(t, trav, ft, reconstruct(facts, m), None) for m in ("M0", "M6")}


# ------------------------------------------------------------------ B. 実データ
def real_case(path, venue, surface, kubun, geo_offset=0.0):
    d = json.loads(Path(path).read_text())
    hs = d["horses"]
    n = len(hs)
    laps = np.array([h["laps"] for h in hs])                # 各馬の区間タイム（トラッキング参考値）
    dist = int(laps.shape[1] * 200 if laps.shape[1] else 0)
    P = poles(dist)
    Tt = np.cumsum(laps, axis=1)                             # 各馬の各棒の通過時刻（正解として扱う）
    off = d["halon_official"]["laps"]
    ft = np.array([h["time"] for h in hs])                   # 公式走破タイム
    l3 = np.array([h["l3f_official"] for h in hs])           # 公式上がり3F
    v_fin = 200.0 / off[-1]
    nums = [h["umaban"] for h in hs]
    horses = []
    tf_true = Tt[:, -1]
    for pos in range(n):
        mc = "   " if pos == 0 else margin_code(max(0.0, (tf_true[pos] - tf_true[pos - 1])) * v_fin / LEN_M)
        horses.append((nums[pos], pos + 1, ft[pos], l3[pos], mc))
    ci = course_info(venue, surface, dist, kubun)
    corners = []
    grid_t = np.concatenate([np.zeros((n, 1)), Tt], axis=1)
    grid_d = np.concatenate([[0.0], P])
    for cno, togo in ci.corner_togo.items():
        dc = dist - togo - geo_offset
        tc = min(np.interp(dc, grid_d, grid_t[i]) for i in range(n))
        pos = np.array([np.interp(tc, grid_t[i], grid_d) for i in range(n)])
        o = np.argsort(-pos)
        gaps = [0.0] + [(pos[o[j - 1]] - pos[o[j]]) / LEN_M for j in range(1, n)]
        corners.append((cno, notation([nums[x] for x in o], gaps)))
    ra, ses = build_records(dist, venue, surface, kubun, off, horses, corners, title=Path(path).stem)
    facts = from_records(ra, ses)
    out = {}
    for m in ("M0", "M6"):
        rec = reconstruct(facts, m)
        e_t, e_m, ok, tot = [], [], 0, 0
        row = {u: k for k, u in enumerate(rec.nums)}
        for k, p in enumerate(P):
            v = 200.0 / off[k]
            est = np.array([rec.pass_time(row[nums[i]], p) for i in range(n)])
            tru = Tt[:, k]
            e_t += list(np.abs(est - tru)); e_m += list(np.abs(est - tru) * v)
            for a in range(n):
                for b in range(a + 1, n):
                    if abs(tru[a] - tru[b]) >= 0.05:
                        tot += 1
                        ok += (tru[a] < tru[b]) == (est[a] < est[b])
        q = lambda x, p: round(float(np.percentile(x, p)), 2)  # noqa: E731
        first = [e_m[i] for i in range(n)]  # 最初の棒
        out[m] = dict(err_m_med=q(e_m, 50), err_m_p95=q(e_m, 95), err_m_max=round(max(e_m), 1),
                      first_pole_med=q(first, 50), order_at_poles=round(100 * ok / tot, 1), poles=len(P), horses=n)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--real", default=None)
    ap.add_argument("--races", type=int, default=8)
    ap.add_argument("--out", default=str(HERE.parent / "docs" / "accuracy_jv.json"))
    a = ap.parse_args()
    res = {"条件": {"合成": "距離 1200/1600/1800/2000/2400/3200m × 各 N レース, 18 頭, コーナー位置の推定誤差 sd 30m を模擬",
                   "M0": "前回の方式", "M6": "本製品の方式"}}
    jobs = [(s, d) for d in (1200, 1600, 1800, 2000, 2400, 3200) for s in range(100, 100 + a.races)]
    with Pool(4) as p:
        rs = p.map(_synth_job, jobs)
    agg = {}
    for m in ("M0", "M6"):
        keys = rs[0][m].keys()
        agg[m] = {k: round(float(np.mean([r[m][k] for r in rs if r[m][k] is not None])), 2) for k in keys}
    res["合成（平均）"] = agg
    if a.real:
        real = {}
        for name, (f, venue, surface, kubun) in {"ジャパンC 2026（東京芝2400）": ("jc.json", "05", "芝", "C"),
                                                 "チャンピオンズC 2026（中京ダ1800）": ("cc.json", "07", "ダ", "")}.items():
            fp = Path(a.real) / f
            if fp.exists():
                real[name] = {f"コーナー位置のずれ {off:+.0f}m": real_case(fp, venue, surface, kubun, off) for off in (0, -40, 40)}
        res["実データ"] = real
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
