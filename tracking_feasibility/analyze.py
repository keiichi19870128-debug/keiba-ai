"""合成レース映像（synth_race.py の出力）を画像認識だけで解析し、正解と比較する。

実験A: トラッキング表示（オーバーレイ）がある場合
    位置バーの丸アイコンを OpenCV で検出 → Tesseract OCR で馬番を読む → 枠色で整合チェック
    → 前フレームからの追跡で補完。残り距離テロップも OCR し、先頭の残り距離 − 先頭との差で各馬の位置を出す。
実験B: トラッキング表示がない場合
    本映像（オーバーレイ部分は使わない）からゼッケン（白地の矩形）を検出 → OCR で馬番を読む。

出力: out/results.json, out/results.md
「実測（OCR で読めた値）」と「推定（追跡で補完した値）」を分けて集計する。
"""
import json
import os as _os
_os.environ.setdefault("OMP_THREAD_LIMIT", "1")  # Tesseract のスレッド競合を防ぐ（16倍遅くなる）
import os
import sys
import time
from multiprocessing import Pool

import cv2
import numpy as np
import pytesseract
from scipy.optimize import linear_sum_assignment

sys.path.insert(0, os.path.dirname(__file__))
import synth_race as S  # noqa: E402

OUT = S.OUT
STEP = 2  # 10fps のうち 5fps を解析
WAKU_LAB = {}
for wk, bgr in S.WAKU_BGR.items():
    WAKU_LAB[wk] = cv2.cvtColor(np.uint8([[bgr]]), cv2.COLOR_BGR2LAB)[0, 0].astype(float)

OCR_CFG = "--psm 8 -c tessedit_char_whitelist=0123456789"


def ocr_digits(gray_patch, text_is_dark=None):
    """小さな数字パッチを OCR。戻り値: (int or None, 処理ms)。"""
    t0 = time.perf_counter()
    p = cv2.resize(gray_patch, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
    _, b = cv2.threshold(p, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if text_is_dark is None:
        h, w = b.shape
        text_is_dark = b[h // 4:3 * h // 4, w // 4:3 * w // 4].mean() > 127  # 中央が明るい→文字は暗い
    if not text_is_dark:
        b = 255 - b
    b = cv2.copyMakeBorder(b, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    s = pytesseract.image_to_string(b, config=OCR_CFG).strip()
    ms = (time.perf_counter() - t0) * 1000
    if s.isdigit() and 1 <= int(s) <= S.N:
        return int(s), ms
    return None, ms


def nearest_waku(bgr):
    lab = cv2.cvtColor(np.uint8([[bgr]]), cv2.COLOR_BGR2LAB)[0, 0].astype(float)
    return min(WAKU_LAB, key=lambda k: np.linalg.norm(WAKU_LAB[k] - lab))


def gt_bar_xy(trav, lane):
    lead = min(trav.max(), S.DIST)
    gap = np.minimum(lead - np.minimum(trav, S.DIST), S.BAR_SPAN)
    x = S.BAR_X0 + S.BAR_W - gap * S.BAR_SCALE
    y = S.BAR_Y0 + 20 + np.minimum(lane, 22) / 22 * (S.BAR_H - 40)
    return x, y, gap


# ---------------- 実験A: オーバーレイ ----------------
def analyze_overlay(frame):
    t0 = time.perf_counter()
    x0, y0 = S.BAR_X0 - 40, S.BAR_Y0
    roi = frame[y0:y0 + S.BAR_H, x0:x0 + S.BAR_W + 80]
    g = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    circles = cv2.HoughCircles(cv2.GaussianBlur(g, (3, 3), 0), cv2.HOUGH_GRADIENT, dp=1, minDist=9,
                               param1=120, param2=14, minRadius=12, maxRadius=18)
    dets = []
    ocr_ms = 0.0
    if circles is not None:
        for cx, cy, r in circles[0]:
            cx, cy = int(cx), int(cy)
            patch = roi[max(0, cy - 11):cy + 11, max(0, cx - 11):cx + 11]
            if patch.size == 0:
                continue
            ring = roi[max(0, cy - 9):cy + 10, max(0, cx - 9):cx + 10].reshape(-1, 3)
            # 塗り色 = 明るさの中央値付近の画素（文字を除く）
            fill = np.median(ring, axis=0)
            wk = nearest_waku(fill)
            num, ms = ocr_digits(cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY))
            ocr_ms += ms
            ok = num is not None and S.waku_of(num) == wk  # 枠色と馬番の整合
            dets.append(dict(x=cx + x0, y=cy + y0, waku=wk, num=num if ok else None, raw=num))
    # 残り距離テロップ
    tel = cv2.cvtColor(frame[40:110, 40:260], cv2.COLOR_BGR2GRAY)
    tp = cv2.resize(tel, None, fx=2, fy=2)
    _, tb = cv2.threshold(tp, 200, 255, cv2.THRESH_BINARY_INV)
    s = pytesseract.image_to_string(tb, config="--psm 7 -c tessedit_char_whitelist=0123456789m").strip().rstrip("m")
    togo = int(s) if s.isdigit() else None
    return dict(dets=dets, togo=togo, ms=(time.perf_counter() - t0) * 1000, ocr_ms=ocr_ms)


# ---------------- 実験B: 本映像のみ ----------------
def analyze_broadcast(frame):
    t0 = time.perf_counter()
    img = frame.copy()
    img[S.BAR_Y0 - 5:, :] = 0  # オーバーレイは使わない
    img[S.MM_Y0:S.MM_Y0 + S.MM_H, S.MM_X0:S.MM_X0 + S.MM_W] = 0
    img[30:120, 30:300] = 0
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    white = cv2.inRange(hsv, (0, 0, 200), (180, 45, 255))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(white)
    dets = []
    for i in range(1, n):
        x, y, w, h, a = stats[i]
        if h < 6 or w < 6 or not (0.8 <= w / h <= 1.8) or a / (w * h) < 0.55:
            continue
        patch = cv2.cvtColor(frame[y:y + h, x:x + w], cv2.COLOR_BGR2GRAY)
        num, _ = ocr_digits(patch, text_is_dark=True)
        dets.append(dict(x=x + w / 2, y=y + h / 2, h=h, num=num))
    return dict(dets=dets, ms=(time.perf_counter() - t0) * 1000)


def work(args):
    fi, frame = args
    return fi, analyze_overlay(frame), analyze_broadcast(frame)


def read_frames():
    cap = cv2.VideoCapture(os.path.join(OUT, "race.mp4"))
    fi = 0
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        if fi % STEP == 0:
            yield fi, fr
        fi += 1


def main():
    T = np.load(os.path.join(OUT, "truth.npz"))
    shots = json.load(open(os.path.join(OUT, "shots.json")))["shots"]
    nums = T["nums"]
    t_start = time.time()
    with Pool(4) as pool:
        res = sorted(pool.imap_unordered(work, read_frames(), chunksize=4), key=lambda r: r[0])
    wall = time.time() - t_start

    # ---- 実験A 集計 ----
    A = dict(frames=0, gt_icons=0, detected=0, ocr_id=0, ocr_correct=0, tracked_id=0, tracked_correct=0,
             gap_err_obs=[], gap_err_trk=[], lane_err=[], rank_ok_obs=0, rank_n_obs=0,
             rank_ok_all=0, rank_n_all=0, togo_ok=0, togo_n=0, ms=[], missing_frames_per_horse=np.zeros(S.N),
             overlay_off_frames=0)
    last = {}  # num -> (x, y, fi)
    for fi, ov, _ in res:
        trav, lane = T["trav"][fi], T["lane"][fi]
        if not T["overlay"][fi]:
            A["overlay_off_frames"] += 1
            continue
        A["frames"] += 1
        A["ms"].append(ov["ms"])
        gx, gy, ggap = gt_bar_xy(trav, lane)
        A["gt_icons"] += S.N
        lead_togo = max(0.0, S.DIST - trav.max())
        if ov["togo"] is not None:
            A["togo_n"] += 1
            A["togo_ok"] += abs(ov["togo"] - round(lead_togo)) <= 1
        dets = ov["dets"]
        # 検出と正解の対応付け（評価用のみ）
        if dets:
            C = np.array([[np.hypot(d["x"] - gx[j], d["y"] - gy[j]) for j in range(S.N)] for d in dets])
            ri, cj = linear_sum_assignment(C)
            gt_of = {r: c for r, c in zip(ri, cj) if C[r, c] < 8}
        else:
            gt_of = {}
        A["detected"] += len(gt_of)
        # 追跡: OCR で読めなかった検出を、同じ枠色で直前位置に最も近い馬に割り当てる（=推定）
        ids = [d["num"] for d in dets]
        used = {n for n in ids if n is not None}
        unk = [k for k, n in enumerate(ids) if n is None]
        cand = [n for n in nums if n not in used and n in last]
        if unk and cand:
            C2 = np.full((len(unk), len(cand)), 1e6)
            for a, k in enumerate(unk):
                for b, n in enumerate(cand):
                    if S.waku_of(n) == dets[k]["waku"]:
                        lx, ly, _ = last[n]
                        C2[a, b] = np.hypot(dets[k]["x"] - lx, dets[k]["y"] - ly)
            ra, cb = linear_sum_assignment(C2)
            for a, b in zip(ra, cb):
                if C2[a, b] < 80:
                    ids[unk[a]] = -int(cand[b])  # 負数 = 推定
        seen = set()
        for k, d in enumerate(dets):
            n = ids[k]
            if n is None:
                continue
            nn = abs(n)
            seen.add(nn)
            last[nn] = (d["x"], d["y"], fi)
            if k in gt_of:
                g = gt_of[k]
                correct = nums[g] == nn
                gap_m = (S.BAR_X0 + S.BAR_W - d["x"]) / S.BAR_SCALE
                if n > 0:
                    A["ocr_id"] += 1
                    A["ocr_correct"] += correct
                    if correct:
                        A["gap_err_obs"].append(abs(gap_m - ggap[g]))
                else:
                    A["tracked_id"] += 1
                    A["tracked_correct"] += correct
                    if correct:
                        A["gap_err_trk"].append(abs(gap_m - ggap[g]))
                if correct:
                    lane_m = (d["y"] - S.BAR_Y0 - 20) / (S.BAR_H - 40) * 22
                    A["lane_err"].append(abs(lane_m - min(lane[g], 22)))
        for j in range(S.N):
            if nums[j] not in seen:
                A["missing_frames_per_horse"][j] += 1
        # 順位: 認識できた馬の x 座標順 vs 正解順位（ペア単位の一致率）
        rec = [(d["x"], abs(ids[k])) for k, d in enumerate(dets) if ids[k] is not None]
        for a in range(len(rec)):
            for b in range(a + 1, len(rec)):
                ia, ib = rec[a][1] - 1, rec[b][1] - 1
                if abs(trav[ia] - trav[ib]) < 0.5:
                    continue  # 0.5m 未満は同着扱いで評価外
                pred = rec[a][0] > rec[b][0]
                A["rank_n_all"] += 1
                A["rank_ok_all"] += pred == (trav[ia] > trav[ib])

    # ---- 実験B 集計 ----
    B = {s: dict(frames=0, gt_visible=0, gt_visible_readable=0, dets=0, ocr_read=0, ocr_correct=0,
                 unique_correct=0, order_ok=0, order_n=0) for s in shots}
    B_ms = []
    lastseen = np.full(S.N, -1.0)
    gaps_unseen = []  # 各解析時点で「直近 3 秒以内に一度も読めていない馬」の割合
    for fi, _, bc in res:
        sname = shots[T["shot"][fi]]
        st = B[sname]
        st["frames"] += 1
        B_ms.append(bc["ms"])
        vis = T["cloth_vis"][fi]
        ch = T["cloth_h"][fi]
        box = T["cloth_box"][fi]
        sx = T["screen_x"][fi]
        onscreen = (box[:, 2] > 0) & (box[:, 0] < S.W) & (box[:, 1] < S.BAR_Y0 - 5) & (box[:, 3] > 0)
        visible = onscreen & (vis > 0.5)
        st["gt_visible"] += visible.sum()
        st["gt_visible_readable"] += (visible & (ch >= 12)).sum()
        correct_nums = set()
        for d in bc["dets"]:
            st["dets"] += 1
            if d["num"] is None:
                continue
            st["ocr_read"] += 1
            j = d["num"] - 1
            ok = visible[j] and box[j, 0] - 3 <= d["x"] <= box[j, 2] + 3 and box[j, 1] - 3 <= d["y"] <= box[j, 3] + 3
            st["ocr_correct"] += ok
            if ok:
                correct_nums.add(d["num"])
        st["unique_correct"] += len(correct_nums)
        for n in correct_nums:
            lastseen[n - 1] = T["t"][fi]
        if sname.startswith("side"):
            cn = sorted(correct_nums)
            for a in range(len(cn)):
                for b in range(a + 1, len(cn)):
                    ia, ib = cn[a] - 1, cn[b] - 1
                    if abs(T["trav"][fi][ia] - T["trav"][fi][ib]) < 0.5:
                        continue
                    st["order_n"] += 1
                    st["order_ok"] += (sx[ia] > sx[ib]) == (T["trav"][fi][ia] > T["trav"][fi][ib])
        gaps_unseen.append(float(((T["t"][fi] - lastseen) > 3.0).mean()))

    def pct(a, b):
        return round(100.0 * a / b, 1) if b else None

    summary = {
        "input": dict(frames_total=int(len(T["t"])), fps=S.FPS, analyzed_every=STEP, horses=S.N,
                      bitrate="H.264 4Mbps 1920x1080", wall_sec=round(wall, 1)),
        "A_overlay": {
            "analyzed_frames": A["frames"],
            "overlay_missing_frames(analyzed)": A["overlay_off_frames"],
            "icon_detection_rate_%": pct(A["detected"], A["gt_icons"]),
            "ocr_identified_%_of_icons": pct(A["ocr_id"], A["gt_icons"]),
            "ocr_id_precision_%": pct(A["ocr_correct"], A["ocr_id"]),
            "tracking_filled_%_of_icons": pct(A["tracked_id"], A["gt_icons"]),
            "tracking_id_precision_%": pct(A["tracked_correct"], A["tracked_id"]),
            "unidentified_%_of_icons": pct(A["gt_icons"] - A["ocr_id"] - A["tracked_id"], A["gt_icons"]),
            "gap_to_leader_abs_err_m_observed(median/p95)": [round(float(np.median(A["gap_err_obs"])), 2),
                                                               round(float(np.percentile(A["gap_err_obs"], 95)), 2)] if A["gap_err_obs"] else None,
            "gap_to_leader_abs_err_m_tracked(median/p95)": [round(float(np.median(A["gap_err_trk"])), 2),
                                                              round(float(np.percentile(A["gap_err_trk"], 95)), 2)] if A["gap_err_trk"] else None,
            "lane_abs_err_m(median/p95)": [round(float(np.median(A["lane_err"])), 2),
                                           round(float(np.percentile(A["lane_err"], 95)), 2)] if A["lane_err"] else None,
            "pairwise_order_accuracy_%": pct(A["rank_ok_all"], A["rank_n_all"]),
            "remaining_distance_telop_ocr_accuracy_%": pct(A["togo_ok"], A["togo_n"]),
            "remaining_distance_telop_read_%": pct(A["togo_n"], A["frames"]),
            "per_horse_unidentified_frames_%": {int(nums[j]): pct(A["missing_frames_per_horse"][j], A["frames"]) for j in range(S.N)},
            "cpu_ms_per_frame(median/p95, 1 core)": [round(float(np.median(A["ms"])), 1), round(float(np.percentile(A["ms"], 95)), 1)],
        },
        "B_broadcast_only": {
            s: {"frames": v["frames"],
                "visible_cloths_per_frame": round(v["gt_visible"] / v["frames"], 2) if v["frames"] else None,
                "readable_size_cloths_per_frame": round(v["gt_visible_readable"] / v["frames"], 2) if v["frames"] else None,
                "correctly_identified_horses_per_frame": round(v["unique_correct"] / v["frames"], 2) if v["frames"] else None,
                "identified_%_of_18": pct(v["unique_correct"], v["frames"] * S.N),
                "ocr_precision_%": pct(v["ocr_correct"], v["ocr_read"]),
                "pairwise_order_accuracy_%": pct(v["order_ok"], v["order_n"])}
            for s, v in B.items()
        },
        "B_horses_not_identified_within_last_3s_%(mean)": round(100 * float(np.mean(gaps_unseen)), 1),
        "B_cpu_ms_per_frame(median/p95, 1 core)": [round(float(np.median(B_ms)), 1), round(float(np.percentile(B_ms, 95)), 1)],
    }
    json.dump(summary, open(os.path.join(OUT, "results.json"), "w"), ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
