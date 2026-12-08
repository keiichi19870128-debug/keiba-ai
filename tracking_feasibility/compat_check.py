"""書き出したファイルの互換性チェック（この環境でできる範囲）。

1. ffprobe でコンテナ・コーデック・プロファイル・画素形式・アルファ情報を確認
2. ffmpeg で実際にデコードし、透明画素があるか確認
3. 半透明画素の色から「ストレートアルファ」か「プリマルチプライド」かを判定
   （Final Cut Pro はストレートアルファを正しく扱うとの報告があるため確認する）
4. Chromium（ブラウザ / OBS のブラウザソースと同系統のエンジン）で再生できるか、WebM は背景が透けるか
主要な編集ソフト（Premiere Pro / DaVinci Resolve / Final Cut Pro / CapCut / YMM4 など）はこの環境に無いため、
公式資料・第三者情報による整理を報告書に記載し、実機確認は未実施と明記する。
"""
import json
import os
import subprocess
import sys

import numpy as np
from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))


def probe(path):
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
                                     capture_output=True, text=True).stdout)
    st = info["streams"][0]
    return dict(container=info["format"]["format_name"], codec=st["codec_name"], codec_tag=st.get("codec_tag_string"),
                profile=st.get("profile"), pix_fmt=st.get("pix_fmt"), alpha_mode=st.get("tags", {}).get("alpha_mode"),
                vendor=st.get("tags", {}).get("vendor_id"), size=f'{st["width"]}x{st["height"]}', fps=st.get("r_frame_rate"),
                duration_s=round(float(info["format"]["duration"]), 2), MB=round(int(info["format"]["size"]) / 1e6, 1),
                Mbps=round(int(info["format"]["bit_rate"]) / 1e6, 1))


def decode_alpha(path, t=60):
    dec = ["-c:v", "libvpx-vp9"] if path.endswith(".webm") else []
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", *dec, "-ss", str(t), "-i", path, "-frames:v", "1", "-f", "rawvideo",
                          "-pix_fmt", "rgba", "-"], capture_output=True).stdout
    a = np.frombuffer(raw, np.uint8).reshape(-1, 4)
    alpha = a[:, 3]
    semi = a[(alpha > 60) & (alpha < 200)]
    # 白い文字・輪の縁: ストレートなら RGB は 255 付近、プリマルチプライドなら alpha 付近まで暗くなる
    whiteish = semi[(semi[:, :3].min(1) > semi[:, 3])] if len(semi) else semi
    return dict(transparent_px_pct=round(100 * float((alpha < 10).mean()), 1),
                semi_px=int(len(semi)),
                straight_alpha_evidence=bool(len(whiteish) > 0),
                note="半透明画素の RGB が alpha 値より明るい画素がある → ストレートアルファ" if len(whiteish) else "判定不能")


def chromium_play(paths):
    out = {}
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path="/opt/pw-browsers/chromium")
        for path in paths:
            pg = b.new_page(viewport={"width": 960, "height": 540})
            pg.goto("file://" + os.path.dirname(path) + "/")
            pg.set_content(f"""<html><body style="margin:0;background:#ff0000">
              <video id=v src="file://{path}" muted autoplay playsinline style="width:960px;height:540px"></video></body></html>""")
            try:
                pg.wait_for_function("document.getElementById('v').currentTime > 1.0", timeout=15000)
                pg.evaluate("document.getElementById('v').pause()")
                shot = path + ".chromium.png"
                pg.screenshot(path=shot)
                from PIL import Image
                im = np.asarray(Image.open(shot).convert("RGB")).reshape(-1, 3)
                red = ((im[:, 0] > 200) & (im[:, 1] < 60) & (im[:, 2] < 60)).mean()
                out[os.path.basename(path)] = dict(plays=True, red_background_visible_pct=round(100 * float(red), 1))
                os.remove(shot)
            except Exception as e:  # noqa: BLE001
                err = pg.evaluate("(()=>{const v=document.getElementById('v');return v.error?v.error.code+':'+(v.error.message||''):'no error, not playing'})()")
                out[os.path.basename(path)] = dict(plays=False, error=str(err)[:120])
            pg.close()
        b.close()
    return out


def main(folder):
    files = sorted(f for f in os.listdir(folder) if f.endswith((".mp4", ".webm", ".mov")))
    res = {}
    for f in files:
        p = os.path.join(folder, f)
        res[f] = dict(probe=probe(p), decode=decode_alpha(p))
    res["chromium"] = chromium_play([os.path.join(folder, f) for f in files])
    json.dump(res, open(os.path.join(folder, "compat.json"), "w"), ensure_ascii=False, indent=1)
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "out", "lap_render"))
