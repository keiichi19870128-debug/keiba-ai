"""【開発者専用・製品には含めない】JRA「各馬ラップタイム」PDF から数値を読み取る検証用ツール。

用途: 製品（JV-Data のみで推定）の位置推定精度を、JRA が公表したトラッキング参考値と比べて検証するため。
- PDF・読み取り結果は開発者の手元（リポジトリ外）にのみ置き、公開・再配布・製品同梱はしない。
- 製品はこのツールを含まない（JRA-VAN 登録基準 6: JRA ホームページ等からのデータ取得機能を持たない）。
- PDF は人がブラウザで保存したものを渡す（このツールは通信しない）。

使い方: python jra_lap_ocr.py <PDFまたはページ画像jpg> <出力json>
"""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytesseract
from PIL import Image, ImageOps

LAP_RE = re.compile(r"^\d{2}\.\d$")
TIME_RE = re.compile(r"^(\d):(\d{2})\.(\d)\d?$")


def page_images(path):
    p = Path(path)
    if p.suffix.lower() != ".pdf":
        return [Image.open(p)]
    tmp = Path(tempfile.mkdtemp())
    subprocess.run(["pdfimages", "-j", "-f", "1", "-l", "1", str(p), str(tmp / "pg")], check=True)
    return [Image.open(sorted(tmp.glob("pg-*"))[0])]


def words(img, box, cfg):
    crop = ImageOps.autocontrast(img.crop(box))
    d = pytesseract.image_to_data(crop, lang="eng", config=cfg, output_type=pytesseract.Output.DICT)
    return [dict(x=d["left"][i] + box[0], y=d["top"][i] + box[1], w=d["width"][i], h=d["height"][i], t=d["text"][i].strip(), c=d["conf"][i])
            for i in range(len(d["text"])) if d["text"][i].strip()]


def ocr_digit_cell(img, box):
    """枠色の背景に白抜き/黒字の数字。しきい値を変えて複数回読み、候補を返す。"""
    import numpy as np
    base = img.crop(box).convert("L")
    if float(np.asarray(base).mean()) < 140:
        base = ImageOps.invert(base)
    out = []
    for th in (110, 140, 170, 200):
        crop = base.point(lambda v, th=th: 255 if v > th else 0)
        crop = ImageOps.expand(crop.resize((crop.width * 3, crop.height * 3)), border=20, fill=255)
        t = pytesseract.image_to_string(crop, lang="eng", config="--psm 7 -c tessedit_char_whitelist=0123456789").strip()
        if t.isdigit() and 1 <= int(t) <= 18:
            out.append(int(t))
    return out


def tsec(s):
    m = TIME_RE.match(s)
    return int(m.group(1)) * 60 + int(m.group(2)) + int(m.group(3)) / 10 if m else None


def parse(path):
    img = page_images(path)[0].convert("L")
    W, H = img.size
    sx = W / 3508
    ws = words(img, (int(400 * sx), int(380 * sx), int(3380 * sx), int(2400 * sx)),
               "--psm 11 -c tessedit_char_whitelist=0123456789.:")
    # 行にまとめる
    rows = []
    for w in sorted(ws, key=lambda w: w["y"]):
        if rows and abs(rows[-1][0]["y"] - w["y"]) < 25 * sx:
            rows[-1].append(w)
        else:
            rows.append([w])
    horses, halon = [], None
    for r in rows:
        r.sort(key=lambda w: w["x"])
        laps = [w for w in r if LAP_RE.match(w["t"]) and w["x"] < 2150 * sx]
        times = [w for w in r if TIME_RE.match(w["t"])]
        if len(laps) >= 5 and any(2150 * sx < w["x"] < 2450 * sx and w["t"][0].isdigit() and len(w["t"]) >= 5 for w in r):
            after = [w for w in r if w["x"] > 2250 * sx and LAP_RE.match(w["t"])]
            tm = [w for w in r if 2150 * sx < w["x"] < 2450 * sx and ":" in w["t"]]
            y0 = min(w["y"] for w in laps) - int(12 * sx)
            y1 = max(w["y"] + w["h"] for w in laps) + int(12 * sx)
            horses.append(dict(laps=[float(w["t"]) for w in laps], time=tsec(tm[0]["t"]) if tm else None,
                               rest=[w["t"] for w in after], y=(y0, y1), lap_x=[w["x"] for w in laps]))
        elif horses and r[0]["y"] > horses[-1]["y"][1]:
            if len(laps) >= 5 and not times and halon is None:
                halon = dict(laps=[float(w["t"]) for w in laps], cum=[])
            elif halon is not None and len(times) >= 5 and not halon["cum"]:
                halon["cum"] = [tsec(w["t"]) for w in times]
    # 着順・馬番（左端の 2 列）
    for k, h in enumerate(horses):
        y0, y1 = h["y"]
        h["umaban_cands"] = ocr_digit_cell(img, (int(222 * sx), y0, int(300 * sx), y1))
        from collections import Counter
        c = Counter(h["umaban_cands"]).most_common(1)
        h["umaban"] = c[0][0] if c else None
        h["rank"] = k + 1
        # 公式上がり3F は 走破タイムの右 4 つ目（前半3F, 1000m通過, 上がり4F, 上がり3F, 上がり2F）
        nums = [x for x in h["rest"]]
        h["l3f_official"] = float(nums[2]) if len(nums) >= 3 else None  # 前半3F, 上がり4F, 上がり3F（1000m通過は m:ss.s）
        h["l4f"] = float(nums[1]) if len(nums) >= 2 else None
        h["f3f"] = float(nums[0]) if nums else None
        del h["y"], h["lap_x"], h["rest"]
    # 候補から重複のない組合せに直す（多数決で決まらない行だけ、残りの番号から候補を選ぶ）
    used = [h["umaban"] for h in horses]
    for h in horses:
        if used.count(h["umaban"]) > 1 or h["umaban"] is None:
            free = [k for k in range(1, len(horses) + 1) if k not in used]
            pick = [c for c in h["umaban_cands"] if c in free]
            if len(free) == 1 or pick:
                h["umaban"] = pick[0] if pick else free[0]
                h["umaban_fixed"] = True
                used = [x["umaban"] for x in horses]
    return dict(source=str(Path(path).name), horses=horses, halon_official=halon)


def validate(d):
    msgs = []
    n = len(d["horses"][0]["laps"])
    for h in d["horses"]:
        if len(h["laps"]) != n:
            msgs.append(f"{h['rank']}着: ラップ数 {len(h['laps'])} != {n}")
        s = round(sum(h["laps"]), 1)
        if h["time"] is None or abs(s - h["time"]) > 0.35:
            msgs.append(f"{h['rank']}着: ラップ合計 {s} と走破タイム {h['time']} の差が大きい")
        if h["l3f_official"] is not None and abs(sum(h["laps"][-3:]) - h["l3f_official"]) > 0.35:
            msgs.append(f"{h['rank']}着: 最後3ラップ合計 {sum(h['laps'][-3:]):.1f} と上がり3F {h['l3f_official']} の差が大きい")
    nums = [h["umaban"] for h in d["horses"]]
    if None in nums or len(set(nums)) != len(nums):
        msgs.append(f"馬番の読み取りに問題: {nums}")
    if d["halon_official"] and len(d["halon_official"]["laps"]) != n:
        msgs.append("公式ハロンタイムの個数が合わない")
    return msgs


def apply_overrides(d, path):
    """目視確認した訂正（OCR が誤った箇所だけ）を当てる。訂正ファイルは PDF の画像を見て人が作る。"""
    if not path or not Path(path).exists():
        return d
    ov = json.loads(Path(path).read_text())
    if "umaban_by_rank" in ov:
        for h, u in zip(d["horses"], ov["umaban_by_rank"]):
            h["umaban"] = u
    for k, v in ov.get("horse_fields", {}).items():
        d["horses"][int(k) - 1].update(v)
    if "halon_official" in ov:
        d["halon_official"] = ov["halon_official"]
    d["overrides"] = ov
    return d


if __name__ == "__main__":
    d = parse(sys.argv[1])
    d = apply_overrides(d, sys.argv[3] if len(sys.argv) > 3 else None)
    d["checks"] = validate(d)
    Path(sys.argv[2]).write_text(json.dumps(d, ensure_ascii=False, indent=1))
    print(json.dumps(dict(n=len(d["horses"]), checks=d["checks"], halon=d["halon_official"],
                          first=d["horses"][0]), ensure_ascii=False))
