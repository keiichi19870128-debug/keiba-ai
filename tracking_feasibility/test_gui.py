"""GUI の通し試験: サーバーを起動 → ブラウザ（Chromium）で操作 → 書き出し → 画面を撮影。
さらに Chromium 上で透過 WebM を赤い背景の上で再生し、背景が透けて見えることを画素で確認する。
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
SHOT = os.path.join(HERE, "out", "gui")
PORT = 5077


def wait_server():
    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/", timeout=1)
            return
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    raise RuntimeError("server did not start")


def main():
    os.makedirs(SHOT, exist_ok=True)
    env = dict(os.environ, PORT=str(PORT))
    srv = subprocess.Popen([sys.executable, os.path.join(HERE, "gui_app.py")], env=env, cwd=HERE,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    result = {}
    try:
        wait_server()
        with sync_playwright() as p:
            b = p.chromium.launch(executable_path="/opt/pw-browsers/chromium")
            pg = b.new_page(viewport={"width": 1440, "height": 1000})
            pg.goto(f"http://127.0.0.1:{PORT}/")
            pg.screenshot(path=os.path.join(SHOT, "1_empty.png"), full_page=True)
            # 入力ミスの検出
            pg.fill("#laps", "1,テスト,12.5,11.0\n1,重複,12.6,11.1")
            pg.click("text=入力をチェック")
            pg.wait_for_selector(".err")
            result["error_messages"] = pg.locator(".err").all_inner_texts()
            pg.screenshot(path=os.path.join(SHOT, "2_input_error.png"), full_page=True)
            # サンプル → チェック
            pg.click("text=合成サンプルを読み込む")
            pg.wait_for_function("document.querySelector('#laps').value.length > 100")
            pg.click("text=入力をチェック")
            pg.wait_for_selector(".ok")
            result["check_summary"] = pg.locator(".ok").inner_text()
            # 全形式・テスト用 5 秒
            for v in ("mov_animation", "png_zip", "greenback_mp4"):
                pg.check(f"input[value={v}]")
            pg.select_option("#range", "test5")
            pg.click("text=動画を作成")
            pg.wait_for_selector("img.preview", timeout=600000)
            pg.wait_for_timeout(500)
            pg.screenshot(path=os.path.join(SHOT, "3_done.png"), full_page=True)
            result["files_table"] = pg.locator("#files table").inner_text()
            # 生成された WebM を Chromium で赤背景の上に再生し、透明部分が赤く見えるか
            href = pg.locator("#files a", has_text="webm").first.get_attribute("href")
            html = f"""<html><body style="margin:0;background:#ff0000">
            <video id=v src="http://127.0.0.1:{PORT}{href}" muted autoplay playsinline style="width:960px;height:540px"></video></body></html>"""
            pg2 = b.new_page(viewport={"width": 960, "height": 540})
            pg2.set_content(html)
            pg2.wait_for_function("document.getElementById('v').currentTime > 1.0", timeout=30000)
            pg2.evaluate("document.getElementById('v').pause()")
            path = os.path.join(SHOT, "4_webm_on_red.png")
            pg2.screenshot(path=path)
            from PIL import Image
            im = Image.open(path).convert("RGB")
            px = list(im.getdata())
            red = sum(1 for r, g, bl in px if r > 200 and g < 60 and bl < 60)
            result["chromium_webm_red_background_visible_pct"] = round(100 * red / len(px), 1)
            b.close()
    finally:
        srv.terminate()
    json.dump(result, open(os.path.join(SHOT, "gui_test.json"), "w"), ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
