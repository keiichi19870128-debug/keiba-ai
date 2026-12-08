"""自作の検証素材（合成レース映像）を生成する。

- JRA の映像・音声・グラフィックは一切使っていない。コース形状は公表されている
  東京芝コースの周長・直線長（約 2083m / 525.9m）だけを使った簡略モデル。
- ここで作るレース展開は「画像認識の精度を測るための正解データ付きテスト素材」であり、
  実レースの補完や配信には使わない（使ってはいけない）。

出力 (out/):
  race.mp4        1920x1080 / 10fps / H.264 4Mbps（JRA 無料配信の最大 4Mbps に合わせて劣化させる）
  truth.npz       各フレーム・各馬の正解（走行距離、内外の位置、順位、ゼッケン可視率、bbox）
  shots.json      カメラ割り（どの時間帯がどのカメラか）
"""
import json
import math
import os
import subprocess
import sys

import cv2
import numpy as np

OUT = os.path.join(os.path.dirname(__file__), "out")
W, H = 1920, 1080
FPS = 10
N = 18
DIST = 1600.0
PERIM, STRAIGHT = 2083.0, 525.9
R = (PERIM - 2 * STRAIGHT) / (2 * math.pi)
FINISH_U = STRAIGHT - 60  # 内ラチ座標 u: 0=4角出口、ゴールは直線の終わり手前
START_U = (FINISH_U - DIST) % PERIM
# JRA の枠色（帽子の色）
WAKU_BGR = {1: (255, 255, 255), 2: (30, 30, 30), 3: (40, 40, 220), 4: (220, 90, 30),
            5: (40, 220, 240), 6: (60, 160, 40), 7: (30, 140, 250), 8: (190, 150, 250)}


def waku_of(num, n=N):
    # 18頭立て: 1-6枠は2頭、7・8枠は3頭
    table = [1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 7, 8, 8, 8]
    return table[num - 1]


def rail_point(u):
    """内ラチ上の点・外向き法線・カーブか否か。左回り（反時計回り, y 上向き）。"""
    u = u % PERIM
    L = STRAIGHT
    if u < L:  # ホームストレッチ（左→右）
        return np.array([u - L / 2, 0.0]), np.array([0.0, -1.0]), False
    u -= L
    if u < math.pi * R:
        a = -math.pi / 2 + u / R
        n = np.array([math.cos(a), math.sin(a)])
        return np.array([L / 2, R]) + R * n, n, True
    u -= math.pi * R
    if u < L:  # バックストレッチ
        return np.array([L / 2 - u, 2 * R]), np.array([0.0, 1.0]), False
    u -= L
    a = math.pi / 2 + u / R
    n = np.array([math.cos(a), math.sin(a)])
    return np.array([-L / 2, R]) + R * n, n, True


def simulate(seed=7):
    rng = np.random.default_rng(seed)
    dt = 1.0 / FPS
    early = rng.normal(0, 0.06, N)  # 先行力
    late = rng.normal(0, 0.06, N)  # 末脚
    stamina = rng.normal(0, 0.02, N)
    lane = np.sort(rng.uniform(0.5, 8, N))[rng.permutation(N)]
    lane = np.array([1.0 + 0.9 * i for i in range(N)])  # ゲート順に外へ
    lane_target = lane.copy()
    trav = np.zeros(N)
    ou = np.zeros(N)
    frames = []
    t = 0.0
    finished = np.full(N, np.nan)
    while np.isnan(finished).any() and t < 140:
        prog = np.clip(trav / DIST, 0, 1)
        acc = min(1.0, t / 4.0)
        base = 16.6 * acc
        late_phase = np.clip((prog - 0.62) / 0.38, 0, 1)
        early_phase = np.clip(1 - prog / 0.35, 0, 1)
        fatigue = np.clip((prog - 0.85) / 0.15, 0, 1) * (0.04 - stamina)
        ou += -0.5 * ou * dt + 0.02 * math.sqrt(dt) * rng.normal(size=N)
        v = base * (1 + early * early_phase + (0.07 + late) * late_phase - fatigue + ou)
        # 内外の位置取り: 道中は内に寄せ、直線では外へ持ち出す馬がいる
        for i in range(N):
            if rng.random() < 0.02:
                if prog[i] < 0.6:
                    lane_target[i] = max(0.8, lane_target[i] + rng.normal(-0.8, 1.0))
                else:
                    lane_target[i] = np.clip(lane_target[i] + rng.normal(1.0, 2.0), 0.8, 22)
        lane += np.clip(lane_target - lane, -0.6 * dt, 0.6 * dt)
        u_now = (START_U + trav) % PERIM
        for i in range(N):
            _, _, bend = rail_point(u_now[i])
            k = R / (R + lane[i]) if bend else 1.0  # 外を回るとロス
            if np.isnan(finished[i]):
                trav[i] += v[i] * dt * k
                if trav[i] >= DIST:
                    finished[i] = t
            else:
                trav[i] += v[i] * dt * 0.5
        frames.append((t, trav.copy(), lane.copy()))
        t += dt
    for _ in range(int(2 * FPS)):  # ゴール後 2 秒
        trav = trav + 8 * dt
        frames.append((t, trav.copy(), lane.copy()))
        t += dt
    return frames, finished


def shot_at(t, leader_togo):
    """カメラ割り。実際の中継を模して、ゲート正面→横移動→俯瞰→横移動→直線正面/横を切り替える。"""
    if t < 6:
        return "headon_gate"
    if leader_togo > 1150:
        return "side_tight"
    if leader_togo > 800:
        return "aerial"
    if leader_togo > 520:
        return "side_wide"
    if leader_togo > 260:
        return "headon_straight"
    return "side_tight"


def world_xy(u, lane):
    p, n, _ = rail_point(u)
    return p + n * lane


def draw_background(img, cam_shift, k, horizon):
    img[:] = (70, 140, 60)
    img[:horizon] = (90, 90, 95)  # スタンド/空
    # 芝目
    period = max(8, int(6 * k))
    off = int(cam_shift * k) % (2 * period)
    for x in range(-off, W, 2 * period):
        cv2.rectangle(img, (x, horizon), (x + period, H), (64, 132, 56), -1)


def draw_horse_side(img, idmask, hid, cx, gy, k, coat, silks, cap, num, facing=1):
    """横向きの馬。k=px/m。ゼッケン領域は idmask に (hid+1)+100 で書く。"""
    L, Hb = 2.3 * k, 0.9 * k
    body_c = (int(cx), int(gy - 1.25 * k))
    cv2.ellipse(img, body_c, (int(L / 2), int(Hb / 2)), 0, 0, 360, coat, -1)
    cv2.ellipse(idmask, body_c, (int(L / 2), int(Hb / 2)), 0, 0, 360, int(hid) + 1, -1)
    hx = int(cx + facing * 1.25 * k)
    cv2.line(img, (int(cx + facing * 0.9 * k), int(gy - 1.5 * k)), (hx, int(gy - 2.1 * k)), coat, max(1, int(0.35 * k)))
    cv2.circle(img, (hx, int(gy - 2.15 * k)), max(1, int(0.22 * k)), coat, -1)
    for dx in (-0.8, -0.5, 0.6, 0.85):
        x = int(cx + dx * k)
        cv2.line(img, (x, int(gy - 1.0 * k)), (x, int(gy)), coat, max(1, int(0.12 * k)))
        cv2.line(idmask, (x, int(gy - 1.0 * k)), (x, int(gy)), int(hid) + 1, max(1, int(0.12 * k)))
    jc = (int(cx + facing * 0.1 * k), int(gy - 2.05 * k))
    cv2.ellipse(img, jc, (int(0.28 * k) + 1, int(0.4 * k) + 1), 0, 0, 360, silks, -1)
    cv2.ellipse(idmask, jc, (int(0.28 * k) + 1, int(0.4 * k) + 1), 0, 0, 360, int(hid) + 1, -1)
    cv2.circle(img, (jc[0], int(jc[1] - 0.5 * k)), max(1, int(0.16 * k)), cap, -1)
    # ゼッケン（白地・黒数字）
    x0, y0 = int(cx - facing * 0.15 * k - 0.3 * k), int(gy - 1.55 * k)
    x1, y1 = int(x0 + 0.6 * k), int(y0 + 0.5 * k)
    if x1 - x0 >= 2:
        cv2.rectangle(img, (x0, y0), (x1, y1), (245, 245, 245), -1)
        cv2.rectangle(idmask, (x0, y0), (x1, y1), int(hid) + 101, -1)
        s = str(num)
        scale = 0.36 * k / 22.0
        if scale > 0.05:
            th = max(1, int(scale * 2.2))
            (tw, tht), _ = cv2.getTextSize(s, cv2.FONT_HERSHEY_DUPLEX, scale, th)
            cv2.putText(img, s, (int((x0 + x1 - tw) / 2), int((y0 + y1 + tht) / 2)),
                        cv2.FONT_HERSHEY_DUPLEX, scale, (10, 10, 10), th, cv2.LINE_AA)
    return (x0, y0, x1, y1)


def draw_horse_front(img, idmask, hid, cx, gy, k, coat, silks, cap):
    """正面（ゼッケンは見えない）。"""
    cv2.ellipse(img, (int(cx), int(gy - 1.25 * k)), (int(0.35 * k) + 1, int(0.5 * k) + 1), 0, 0, 360, coat, -1)
    cv2.rectangle(img, (int(cx - 0.2 * k), int(gy - 0.9 * k)), (int(cx + 0.2 * k), int(gy)), coat, -1)
    cv2.ellipse(img, (int(cx), int(gy - 2.0 * k)), (int(0.3 * k) + 1, int(0.4 * k) + 1), 0, 0, 360, silks, -1)
    cv2.circle(img, (int(cx), int(gy - 2.5 * k)), max(1, int(0.16 * k)), cap, -1)
    cv2.rectangle(idmask, (int(cx - 0.35 * k), int(gy - 2.5 * k)), (int(cx + 0.35 * k), int(gy)), int(hid) + 1, -1)


# ミニマップ（トラッキング風オーバーレイ）: 自作デザイン。JRA の実グラフィックとは異なる。
MM_X0, MM_Y0, MM_W, MM_H = 1240, 40, 640, 330
MM_SCALE = 0.62  # px/m


def mm_xy(xy):
    return (MM_X0 + MM_W / 2 + xy[0] * MM_SCALE, MM_Y0 + MM_H - 40 - xy[1] * MM_SCALE)


def draw_minimap(img, travs, lanes, nums):
    ov = img.copy()
    cv2.rectangle(ov, (MM_X0, MM_Y0), (MM_X0 + MM_W, MM_Y0 + MM_H), (25, 25, 25), -1)
    cv2.addWeighted(ov, 0.75, img, 0.25, 0, img)
    pts = [mm_xy(world_xy(u, 0)) for u in np.linspace(0, PERIM, 400)]
    cv2.polylines(img, [np.int32(pts)], True, (200, 200, 200), 1, cv2.LINE_AA)
    pts2 = [mm_xy(world_xy(u, 25)) for u in np.linspace(0, PERIM, 400)]
    cv2.polylines(img, [np.int32(pts2)], True, (120, 120, 120), 1, cv2.LINE_AA)
    order = np.argsort(travs)  # 後方の馬から描く（先頭が上に来る）
    for i in order:
        u = (START_U + min(travs[i], DIST + 30)) % PERIM
        x, y = mm_xy(world_xy(u, lanes[i]))
        wk = waku_of(nums[i])
        col = WAKU_BGR[wk]
        cv2.circle(img, (int(x), int(y)), 11, col, -1, cv2.LINE_AA)
        cv2.circle(img, (int(x), int(y)), 11, (0, 0, 0), 1, cv2.LINE_AA)
        txtc = (0, 0, 0) if wk in (1, 5, 8) else (255, 255, 255)
        s = str(nums[i])
        (tw, th), _ = cv2.getTextSize(s, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
        cv2.putText(img, s, (int(x - tw / 2), int(y + th / 2)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, txtc, 1, cv2.LINE_AA)


# 位置バー（先頭からの差を横軸に並べる形式）: 自作デザイン。
BAR_X0, BAR_Y0, BAR_W, BAR_H = 80, 900, 1760, 130
BAR_SPAN = 60.0  # 先頭から 60m までを表示
BAR_SCALE = BAR_W / BAR_SPAN  # px/m


def draw_posbar(img, travs, lanes, nums):
    ov = img.copy()
    cv2.rectangle(ov, (BAR_X0 - 40, BAR_Y0), (BAR_X0 + BAR_W + 40, BAR_Y0 + BAR_H), (25, 25, 25), -1)
    cv2.addWeighted(ov, 0.8, img, 0.2, 0, img)
    lead = min(travs.max(), DIST)
    for m in range(0, int(BAR_SPAN) + 1, 10):
        x = int(BAR_X0 + BAR_W - m * BAR_SCALE)
        cv2.line(img, (x, BAR_Y0 + 8), (x, BAR_Y0 + BAR_H - 8), (70, 70, 70), 1)
    for i in np.argsort(travs):
        gap = lead - min(travs[i], DIST)
        gap = min(gap, BAR_SPAN)
        x = BAR_X0 + BAR_W - gap * BAR_SCALE
        y = BAR_Y0 + 20 + min(lanes[i], 22) / 22 * (BAR_H - 40)  # 上=内、下=外
        wk = waku_of(nums[i])
        cv2.circle(img, (int(x), int(y)), 15, WAKU_BGR[wk], -1, cv2.LINE_AA)
        cv2.circle(img, (int(x), int(y)), 15, (200, 200, 200), 2, cv2.LINE_AA)
        txtc = (0, 0, 0) if wk in (1, 5, 8) else (255, 255, 255)
        s = str(nums[i])
        (tw, th), _ = cv2.getTextSize(s, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
        cv2.putText(img, s, (int(x - tw / 2), int(y + th / 2)), cv2.FONT_HERSHEY_SIMPLEX, 0.6, txtc, 2, cv2.LINE_AA)


def main(seed=7, out=OUT):
    os.makedirs(out, exist_ok=True)
    rng = np.random.default_rng(seed + 4)
    frames, finished = simulate(seed)
    nums = np.arange(1, N + 1)
    coats = [tuple(int(c) for c in rng.integers(20, 90, 3) * np.array([0.5, 0.8, 1.3]).clip(0, 2.5)) for _ in range(N)]
    palette = [(0, 0, 200), (200, 0, 0), (0, 160, 0), (0, 200, 220), (180, 0, 180), (240, 240, 240), (20, 20, 20), (0, 120, 255)]
    silks = [palette[int(rng.integers(0, len(palette)))] for _ in range(N)]  # 勝負服は重複あり
    T = len(frames)
    truth = dict(t=np.zeros(T), trav=np.zeros((T, N)), lane=np.zeros((T, N)), rank=np.zeros((T, N), int),
                 cloth_vis=np.zeros((T, N)), cloth_h=np.zeros((T, N)), cloth_box=np.zeros((T, N, 4)),
                 screen_x=np.full((T, N), np.nan), shot=np.zeros(T, int), overlay=np.zeros(T, bool))
    shot_names = ["headon_gate", "side_tight", "aerial", "side_wide", "headon_straight"]
    enc = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
                            "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast",
                            "-b:v", "4M", "-maxrate", "4M", "-bufsize", "8M", "-pix_fmt", "yuv420p",
                            os.path.join(out, "race.mp4")], stdin=subprocess.PIPE)
    cam_d = None
    img = np.zeros((H, W, 3), np.uint8)
    for fi, (t, trav, lane) in enumerate(frames):
        togo = DIST - trav
        leader_togo = togo.min()
        shot = shot_at(t, leader_togo)
        rank = np.empty(N, int)
        rank[np.argsort(-trav)] = np.arange(1, N + 1)
        idmask = np.zeros((H, W), np.int32)
        tgt = np.median(trav) * 0.5 + trav.max() * 0.5
        cam_d = tgt if cam_d is None else cam_d + 0.25 * (tgt - cam_d)
        boxes = np.zeros((N, 4))
        if shot.startswith("side") or shot == "aerial":
            f = {"side_tight": 2600, "side_wide": 1100, "aerial": 150}[shot]
            Dc = 45.0
            horizon = 380 if shot != "aerial" else 120
            draw_background(img, cam_d, f / Dc, horizon)
            cv2.line(img, (0, int(horizon + f * 4.0 / (Dc + 1))), (W, int(horizon + f * 4.0 / (Dc + 1))), (250, 250, 250), 3)
            order = np.argsort(lane)  # 内（遠い）から描く
            for i in order:
                z = Dc - lane[i] + 1
                k = f / z
                cx = W / 2 + (trav[i] - cam_d) * k
                gy = horizon + f * 4.0 / z + (0 if shot != "aerial" else (25 - lane[i]) * 18)
                if shot == "aerial":
                    k = 4.0
                    cx = W / 2 + (trav[i] - cam_d) * k
                if -200 < cx < W + 200:
                    boxes[i] = draw_horse_side(img, idmask, i, cx, gy, k, coats[i], silks[i], WAKU_BGR[waku_of(nums[i])], nums[i])
                    truth["screen_x"][fi, i] = cx
        else:
            # 正面カメラ: 横=内外、奥行=前後
            horizon = 420
            draw_background(img, 0, 3, horizon)
            cam_ahead = trav.max() + (25 if shot == "headon_straight" else 20)
            order = np.argsort(trav)
            for i in order:
                z = cam_ahead - trav[i] + 5
                k = 1600 / z
                cx = W / 2 + (lane[i] - 9) * k
                gy = horizon + 1600 * 1.5 / z
                draw_horse_front(img, idmask, i, cx, gy, k, coats[i], silks[i], WAKU_BGR[waku_of(nums[i])])
        overlay_on = not (52 <= t < 60)  # 仮定: オーバーレイが途中 8 秒消える（2023 年の報道で表示が消えた例あり）
        if overlay_on:
            draw_minimap(img, trav, lane, nums)
            draw_posbar(img, trav, lane, nums)
        # 実測と比較できるよう、残り距離テロップ（自作）
        cv2.putText(img, f"{max(0, leader_togo):.0f}m", (60, 90), cv2.FONT_HERSHEY_DUPLEX, 1.6, (255, 255, 255), 3)
        noisy = cv2.add(img, rng.normal(0, 4, img.shape).astype(np.int16).clip(0, 255).astype(np.uint8))
        enc.stdin.write(noisy.tobytes())
        for i in range(N):
            x0, y0, x1, y1 = boxes[i]
            area = max(0, (x1 - x0) * (y1 - y0))
            if area > 0:
                xs0, ys0, xs1, ys1 = [int(np.clip(v, 0, W if j % 2 == 0 else H)) for j, v in enumerate((x0, y0, x1, y1))]
                vis = (idmask[ys0:ys1, xs0:xs1] == i + 101).sum() / area
            else:
                vis = 0.0
            truth["cloth_vis"][fi, i] = vis
            truth["cloth_h"][fi, i] = y1 - y0
            truth["cloth_box"][fi, i] = boxes[i]
        truth["t"][fi] = t
        truth["trav"][fi] = trav
        truth["lane"][fi] = lane
        truth["rank"][fi] = rank
        truth["shot"][fi] = shot_names.index(shot)
        truth["overlay"][fi] = overlay_on
    enc.stdin.close()
    enc.wait()
    np.savez_compressed(os.path.join(out, "truth.npz"), nums=nums, waku=[waku_of(n) for n in nums],
                        finished=finished, **truth)
    json.dump({"shots": shot_names, "fps": FPS, "frames": T}, open(os.path.join(out, "shots.json"), "w"))
    print("frames", T, "duration", T / FPS, "winner", nums[np.nanargmin(finished)], "time", np.nanmin(finished))


if __name__ == "__main__":
    # 使い方: python synth_race.py [seed] [出力フォルダ]
    sd = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    od = sys.argv[2] if len(sys.argv) > 2 else OUT
    sys.exit(main(sd, od))
