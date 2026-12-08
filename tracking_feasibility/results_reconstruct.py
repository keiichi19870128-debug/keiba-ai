"""公式成績に載る種類の「事実」だけからレース展開を再現した場合の精度を測る。

映像を一切使わない方式。JRA の成績表には全レース（平地）について次が載る:
  - 各馬の走破タイム（0.1秒単位）と着差
  - 各馬の上がり3F（ゴール前 600m の所要時間、0.1秒単位）
  - ハロンタイム（先頭馬の 200m ごとの区間タイム、0.1秒単位）
  - コーナー通過順位（馬番の並びと、馬身差の区分記号
        括弧=1馬身未満 / 「,」=1〜2馬身 / 「-」=2〜5馬身 / 「=」=5馬身以上）
出典: JRA「成績の見方」 https://www.jra.go.jp/JRADB/mikata/result.html （本環境から原文は未取得、検索抜粋で確認）

合成レースの正解からこれらの値を「公式記録と同じ粒度」で作り、そこから各馬の走行距離を復元して誤差を測る。
区分:
  実測（公式記録）: スタート、上がり3F 地点（残り600m）、ゴール の通過時刻
  区分値（公式記録）: コーナー通過時の順位（実測）と馬身差（区分）→ 距離は区分の代表値なので幅を持つ
  推定: 上記の間の補間
  内外（横位置）: 公式記録に無い → 不明
"""
import json
import os
import sys

import numpy as np
from scipy.interpolate import PchipInterpolator

sys.path.insert(0, os.path.dirname(__file__))
import synth_race as S  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
LEN = 2.4  # 1馬身 ≈ 2.4m（一般的な換算）
CORNER_TOGO = {"3角": 800.0, "4角": 480.0}  # 合成コースでのコーナー位置（残り距離）
SYMBOL_MID = {"(": 0.4, ",": 1.5, "-": 3.5, "=": 6.0}  # 区分の代表値（馬身）。「=」は上限なし
SYMBOL_RANGE = {"(": (0, 1), ",": (1, 2), "-": (2, 5), "=": (5, np.inf)}


def cross_time(t, d, x):
    """距離 d(t) が x を超えた時刻（線形補間）。"""
    k = np.searchsorted(d, x)
    if k == 0 or k >= len(d):
        return np.nan
    return t[k - 1] + (x - d[k - 1]) / (d[k] - d[k - 1]) * (t[k] - t[k - 1])


def official_facts(T):
    t, trav = T["t"], T["trav"]
    n = trav.shape[1]
    fin = np.array([cross_time(t, trav[:, i], S.DIST) for i in range(n)])
    t600 = np.array([cross_time(t, trav[:, i], S.DIST - 600) for i in range(n)])
    lead = trav.max(1)
    splits = [round(cross_time(t, lead, 200.0 * k), 1) for k in range(1, int(S.DIST // 200) + 1)]
    corners = {}
    for name, togo in CORNER_TOGO.items():
        tc = cross_time(t, lead, S.DIST - togo)
        k = int(round(tc * S.FPS))
        order = np.argsort(-trav[k])
        syms = []
        for a, b in zip(order[:-1], order[1:]):
            g = (trav[k, a] - trav[k, b]) / LEN
            syms.append("(" if g < 1 else "," if g < 2 else "-" if g < 5 else "=")
        corners[name] = dict(order=[int(T["nums"][i]) for i in order], symbols=syms)
    return dict(finish=np.round(fin, 1), last3f=np.round(fin - t600, 1), splits=splits, corners=corners)


def reconstruct(facts, n):
    """事実だけから各馬の d(t) を作る。戻り値: 関数のリストと各アンカーの区分。"""
    st = np.array([0.0] + facts["splits"])
    sd = np.array([200.0 * k for k in range(len(st))])
    lead_t2d = PchipInterpolator(st, sd)
    lead_d2t = PchipInterpolator(sd, st)
    anchors = {i: [(0.0, 0.0, "実測")] for i in range(n)}
    for name, c in facts["corners"].items():
        d_lead = S.DIST - CORNER_TOGO[name]
        tc = float(lead_d2t(d_lead))
        cum = 0.0
        for pos, num in enumerate(c["order"]):
            if pos > 0:
                cum += SYMBOL_MID[c["symbols"][pos - 1]]
            anchors[num - 1].append((tc, d_lead - cum * LEN, "区分値"))
    for i in range(n):
        anchors[i].append((float(facts["finish"][i] - facts["last3f"][i]), S.DIST - 600, "実測"))
        anchors[i].append((float(facts["finish"][i]), S.DIST, "実測"))
    # 先頭馬の d(t) は公式ハロンタイムで決まる（ゴール後は最後の 200m の速度で外挿）。
    # 各馬は「先頭との差 g(t)」をアンカー間で補間し、d_i(t) = 先頭(t) - g_i(t) とする。
    v_last = 200.0 / (st[-1] - st[-2])

    def lead_d(t):
        t = np.asarray(t, float)
        return np.where(t <= st[-1], lead_t2d(np.minimum(t, st[-1])), S.DIST + (t - st[-1]) * v_last)

    funcs = []
    for i in range(n):
        a = sorted(anchors[i])
        tt = np.array([x[0] for x in a])
        gg = np.array([float(lead_d(x[0])) - x[1] for x in a])
        keep = np.concatenate([[True], np.diff(tt) > 1e-6])
        gi = PchipInterpolator(tt[keep], gg[keep], extrapolate=True)
        funcs.append(lambda t, gi=gi: lead_d(t) - gi(t))
    return funcs, anchors, lead_t2d


def evaluate(race):
    T = np.load(os.path.join(HERE, race, "truth.npz"))
    n = T["trav"].shape[1]
    facts = official_facts(T)
    funcs, anchors, _ = reconstruct(facts, n)
    t = T["t"]
    end = float(np.nanmax(facts["finish"]))
    m = t <= end
    rec = np.stack([np.minimum(f(t[m]), S.DIST + 50) for f in funcs], 1)
    gt = T["trav"][m]
    racing = gt < S.DIST  # ゴール前のみ評価
    err = np.abs(rec - gt)[racing]
    phase = {}
    for lo, hi in ((0, 400), (400, 800), (800, 1200), (1200, 1600)):
        mm = racing & (gt >= lo) & (gt < hi)
        e = np.abs(rec - gt)[mm]
        phase[f"{lo}-{hi}m"] = [round(float(np.median(e)), 1), round(float(np.percentile(e, 95)), 1)]
    # 順位
    ok = tot = 0
    for f in range(0, rec.shape[0], 2):
        idx = np.where(racing[f])[0]
        for a in range(len(idx)):
            for b in range(a + 1, len(idx)):
                i, j = idx[a], idx[b]
                if abs(gt[f, i] - gt[f, j]) < 1.0:
                    continue
                tot += 1
                ok += (rec[f, i] > rec[f, j]) == (gt[f, i] > gt[f, j])
    # 順位変動（抜いた・抜かれた）の再現: 正解で起きた入れ替わりの何割を再現できたか
    def swaps(D):
        r = np.argsort(np.argsort(-D, 1), 1)
        s = set()
        for f in range(10, D.shape[0], 10):
            for i in range(n):
                for j in range(n):
                    if r[f - 10, i] > r[f - 10, j] and r[f, i] < r[f, j] and abs(D[f, i] - D[f, j]) > 1.0:
                        s.add((i, j))
        return s
    sg, sr = swaps(np.where(racing, gt, np.nan_to_num(gt))), swaps(rec)
    res = {
        "facts_used": {"corners": list(CORNER_TOGO), "leader_splits": len(facts["splits"]), "per_horse": ["走破タイム", "上がり3F"]},
        "abs_err_m(median/p95/max)": [round(float(np.median(err)), 1), round(float(np.percentile(err, 95)), 1), round(float(err.max()), 1)],
        "abs_err_m_by_distance_run(median/p95)": phase,
        "pairwise_order_accuracy_%(>1m apart)": round(100 * ok / tot, 1),
        "overtakes_in_truth": len(sg),
        "overtakes_reproduced_%": round(100 * len(sg & sr) / max(1, len(sg)), 1),
        "overtakes_spurious(not_in_truth)": len(sr - sg),
        "lateral_position": "不明（公式記録に無い）",
    }
    np.savez_compressed(os.path.join(HERE, race, "recon_results.npz"), t=t[m], d=rec,
                        anchors=json.dumps({int(k): v for k, v in anchors.items()}, ensure_ascii=False))
    return res, facts


def main():
    out = {}
    for r in ["out", "races/s8", "races/s9"]:
        res, facts = evaluate(r)
        out[r] = res
        if r == "out":
            out["example_facts_for_out"] = {"ハロンタイム(先頭・累計)": facts["splits"], "コーナー通過": facts["corners"],
                                            "上がり3F": facts["last3f"].tolist(), "走破タイム": facts["finish"].tolist()}
    json.dump(out, open(os.path.join(HERE, "out", "results_recon.json"), "w"), ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in out.items() if k != "example_facts_for_out"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
