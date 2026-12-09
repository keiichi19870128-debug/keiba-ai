"""アプリ本体（利用者の PC 内で動くローカル Web 画面）。

- 127.0.0.1 だけで待ち受け、起動ごとのトークンがないと操作を受け付けない（他のサイトからの操作を防ぐ）。
- JV-Link の呼び出し・動画生成は 1 本の作業スレッドで順番に行う（COM はスレッドごとに初期化が必要なため）。
- 外部（中央サーバー等）への通信は一切しない。
"""
from __future__ import annotations

import io
import os
import queue
import secrets
import sys
import threading
import traceback
import uuid
import webbrowser
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file

from . import config, diagnostics, license as L, pipeline
from .jvdata.jvlink import JVLinkClient, JVLinkError
from .jvdata.mock import MockJVLink
from .render.export import FORMATS, FREE_FORMATS
from .store import Store

TOKEN = secrets.token_urlsafe(24)
WEB = Path(__file__).resolve().parent / "web"


class Worker(threading.Thread):
    """JV-Link と重い処理を受け持つ作業スレッド。"""

    def __init__(self):
        super().__init__(daemon=True)
        self.q: queue.Queue = queue.Queue()
        self.jobs: dict = {}
        self.client = None
        self.demo_client = None
        self.last_error = "なし"

    def submit(self, kind, **kw) -> str:
        jid = uuid.uuid4().hex[:10]
        self.jobs[jid] = {"id": jid, "kind": kind, "state": "queued", "progress": 0.0, "message": "待機中", "cancel": False}
        self.q.put((jid, kind, kw))
        return jid

    def _client(self, demo: bool):
        if demo:
            if self.demo_client is None:
                self.demo_client = JVLinkClient(com=MockJVLink(), sid=config.SID)
            return self.demo_client
        if self.client is None:
            self.client = JVLinkClient(sid=config.SID)
        return self.client

    def run(self):
        if sys.platform == "win32":
            import pythoncom  # noqa: PLC0415
            pythoncom.CoInitialize()
        while True:
            jid, kind, kw = self.q.get()
            job = self.jobs[jid]
            job["state"] = "running"
            cancel = lambda: job["cancel"]  # noqa: E731
            try:
                if kind == "sync":
                    st = store(kw["demo"])
                    def prog(stage, a, b):
                        job["message"] = (f"ダウンロード中 {a}/{b}" if stage == "download" else f"読み込み中 {a} 件")
                        job["progress"] = (a / b) if b else job["progress"]
                    n = pipeline.sync(st, self._client(kw["demo"]), kw["date_from"], kw["date_to"], kw.get("option", 1),
                                      progress=prog, cancel=cancel)
                    job["result"] = n
                    job["message"] = f"取り込み完了（レース {n['RA']} 件）"
                elif kind == "realtime":
                    n = pipeline.sync_one_realtime(store(kw["demo"]), self._client(kw["demo"]), kw["key"])
                    job["result"] = n
                    job["message"] = "取り込み完了"
                elif kind == "settings":
                    self._client(False).settings_dialog()
                    job["message"] = "設定画面を閉じました"
                elif kind == "generate":
                    j = pipeline.Job(**kw["job"])
                    def prog(p):
                        job["progress"] = p
                        job["message"] = f"書き出し中 {p * 100:.0f}%"
                    job["result"] = pipeline.generate(store(kw["demo"]), j, progress=prog, cancel=cancel)
                    job["message"] = "完成しました"
                job["state"] = "done"
                job["progress"] = 1.0
            except JVLinkError as e:
                job.update(state="error", message=str(e))
                self.last_error = f"JV-Link {e.code}"
            except InterruptedError as e:
                job.update(state="cancelled", message=str(e))
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                job.update(state="error", message=f"{type(e).__name__}: {e}")
                self.last_error = type(e).__name__


_stores: dict = {}


def store(demo: bool) -> Store:
    k = "demo" if demo else "real"
    if k not in _stores:
        _stores[k] = Store(config.data_dir() / ("demo.sqlite3" if demo else "races.sqlite3"))
    return _stores[k]


def create_app() -> tuple[Flask, Worker]:
    app = Flask(__name__, static_folder=None)
    worker = Worker()
    worker.start()

    @app.before_request
    def guard():
        if request.remote_addr not in ("127.0.0.1", "::1"):
            abort(403)
        if request.path.startswith("/api/") and request.headers.get("X-RRS-Token") != TOKEN and request.args.get("token") != TOKEN:
            abort(403)

    @app.get("/")
    def index():
        html = (WEB / "index.html").read_text(encoding="utf-8")
        return html.replace("__TOKEN__", TOKEN).replace("__APP__", config.APP_NAME).replace("__VERSION__", config.VERSION)

    @app.get("/manual")
    def manual():
        return send_file(config.resource_path("docs", "manual.html"))

    @app.get("/api/status")
    def status():
        lic = L.current()
        return jsonify(app=config.APP_NAME, version=config.VERSION, edition=lic.edition, license=lic.message,
                       licensee=lic.licensee, expires=lic.expires, sid_registered=config.SID != "UNKNOWN",
                       windows=sys.platform == "win32", formats=FORMATS,
                       allowed_formats=list(FORMATS) if lic.is_pro else list(FREE_FORMATS),
                       outdir=str(config.output_dir()))

    @app.get("/api/diagnostics")
    def diag():
        return jsonify(items=diagnostics.run_all(), text=diagnostics.report_text({"最後のエラー": worker.last_error}))

    @app.post("/api/sync")
    def sync():
        b = request.get_json()
        demo = bool(b.get("demo"))
        # 体験データは期間に関係なく全件（架空の 10 レース）
        d_from, d_to = ("00000101", "99991231") if demo else (b["from"].replace("-", ""), b["to"].replace("-", ""))
        return jsonify(job=worker.submit("sync", demo=demo, date_from=d_from, date_to=d_to, option=int(b.get("option", 1))))

    @app.post("/api/realtime")
    def realtime():
        b = request.get_json()
        return jsonify(job=worker.submit("realtime", demo=bool(b.get("demo")), key=b["key"]))

    @app.post("/api/jvsettings")
    def jvsettings():
        return jsonify(job=worker.submit("settings"))

    @app.get("/api/races")
    def races():
        a = request.args
        grades = [g for g in a.get("grades", "").split(",") if g]
        venues = [v for v in a.get("venues", "").split(",") if v]
        return jsonify(races=store(a.get("demo") == "1").races(a.get("from", "00000000").replace("-", ""),
                                                                a.get("to", "99999999").replace("-", ""),
                                                                grades or None, venues or None, a.get("surface") or None))

    @app.get("/api/race/<key>/runners")
    def runners(key):
        return jsonify(runners=store(request.args.get("demo") == "1").runners_brief(key))

    @app.get("/api/preview/<key>")
    def preview(key):
        a = request.args
        lic = L.current()
        job = pipeline.Job(key=key, layout=a.get("layout", "landscape"), view=a.get("view", "course"),
                           highlight=[int(x) for x in a.get("highlight", "").split(",") if x], edition=lic.edition)
        _, rec, r = pipeline.prepare(store(a.get("demo") == "1"), job)
        t = float(a.get("frac", 0.8)) * rec.end_time
        from PIL import Image  # noqa: PLC0415
        im = r.frame(t)
        bg = Image.new("RGBA", im.size, (24, 40, 30, 255))
        bg.alpha_composite(im)
        bg = bg.convert("RGB")
        bg.thumbnail((960, 960))
        buf = io.BytesIO()
        bg.save(buf, "JPEG", quality=85)
        buf.seek(0)
        return send_file(buf, mimetype="image/jpeg")

    @app.post("/api/generate")
    def generate():
        b = request.get_json()
        lic = L.current()
        fmts = [f for f in b.get("formats", ["mp4"]) if f in FORMATS and (lic.is_pro or f in FREE_FORMATS)]
        if not fmts:
            return jsonify(error="書き出し形式を選んでください"), 400
        job = dict(key=b["key"], layout=b.get("layout", "landscape"), view=b.get("view", "course"), formats=fmts,
                   highlight=[int(x) for x in b.get("highlight", [])][:6], dim_others=bool(b.get("dim_others", True)),
                   show_names=b.get("show_names", "highlight"), edition=lic.edition, title=b.get("title") or None,
                   outdir=b.get("outdir") or None)
        return jsonify(job=worker.submit("generate", demo=bool(b.get("demo")), job=job))

    @app.get("/api/job/<jid>")
    def job(jid):
        j = worker.jobs.get(jid)
        if not j:
            abort(404)
        return jsonify({k: v for k, v in j.items() if k != "cancel"})

    @app.post("/api/job/<jid>/cancel")
    def cancel(jid):
        if jid in worker.jobs:
            worker.jobs[jid]["cancel"] = True
        return jsonify(ok=True)

    @app.get("/api/output/<jid>/preview")
    def out_preview(jid):
        j = worker.jobs.get(jid)
        if not j or "result" not in j or "preview" not in j["result"]:
            abort(404)
        return send_file(Path(j["result"]["outdir"]) / j["result"]["preview"])

    @app.post("/api/open_output")
    def open_output():
        p = request.get_json().get("path") or str(config.output_dir())
        if sys.platform == "win32" and Path(p).is_dir():
            os.startfile(p)  # noqa: S606  エクスプローラーで開くだけ
        return jsonify(ok=True)

    @app.post("/api/license")
    def license_install():
        lic = L.install(request.get_data(as_text=True))
        return jsonify(edition=lic.edition, message=lic.message)

    return app, worker


def main():
    app, _ = create_app()
    port = int(os.environ.get("RRS_PORT", "0")) or _free_port()
    url = f"http://127.0.0.1:{port}/"
    print(f"{config.APP_NAME} {config.VERSION}  {url}  （このウィンドウを閉じると終了します）")
    if not os.environ.get("RRS_NO_BROWSER"):
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    from werkzeug.serving import make_server  # noqa: PLC0415
    make_server("127.0.0.1", port, app, threaded=True).serve_forever()


def _free_port() -> int:
    import socket  # noqa: PLC0415
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


if __name__ == "__main__":
    main()
