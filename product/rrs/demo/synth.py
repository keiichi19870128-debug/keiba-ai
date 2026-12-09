"""体験用・テスト用の架空レース（自作の合成データ）。

JRA-VAN のデータは一切含まない。馬名・レース名は架空。仕様書どおりのバイト列（RA/SE）に組み立てるので、
読み取り → 推定 → 描画まで本物と同じ経路で動く。開発者の精度検証（正解の軌跡つき）にも使う。
"""
from __future__ import annotations

import math

import numpy as np

from ..course.courses import course_info
from ..jvdata import records as R

LEN_M = 2.4
FPS = 10
MARGIN_STEPS = [(0.05, "H  "), (0.1, "A  "), (0.25, "K  "), (0.5, " 12"), (0.75, " 34"), (1, "1  "), (1.25, "114"),
                (1.5, "112"), (1.75, "134"), (2, "2  "), (2.5, "212"), (3, "3  "), (3.5, "312"), (4, "4  "), (5, "5  "),
                (6, "6  "), (7, "7  "), (8, "8  "), (9, "9  "), (10, "Z  "), (99, "T  ")]
NAME_A = ["サクラ", "ミドリ", "ソラ", "ホシ", "カゼ", "ユメ", "ハル", "アキ", "ナギ", "ヒカリ", "ミナト", "コハク", "ルリ", "アオイ",
          "シオン", "ツバサ", "ヒナタ", "イブキ"]
NAME_B = ["ノキセキ", "ランナー", "ドリーム", "ステップ", "フラッグ", "ブリーズ", "スター", "ウイング", "アロー", "メロディ",
          "パレード", "リズム", "ロード", "ハーモニー", "トレイル", "ライト", "ビート", "ボヤージュ"]
# 架空の体験用レース（会場・距離は全 10 場を網羅）
DEMO_RACES = [
    ("05", "芝", 2400, "C", "体験ステークス（東京芝2400）"), ("06", "芝", 2000, "A", "体験カップ（中山芝2000）"),
    ("08", "芝", 3000, "A", "体験記念（京都芝3000）"), ("09", "芝", 1600, "A", "体験マイル（阪神芝1600）"),
    ("07", "ダ", 1800, "", "体験ダート（中京ダ1800）"), ("10", "芝", 1200, "", "体験スプリント（小倉芝1200）"),
    ("04", "芝", 1000, "", "体験直線（新潟芝1000）"), ("03", "芝", 1800, "", "体験特別（福島芝1800）"),
    ("01", "芝", 2600, "", "体験特別（札幌芝2600）"), ("02", "ダ", 1700, "", "体験特別（函館ダ1700）"),
]


def simulate(seed: int, dist: int, n: int = 16):
    """正解の軌跡 trav[t, i]（各馬がゴール方向に進んだ距離, m）。"""
    rng = np.random.default_rng(seed)
    dt = 1.0 / FPS
    cruise = 17.4 - 0.45 * (dist - 1200) / 1000
    early, late = rng.normal(0, 0.03, n), rng.normal(0, 0.03, n)
    kick_at = rng.uniform(0.55, 0.85, n)
    stamina = rng.normal(0, 0.012, n)
    delay = rng.exponential(0.12, n) + (rng.random(n) < 0.06) * rng.uniform(0.4, 1.5, n)
    ramp = rng.uniform(2.5, 4.5, n)
    ou, trav = np.zeros(n), np.zeros(n)
    out_t, out_d = [], []
    t = 0.0
    fin = np.full(n, np.nan)
    while (np.isnan(fin).any() or t < np.nanmax(fin) + 1.5) and t < 400:
        prog = np.clip(trav / dist, 0, 1.2)
        acc = np.clip((t - delay) / ramp, 0, 1)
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
        return float("nan")
    return t[k - 1] + (x - d[k - 1]) / (d[k] - d[k - 1]) * (t[k] - t[k - 1])


def poles(dist):
    first = dist % 200 or 200
    return np.arange(first, dist + 1e-6, 200.0)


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
            groups.append(cur)
            seps.append(s)
            cur = [order[k]]
    groups.append(cur)
    out = ""
    for gi, g in enumerate(groups):
        part = ",".join(str(x) for x in g)
        out += f"({part})" if len(g) > 1 else part
        if gi < len(seps):
            out += seps[gi]
    return out[:70]


def track_code(venue: str, surface: str, dist: int, loop: str = "") -> str:
    """トラックコード（コード表 2009）。回り（右/左）と内外は会場・距離から決める。"""
    from ..course.geometry import SHAPES
    right = SHAPES.get(venue, {}).get("direction") == "右"
    if surface == "ダ":
        return "24" if right else "23"
    if loop == "直線" or (venue == "04" and dist == 1000):
        return "10"
    if not loop:
        ci = course_info(venue, surface, dist)
        loop = ci.loop if ci else ""
    base = 17 if right else 11
    return str(base + 1 if loop == "外" else base)


def build_bytes(dist, venue, surface, kubun, leader_laps, horses, corners, title="合成", date="20261129",
                race_num=11, grade="A", names=None, track_cd=None):
    """horses: [(umaban, finish_pos, finish_time, l3f, margin_code)] → (RA bytes, [SE bytes])"""
    y, md = date[:4], date[4:]
    common = dict(data_kubun="7", year=y, monthday=md, jyo_cd=venue, kaiji="05", nichiji="08", race_num=f"{race_num:02d}")
    n = len(horses)
    ra = R.build_ra(record_spec="RA", hondai=title, grade_cd=grade, kyori=f"{dist:04d}",
                    track_cd=track_cd or ("11" if surface == "芝" else "23"), course_kubun=kubun, syusso_tosu=f"{n:02d}",
                    laps=list(leader_laps), corners=[(c, 1, s) for c, s in corners], **common)
    ses = []
    for (u, fp, ft, l3, mc) in horses:
        waku = min(8, 1 + (u - 1) * 8 // max(n, 8)) if n > 8 else u
        nm = names[u - 1] if names else f"ウマ{u}"
        ses.append(R.build_se(record_spec="SE", wakuban=str(waku), umaban=f"{u:02d}", bamei=nm, ijyo_cd="0",
                              kakutei_jyuni=f"{fp:02d}", time=R.fmt_time(ft), chakusa_cd=mc,
                              haron_l3=f"{int(round(l3 * 10)):03d}", **common))
    return ra, ses


def synth_race(seed: int, dist: int, venue: str, surface: str, kubun: str, title="合成", n=16, date="20261129",
               race_num=11, grade="A", names=None, geo_sd=30.0, track_cd=None):
    """合成レース。戻り値: (t, trav, ft, ra_bytes, se_bytes_list)。"""
    t, trav, _ = simulate(seed, dist, n)
    P = poles(dist)
    lead_pass = np.array([cross_time(t, trav.max(1), p) for p in P])
    laps = np.round(np.diff(np.concatenate([[0.0], np.round(lead_pass, 1)])), 1)
    ft = np.array([cross_time(t, trav[:, i], dist) for i in range(n)])
    order = np.argsort(ft)
    t600 = np.array([cross_time(t, trav[:, i], dist - 600) for i in range(n)])
    v_fin = 200.0 / laps[-1]
    horses = []
    for pos, i in enumerate(order):
        mc = "   " if pos == 0 else margin_code((ft[i] - ft[order[pos - 1]]) * v_fin / LEN_M)
        horses.append((i + 1, pos + 1, round(ft[i], 1), round(ft[i] - t600[i], 1), mc))
    ci = course_info(venue, surface, dist, kubun)
    rng = np.random.default_rng(seed + 991)
    corners = []
    for cno, togo in ci.corner_togo.items():
        true_togo = togo + rng.normal(0, geo_sd)
        tc = cross_time(t, trav.max(1), dist - true_togo)
        k = int(np.searchsorted(t, tc))
        o = np.argsort(-trav[k])
        gaps = [0.0] + [(trav[k, o[j - 1]] - trav[k, o[j]]) / LEN_M for j in range(1, n)]
        corners.append((cno, notation([int(x) + 1 for x in o], gaps)))
    ra, ses = build_bytes(dist, venue, surface, kubun, laps, horses, corners, title, date, race_num, grade, names, track_cd)
    return t, trav, ft, ra, ses


def demo_names(seed: int, n: int):
    rng = np.random.default_rng(seed)
    a = rng.permutation(len(NAME_A))[:n]
    b = rng.permutation(len(NAME_B))[:n]
    return [NAME_A[i] + NAME_B[j] for i, j in zip(a, b)]


def demo_records():
    """体験版のデモ用データ（架空の 10 レース）の RA/SE バイト列。"""
    out = []
    for k, (venue, surface, dist, kubun, title) in enumerate(DEMO_RACES):
        n = [16, 16, 18, 16, 14, 16, 14, 14, 12, 12][k]
        _, _, _, ra, ses = synth_race(1000 + k, dist, venue, surface, kubun, title=title, n=n, date="20260101",
                                      race_num=k + 1, grade="A" if k < 5 else "E", names=demo_names(k, n),
                                      track_cd=track_code(venue, surface, dist))
        out.append((ra, ses))
    return out
