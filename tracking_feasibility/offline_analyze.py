"""レース後解析（オフライン・精度優先）の実証実験。

v1（リアルタイム想定・汎用 OCR）からの変更点:
  1. 全フレームを解析する（10fps 全フレーム）。
  2. 汎用 OCR（Tesseract）をやめ、馬番の分類器（HOG 特徴 + 多層パーセプトロン）を使う。
     学習データは「別シードで生成した自作の合成レース」から自動ラベル付けする（JRA 映像は使わない）。
  3. 1 フレームごとに判定せず、時間方向に検出をつないだ「トラックレット」単位で、
     レース全体の投票と「同じ馬番は同時刻に 1 つだけ」という制約で馬番を確定する（前後両方向の情報を使う）。
  4. 各馬・各フレームの位置を次の 3 区分に分ける。
       実測: その時刻にその馬のアイコン（またはゼッケン）が検出・識別できた
       推定: 前後 MAX_GAP 秒以内に実測があり、その間を線形補間した
       不明: それ以外（表示しない／「データなし」と表示する）

使い方:
  python offline_analyze.py            # races/s101, s102 で学習 → out/(s7), races/s8, s9 で評価
出力: out/offline_results.json, out/recon_<race>.npz（描画用）
"""
import json
import os
import sys
from multiprocessing import Pool

os.environ.setdefault("OMP_THREAD_LIMIT", "1")
import cv2  # noqa: E402
import numpy as np  # noqa: E402
from scipy.optimize import linear_sum_assignment  # noqa: E402
from skimage.feature import hog  # noqa: E402
from sklearn.neural_network import MLPClassifier  # noqa: E402

sys.path.insert(0, os.path.dirname(__file__))
import synth_race as S  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
TRAIN = ["races/s101", "races/s102"]
TEST = ["out", "races/s8", "races/s9"]
MAX_GAP = 2.0  # 秒。これより長い欠落は補間しない（不明のまま）
BAR_EDGE_M = 59.5  # 位置バーの表示範囲（60m）の端に張り付いた馬は「60m以上後方」としか言えない


# ------------------------------------------------------------ 検出と特徴量
def icon_feat(roi, cx, cy):
    p = roi[max(0, cy - 12):cy + 12, max(0, cx - 12):cx + 12]
    if p.shape[0] < 24 or p.shape[1] < 24:
        p = cv2.copyMakeBorder(p, 0, 24 - p.shape[0], 0, 24 - p.shape[1], cv2.BORDER_REPLICATE)
    g = cv2.resize(cv2.cvtColor(p, cv2.COLOR_BGR2GRAY), (32, 32))
    lab = cv2.cvtColor(p, cv2.COLOR_BGR2LAB).reshape(-1, 3)
    col = np.median(lab, axis=0) / 255.0
    h = hog(g, orientations=9, pixels_per_cell=(8, 8), cells_per_block=(2, 2))
    return np.concatenate([h, col, g.flatten()[::4] / 255.0]).astype(np.float32)


def detect_overlay(frame):
    x0, y0 = S.BAR_X0 - 40, S.BAR_Y0
    roi = frame[y0:y0 + S.BAR_H, x0:x0 + S.BAR_W + 80]
    g = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    c = cv2.HoughCircles(cv2.GaussianBlur(g, (3, 3), 0), cv2.HOUGH_GRADIENT, dp=1, minDist=9,
                         param1=120, param2=14, minRadius=12, maxRadius=18)
    out = []
    if c is not None:
        for cx, cy, _ in c[0]:
            cx, cy = int(cx), int(cy)
            out.append((cx + x0, cy + y0, icon_feat(roi, cx, cy)))
    return out


def cloth_feat(gray_patch):
    g = cv2.resize(gray_patch, (32, 24))
    g = cv2.normalize(g, None, 0, 255, cv2.NORM_MINMAX)
    h = hog(g, orientations=9, pixels_per_cell=(8, 8), cells_per_block=(2, 2))
    return np.concatenate([h, g.flatten()[::3] / 255.0]).astype(np.float32)


def detect_cloth(frame):
    img = frame.copy()
    img[S.BAR_Y0 - 5:, :] = 0
    img[S.MM_Y0:S.MM_Y0 + S.MM_H, S.MM_X0:S.MM_X0 + S.MM_W] = 0
    img[30:120, 30:300] = 0
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    white = cv2.inRange(hsv, (0, 0, 200), (180, 45, 255))
    n, _, stats, _ = cv2.connectedComponentsWithStats(white)
    out = []
    for i in range(1, n):
        x, y, w, h, a = stats[i]
        if h < 6 or w < 6 or not (0.8 <= w / h <= 1.8) or a / (w * h) < 0.55:
            continue
        patch = cv2.cvtColor(frame[y:y + h, x:x + w], cv2.COLOR_BGR2GRAY)
        out.append((x + w / 2, y + h / 2, w, h, cloth_feat(patch)))
    return out


def gt_icon_label(T, fi, x, y):
    if not T["overlay"][fi]:
        return 0
    trav, lane = T["trav"][fi], T["lane"][fi]
    lead = min(trav.max(), S.DIST)
    gap = np.minimum(lead - np.minimum(trav, S.DIST), S.BAR_SPAN)
    gx = S.BAR_X0 + S.BAR_W - gap * S.BAR_SCALE
    gy = S.BAR_Y0 + 20 + np.minimum(lane, 22) / 22 * (S.BAR_H - 40)
    d = np.hypot(gx - x, gy - y)
    near = np.where(d < 7)[0]
    if len(near) == 0:
        return 0
    return int(T["nums"][near[np.argmax(trav[near])]])  # 一番上に描かれている（=前にいる）馬


def gt_cloth_label(T, fi, x, y):
    box, vis = T["cloth_box"][fi], T["cloth_vis"][fi]
    ok = (box[:, 0] - 3 <= x) & (x <= box[:, 2] + 3) & (box[:, 1] - 3 <= y) & (y <= box[:, 3] + 3) & (vis > 0.3)
    idx = np.where(ok)[0]
    if len(idx) == 0:
        return 0
    return int(T["nums"][idx[np.argmax(vis[idx])]])


def extract(race):
    cache = os.path.join(HERE, race, "dets.npz")
    if os.path.exists(cache):
        return dict(np.load(cache, allow_pickle=True))
    T = np.load(os.path.join(HERE, race, "truth.npz"))
    cap = cv2.VideoCapture(os.path.join(HERE, race, "race.mp4"))
    ico, clo = [], []
    fi = 0
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        for x, y, f in detect_overlay(fr):
            ico.append((fi, x, y, gt_icon_label(T, fi, x, y), f))
        for x, y, w, h, f in detect_cloth(fr):
            clo.append((fi, x, y, w, h, gt_cloth_label(T, fi, x, y), f))
        fi += 1
    d = dict(
        ico_meta=np.array([(a, b, c, e) for a, b, c, e, _ in ico], float).reshape(-1, 4),
        ico_feat=np.array([f for *_, f in ico], np.float32),
        clo_meta=np.array([(a, b, c, w, h, e) for a, b, c, w, h, e, _ in clo], float).reshape(-1, 6),
        clo_feat=np.array([f for *_, f in clo], np.float32) if clo else np.zeros((0, 1), np.float32),
        nframes=fi)
    np.savez_compressed(cache, **d)
    return d


# ------------------------------------------------------------ オフライン同定
def link_tracklets(meta, nframes, gate):
    """フレーム間で検出をつなぐ。戻り値: 各検出のトラックレット番号。"""
    fr = meta[:, 0].astype(int)
    tid = -np.ones(len(meta), int)
    nxt = 0
    prev = np.array([], int)
    for f in range(nframes):
        cur = np.where(fr == f)[0]
        if len(prev) and len(cur):
            C = np.hypot(meta[cur, 1][:, None] - meta[prev, 1][None], meta[cur, 2][:, None] - meta[prev, 2][None])
            r, c = linear_sum_assignment(C)
            for a, b in zip(r, c):
                if C[a, b] < gate:
                    tid[cur[a]] = tid[prev[b]]
        for k in cur:
            if tid[k] < 0:
                tid[k] = nxt
                nxt += 1
        prev = cur
    return tid


def label_tracklets(meta, prob, classes, tid):
    """トラックレットごとに全フレームの確率を投票し、時間が重ならない範囲で馬番を確定する。"""
    fr = meta[:, 0].astype(int)
    logp = np.log(prob + 1e-3)
    tracks = {}
    for t in np.unique(tid):
        idx = np.where(tid == t)[0]
        s = logp[idx].sum(0)
        order = np.argsort(-s)
        mean_p = prob[idx].mean(0)
        tracks[t] = dict(idx=idx, span=(fr[idx].min(), fr[idx].max()), order=order, s=s, mean_p=mean_p,
                         conf=s[order[0]] - s[order[1]])
    occupied = {c: [] for c in classes}
    label = {}
    for t in sorted(tracks, key=lambda k: -tracks[k]["conf"]):
        tr = tracks[t]
        for oi in tr["order"][:3]:
            c = classes[oi]
            if c == 0 or tr["mean_p"][oi] < 0.35:
                continue
            a, b = tr["span"]
            if any(not (b < a2 or a > b2) for a2, b2 in occupied[c]):
                continue
            occupied[c].append((a, b))
            label[t] = c
            break
    out = np.zeros(len(meta), int)
    for t, c in label.items():
        out[tracks[t]["idx"]] = c
    return out


def timeline(meta, lab, nframes, value_fn):
    """各馬の時系列: 実測(1)/推定(2)/不明(0) と値。"""
    cat = np.zeros((nframes, S.N), int)
    val = np.full((nframes, S.N, 2), np.nan)
    for k in np.where(lab > 0)[0]:
        f, j = int(meta[k, 0]), lab[k] - 1
        if cat[f, j] == 1:
            continue
        cat[f, j] = 1
        val[f, j] = value_fn(meta[k])
    gap_frames = int(MAX_GAP * S.FPS)
    for j in range(S.N):
        obs = np.where(cat[:, j] == 1)[0]
        for a, b in zip(obs[:-1], obs[1:]):
            if 1 < b - a <= gap_frames:
                for f in range(a + 1, b):
                    w = (f - a) / (b - a)
                    val[f, j] = val[a, j] * (1 - w) + val[b, j] * w
                    cat[f, j] = 2
    return cat, val


def bar_value(m):
    gap = (S.BAR_X0 + S.BAR_W - m[1]) / S.BAR_SCALE
    lane = (m[2] - S.BAR_Y0 - 20) / (S.BAR_H - 40) * 22
    return gap, lane


def train(kind):
    X, y = [], []
    for r in TRAIN:
        d = extract(r)
        if kind == "ico":
            X.append(d["ico_feat"]), y.append(d["ico_meta"][:, 3])
        else:
            X.append(d["clo_feat"]), y.append(d["clo_meta"][:, 5])
    X, y = np.concatenate(X), np.concatenate(y).astype(int)
    clf = MLPClassifier(hidden_layer_sizes=(256,), max_iter=300, random_state=0, early_stopping=True)
    clf.fit(X, y)
    return clf, len(y)


def pct(a, b):
    return round(100.0 * a / b, 1) if b else None


def evaluate_overlay(race, clf):
    d = extract(race)
    T = np.load(os.path.join(HERE, race, "truth.npz"))
    meta, X = d["ico_meta"], d["ico_feat"]
    nf = int(d["nframes"])
    prob = clf.predict_proba(X)
    classes = list(clf.classes_)
    # 1フレーム単独判定（比較用）
    single = np.array(classes)[prob.argmax(1)]
    tid = link_tracklets(meta, nf, gate=12)
    lab = label_tracklets(meta, prob, classes, tid)
    cat, val = timeline(meta, lab, nf, bar_value)
    gt = meta[:, 3].astype(int)
    det_ok = gt > 0
    # 正解
    trav, lane = T["trav"][:nf], T["lane"][:nf]
    lead = np.minimum(trav.max(1, keepdims=True), S.DIST)
    ggap = lead - np.minimum(trav, S.DIST)
    in_range = ggap < BAR_EDGE_M
    res = {}
    res["single_frame_id_precision_%"] = pct(((single == gt) & (single > 0)).sum(), (single > 0).sum())
    res["single_frame_id_recall_%"] = pct(((single == gt) & det_ok).sum(), det_ok.sum())
    res["offline_id_precision_%"] = pct(((lab == gt) & (lab > 0)).sum(), (lab > 0).sum())
    res["offline_id_recall_%"] = pct(((lab == gt) & det_ok).sum(), det_ok.sum())
    tot = nf * S.N
    res["horse_frames_measured_%"] = pct((cat == 1).sum(), tot)
    res["horse_frames_estimated_%"] = pct((cat == 2).sum(), tot)
    res["horse_frames_unknown_%"] = pct((cat == 0).sum(), tot)
    ov = T["overlay"][:nf]
    res["unknown_%_while_overlay_shown"] = pct(((cat == 0) & ov[:, None]).sum(), ov.sum() * S.N)
    res["unknown_%_while_overlay_hidden"] = pct(((cat == 0) & ~ov[:, None]).sum(), (~ov).sum() * S.N)
    for c, name in ((1, "measured"), (2, "estimated")):
        m = (cat == c) & in_range
        e_gap = np.abs(val[..., 0] - ggap)[m]
        e_lane = np.abs(val[..., 1] - np.minimum(lane, 22))[m]
        res[f"{name}_gap_err_m(median/p95/max)"] = [round(float(np.median(e_gap)), 2), round(float(np.percentile(e_gap, 95)), 2), round(float(e_gap.max()), 2)] if len(e_gap) else None
        res[f"{name}_lane_err_m(median/p95)"] = [round(float(np.median(e_lane)), 2), round(float(np.percentile(e_lane, 95)), 2)] if len(e_lane) else None
        res[f"{name}_wrong_horse_%(gap_err>5m)"] = pct((e_gap > 5).sum(), len(e_gap))
    edge = (cat > 0) & ~in_range
    res["horse_frames_beyond_60m_(only_'60m以上'_is_known)_%"] = pct(edge.sum(), tot)
    # 順位（ペア）: 実測・推定の馬どうし
    ok = n = 0
    for f in range(0, nf, 2):
        idx = np.where((cat[f] > 0) & in_range[f])[0]
        for a in range(len(idx)):
            for b in range(a + 1, len(idx)):
                i, j = idx[a], idx[b]
                if abs(trav[f, i] - trav[f, j]) < 0.5:
                    continue
                n += 1
                ok += (val[f, i, 0] < val[f, j, 0]) == (trav[f, i] > trav[f, j])
    res["pairwise_order_accuracy_%"] = pct(ok, n)
    # 最長の連続「不明」区間（秒）
    longest = []
    for j in range(S.N):
        run = best = 0
        for f in range(nf):
            run = run + 1 if cat[f, j] == 0 else 0
            best = max(best, run)
        longest.append(best / S.FPS)
    res["longest_unknown_run_s(median/max)"] = [round(float(np.median(longest)), 1), round(float(max(longest)), 1)]
    np.savez_compressed(os.path.join(HERE, race, "recon_overlay.npz"), cat=cat, val=val, t=T["t"][:nf])
    return res


def evaluate_cloth(race, clf):
    d = extract(race)
    T = np.load(os.path.join(HERE, race, "truth.npz"))
    meta, X = d["clo_meta"], d["clo_feat"]
    nf = int(d["nframes"])
    shots = json.load(open(os.path.join(HERE, race, "shots.json")))["shots"]
    res = {}
    if len(meta) == 0:
        return {"note": "no detections"}
    prob = clf.predict_proba(X)
    classes = list(clf.classes_)
    single = np.array(classes)[prob.argmax(1)]
    gt = meta[:, 5].astype(int)
    tid = link_tracklets(meta[:, :3], nf, gate=40)
    lab = label_tracklets(meta[:, :3], prob, classes, tid)
    res["single_frame_id_precision_%"] = pct(((single == gt) & (single > 0)).sum(), (single > 0).sum())
    res["offline_id_precision_%"] = pct(((lab == gt) & (lab > 0)).sum(), (lab > 0).sum())
    res["offline_id_recall_of_visible_cloths_%"] = pct(((lab == gt) & (gt > 0)).sum(), (gt > 0).sum())
    seen = np.zeros((nf, S.N), bool)
    for k in np.where((lab > 0))[0]:
        seen[int(meta[k, 0]), lab[k] - 1] = True
    res["horse_frames_identified_%"] = pct(seen.sum(), nf * S.N)
    per_shot = {}
    sh = T["shot"][:nf]
    for si, s in enumerate(shots):
        m = sh == si
        if m.any():
            per_shot[s] = pct(seen[m].sum(), m.sum() * S.N)
    res["identified_%_by_shot"] = per_shot
    ever = seen.any(0)
    res["horses_never_identified"] = int((~ever).sum())
    # 実測された時刻の割合が 50% を超える馬の数
    res["horses_identified_in_>50%_of_frames"] = int((seen.mean(0) > 0.5).sum())
    res["note"] = "本映像のみでは画面上の x 座標しか得られず、m 単位の位置・内外は出せない（カメラ校正が必要）"
    return res


def main():
    with Pool(4) as p:
        p.map(extract, TRAIN + TEST)
    out = {}
    clf_i, n_i = train("ico")
    clf_c, n_c = train("clo")
    out["training"] = dict(icon_samples=n_i, cloth_samples=n_c, train_races=TRAIN,
                           note="学習データは自作の合成レース（別シード）から自動ラベル付け。JRA 映像は不使用。")
    out["A_overlay_offline"] = {r: evaluate_overlay(r, clf_i) for r in TEST}
    out["B_broadcast_only_offline"] = {r: evaluate_cloth(r, clf_c) for r in TEST}
    json.dump(out, open(os.path.join(HERE, "out", "offline_results.json"), "w"), ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
