"""レース再現動画素材メーカー（試作 GUI）。ブラウザで開き、データを貼り付けて「動画を作成」を押すだけ。

起動:  python gui_app.py   →  http://127.0.0.1:5055/
- すべてこの PC 内で処理する（外部への送信なし）。
- 入力するのは「各馬の 200m ごとの区間ラップ」（必須）と「各ハロン棒での先頭とのタイム差」（任意・推奨）。
- 実データを使う場合は、その利用条件を利用者自身が確認すること（画面に明記）。
"""
import os
import threading
import time
import uuid

from flask import Flask, jsonify, render_template_string, request, send_from_directory

import lap_render as LRd

HERE = os.path.dirname(os.path.abspath(__file__))
OUTROOT = os.path.join(HERE, "gui_output")
app = Flask(__name__)
JOBS = {}

PAGE = r"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<title>レース再現動画素材メーカー（試作）</title>
<style>
body{font-family:"Noto Sans CJK JP",sans-serif;margin:0;background:#f4f5f2;color:#1c2420}
header{background:#1d3a2a;color:#fff;padding:14px 24px}
header h1{margin:0;font-size:22px} header p{margin:4px 0 0;font-size:13px;opacity:.85}
main{display:grid;grid-template-columns:minmax(560px,1fr) 1fr;gap:20px;padding:20px 24px}
section{background:#fff;border:1px solid #d8ddd5;border-radius:8px;padding:16px}
h2{font-size:16px;margin:0 0 10px}
label{display:block;font-size:13px;margin:8px 0 3px;font-weight:600}
input[type=text],input[type=number],select{width:100%;box-sizing:border-box;padding:6px;font-size:14px}
textarea{width:100%;box-sizing:border-box;height:200px;font-family:monospace;font-size:12px}
.row{display:grid;grid-template-columns:2fr 1fr 1fr 1fr;gap:10px}
.fmt label{display:inline-block;font-weight:400;margin-right:12px}
button{padding:9px 16px;font-size:14px;border-radius:6px;border:1px solid #1d3a2a;background:#fff;cursor:pointer;margin-right:6px}
button.primary{background:#1d3a2a;color:#fff}
.note{font-size:12px;color:#5b655f;line-height:1.6}
.warn{background:#fff6dc;border:1px solid #e7c96b;padding:8px;border-radius:6px;font-size:13px;margin:6px 0}
.err{background:#fde4e1;border:1px solid #e08a7d;padding:8px;border-radius:6px;font-size:13px;margin:6px 0}
.ok{background:#e3f2e5;border:1px solid #8cc497;padding:8px;border-radius:6px;font-size:13px;margin:6px 0}
progress{width:100%;height:16px}
img.preview{width:100%;border:1px solid #ccc;border-radius:4px;margin-top:8px}
table{border-collapse:collapse;font-size:12px;width:100%} td,th{border-bottom:1px solid #e3e6e1;padding:4px;text-align:left}
</style></head><body>
<header><h1>レース再現動画素材メーカー（試作）</h1>
<p>各馬の200mごとのラップから、レース展開の再現グラフィックを MP4・透過WebM・透過MOV で書き出します。JRAの映像・音声・画像は使いません。</p></header>
<main>
<section>
<h2>1. レース情報</h2>
<div class="row">
 <div><label>タイトル（動画内に表示）</label><input id="title" type="text" value=""></div>
 <div><label>競馬場</label><select id="venue"><option>合成コース</option><option>札幌</option><option>函館</option><option>福島</option><option>新潟</option><option>東京</option><option>中山</option><option>中京</option><option>京都</option><option>阪神</option><option>小倉</option></select></div>
 <div><label>芝/ダート</label><select id="surface"><option>芝</option><option>ダート</option></select></div>
 <div><label>距離(m)</label><input id="distance" type="number" value="2400" min="1000" max="3600" step="100"></div>
</div>
<label>出典・注記（動画の右下に表示）</label><input id="credit" type="text" value="">
<h2 style="margin-top:16px">2. データ（貼り付け）</h2>
<label>各馬の区間ラップ（必須）: 1行1頭「馬番,馬名,区間1,区間2,…」 秒・0.1秒単位。CSV / タブ区切り可</label>
<textarea id="laps" placeholder="1,馬名,12.6,11.2,11.8,..."></textarea>
<label>各ハロン棒での先頭とのタイム差（任意・推奨）: 1行1頭「馬番,差1,差2,…」</label>
<textarea id="diffs" style="height:120px" placeholder="1,0.3,0.5,..."></textarea>
<p class="note">先頭差を入れると、各棒の通過時刻が「先頭の時刻＋差」で決まり、区間ラップの丸め誤差が積み重なりません。</p>
<h2 style="margin-top:16px">3. 出力</h2>
<div class="fmt">
 <label><input type="checkbox" name="fmt" value="mp4" checked> MP4（背景あり）</label>
 <label><input type="checkbox" name="fmt" value="webm" checked> 透過WebM（VP9）</label>
 <label><input type="checkbox" name="fmt" value="mov_prores" checked> 透過MOV（ProRes 4444）</label>
 <label><input type="checkbox" name="fmt" value="mov_animation"> 透過MOV（QuickTime Animation）</label>
 <label><input type="checkbox" name="fmt" value="png_zip"> 透過PNG連番（zip）</label>
 <label><input type="checkbox" name="fmt" value="greenback_mp4"> グリーンバックMP4</label>
</div>
<div class="row" style="grid-template-columns:1fr 1fr 1fr 1fr">
 <div><label>解像度</label><select id="res"><option value="1920">1920×1080</option><option value="1280">1280×720</option></select></div>
 <div><label>フレームレート</label><select id="fps"><option>30</option><option>60</option></select></div>
 <div><label>書き出す範囲</label><select id="range"><option value="all">スタート〜ゴール</option><option value="last60">最後の60秒</option><option value="last30">最後の30秒</option><option value="test5">テスト用5秒</option></select></div>
 <div><label>補間方式</label><select id="method"><option value="M5">M5 順位整合（推奨）</option><option value="M3">M3 曲線補間</option><option value="M1">M1 線形</option></select></div>
</div>
<p class="note">実データを使う場合は、そのデータの利用条件（商用利用・動画への掲載の可否、出典表記）を必ず確認してください。本ツールは条件の確認を代行しません。</p>
<p><button onclick="loadSample()">合成サンプルを読み込む</button><button onclick="validate()">入力をチェック</button><button class="primary" onclick="run()">動画を作成</button></p>
</section>
<section>
<h2>チェック結果</h2><div id="check"><p class="note">「入力をチェック」または「動画を作成」で表示されます。</p></div>
<h2 style="margin-top:16px">書き出し</h2>
<progress id="prog" value="0" max="1"></progress><div id="stat" class="note"></div>
<div id="files"></div>
</section>
</main>
<script>
function payload(){return {title:title.value,venue:venue.value,surface:surface.value,distance:distance.value,credit:credit.value,
 laps:laps.value,diffs:diffs.value,formats:[...document.querySelectorAll('input[name=fmt]:checked')].map(e=>e.value),
 res:res.value,fps:fps.value,range:document.getElementById('range').value,method:method.value}}
async function post(url,body){const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});return r.json()}
async function loadSample(){const d=await (await fetch('/sample')).json();for(const k in d){const el=document.getElementById(k);if(el)el.value=d[k]}}
function showCheck(d){let h='';(d.errors||[]).forEach(e=>h+=`<div class="err">${e}</div>`);(d.warnings||[]).forEach(e=>h+=`<div class="warn">${e}</div>`);
 if(d.ok){h+=`<div class="ok">${d.summary}</div>`; if(d.table){h+='<table><tr><th>着</th><th>馬番</th><th>馬名</th><th>走破(秒)</th><th>上がり3F</th><th>最初の棒での順位</th></tr>';d.table.forEach(r=>h+=`<tr><td>${r[0]}</td><td>${r[1]}</td><td>${r[2]}</td><td>${r[3]}</td><td>${r[4]}</td><td>${r[5]}</td></tr>`);h+='</table>'}}
 check.innerHTML=h}
async function validate(){showCheck(await post('/validate',payload()))}
async function run(){const d=await post('/render',payload());showCheck(d);if(!d.ok)return;poll(d.job)}
async function poll(id){const d=await (await fetch('/status/'+id)).json();prog.value=d.progress;document.getElementById("stat").textContent=d.message;
 if(d.done){let h='';if(d.preview)h+=`<img class="preview" src="/files/${id}/${d.preview}">`;h+='<table><tr><th>ファイル</th><th>形式</th><th>透過</th><th>容量</th></tr>';
 d.files.forEach(f=>h+=`<tr><td><a href="/files/${id}/${f.name}" download>${f.name}</a></td><td>${f.desc}</td><td>${f.alpha}</td><td>${f.size}</td></tr>`);files.innerHTML=h+'</table>';return}
 setTimeout(()=>poll(id),700)}
</script></body></html>"""


def _race(p):
    meta = dict(title=p.get("title"), venue=p.get("venue"), surface=p.get("surface"), distance=p.get("distance"), credit=p.get("credit"))
    return LRd.build_race(meta, p.get("laps", ""), p.get("diffs", ""))


def _summary(race):
    import numpy as np
    T = LRd.pass_times(race)
    fin = T[:, -1]
    order = np.argsort(fin)
    first_rank = np.argsort(np.argsort(T[:, 0])) + 1
    rows = []
    for pos, i in enumerate(order):
        h = race["horses"][i]
        l3 = f"{sum(h['laps'][-3:]):.1f}"
        rows.append([pos + 1, h["num"], h.get("name", ""), f"{fin[i]:.1f}", l3, int(first_rank[i])])
    return f"{len(race['horses'])} 頭・{race['distance']}m・ハロン棒 {len(T[0])} 本分の通過時刻を読み取りました。", rows


@app.get("/")
def index():
    return render_template_string(PAGE)


@app.get("/sample")
def sample():
    race, _ = LRd.sample_race()
    laps, diffs = LRd.race_to_text(race)
    return jsonify(title=race["title"], venue="合成コース", surface="芝", distance=race["distance"], credit=race["credit"], laps=laps, diffs=diffs)


@app.post("/validate")
def validate():
    race, errors, warnings = _race(request.get_json())
    if errors:
        return jsonify(ok=False, errors=errors, warnings=warnings)
    s, rows = _summary(race)
    return jsonify(ok=True, errors=[], warnings=warnings, summary=s, table=rows)


@app.post("/render")
def render():
    p = request.get_json()
    race, errors, warnings = _race(p)
    if errors:
        return jsonify(ok=False, errors=errors, warnings=warnings)
    fmts = [f for f in p.get("formats", []) if f in LRd.FORMATS] or ["mp4"]
    job = uuid.uuid4().hex[:10]
    JOBS[job] = dict(progress=0.0, message="準備中…", done=False, files=[], preview=None)
    s, rows = _summary(race)

    def work():
        try:
            W = int(p.get("res", 1920))
            H = W * 9 // 16
            R = LRd.Renderer(race, W=W, H=H, fps=int(p.get("fps", 30)), method=p.get("method", "M5"))
            rng = p.get("range", "all")
            t_from = {"all": 0, "last60": R.end - 60, "last30": R.end - 30, "test5": R.end - 8}.get(rng, 0)
            t_to = R.end - 3 if rng == "test5" else None
            out = os.path.join(OUTROOT, job)
            t0 = time.time()

            def prog(x):
                JOBS[job]["progress"] = x
                el = time.time() - t0
                JOBS[job]["message"] = f"書き出し中… {x * 100:.0f}%（経過 {el:.0f} 秒）"
            files = R.render(out, formats=fmts, t_from=max(0, t_from), t_to=t_to, progress=prog)
            desc = {"mp4": "H.264 MP4", "greenback_mp4": "H.264 MP4（グリーンバック）", "webm": "WebM VP9+アルファ",
                    "mov_prores": "MOV ProRes 4444+アルファ", "mov_animation": "MOV QuickTime Animation+アルファ", "png_zip": "PNG連番+アルファ（zip）"}
            lst = []
            for k, name in files.items():
                path = os.path.join(out, name)
                size = f"{os.path.getsize(path) / 1e6:.1f}MB"
                alpha = "—"
                if k not in ("png_zip",):
                    c = LRd.check_file(path)
                    alpha = "あり（確認済み）" if c.get("transparent_px_pct", 0) > 50 else "なし"
                else:
                    alpha = "あり"
                lst.append(dict(name=name, desc=desc[k], alpha=alpha, size=size))
            JOBS[job].update(done=True, files=lst, preview="replay_preview.png" if os.path.exists(os.path.join(out, "replay_preview.png")) else None,
                             message=f"完了（{time.time() - t0:.0f} 秒）。実測 {R.stats['measured']} 馬・フレーム／推定 {R.stats['estimated']} 馬・フレーム")
        except Exception as e:  # noqa: BLE001
            JOBS[job].update(done=True, message=f"エラー: {e}")
    threading.Thread(target=work, daemon=True).start()
    return jsonify(ok=True, job=job, errors=[], warnings=warnings, summary=s, table=rows)


@app.get("/status/<job>")
def status(job):
    return jsonify(JOBS.get(job, dict(done=True, message="不明なジョブ", progress=0, files=[])))


@app.get("/files/<job>/<path:name>")
def files(job, name):
    return send_from_directory(os.path.join(OUTROOT, job), name, as_attachment=not name.endswith(".png"))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5055)), debug=False)
