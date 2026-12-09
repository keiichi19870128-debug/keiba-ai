"""取得（模擬 JV-Link）→ 保存 → 推定 → 描画 → 書き出し。全 10 競馬場。"""
import json
import subprocess

import numpy as np
import pytest

from rrs import pipeline as P
from rrs.course.courses import all_venues
from rrs.demo.synth import synth_race
from rrs.jvdata.jvlink import JVLinkClient, JVLinkError
from rrs.jvdata.mock import MockJVLink
from rrs.model.facts import from_records
from rrs.model.reconstruct import reconstruct
from rrs.jvdata import records as R
from rrs.render.export import check_alpha, encoders, render_files
from rrs.render.renderer import CREDIT, Renderer, RenderOptions
from rrs.store import Store


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    st = Store(tmp_path_factory.mktemp("d") / "t.sqlite3")
    n = P.sync(st, JVLinkClient(com=MockJVLink(), sid="UNKNOWN"), "20260101", "20260101")
    assert n["RA"] == 10
    return st


def test_all_ten_venues(store):
    assert {r["jyo"] for r in store.races()} == {f"{i:02d}" for i in range(1, 11)}
    assert len(all_venues()) == 10


def test_jvlink_errors_are_explained():
    c = JVLinkClient(com=MockJVLink(), sid="UNKNOWN")
    with pytest.raises(JVLinkError) as e:
        c.open("RACE", "20260101000000", 1)   # JVInit 前
    assert e.value.code == -201 and e.value.hint


def test_skip_other_record_kinds():
    other = [b"UM" + b" " * 100]
    c = JVLinkClient(com=MockJVLink(extra_files=[other]), sid="UNKNOWN")
    kinds = {r[:2] for r in c.fetch_race_period("20260101", "20260101")}
    assert kinds == {b"RA", b"SE"}


def test_store_keeps_best_data_kubun(tmp_path):
    _, _, _, ra, ses = synth_race(5, 1600, "05", "芝", "C", n=10)
    st = Store(tmp_path / "s.sqlite3")
    st.add_many([ra] + ses)
    worse = bytearray(ra)
    worse[2:3] = b"5"
    st.add_record(bytes(worse))
    assert st.races()[0]["data_kubun"] == "7"
    deleted = bytearray(ra)
    deleted[2:3] = b"0"
    st.add_record(bytes(deleted))
    assert st.count() == 0


@pytest.mark.parametrize("i", range(10))
def test_reconstruct_every_demo_race(store, i):
    key = store.races()[i]["key"]
    facts, rec, r = P.prepare(store, P.Job(key))
    # 公式の事実に合うこと: 1 着馬の走破タイムでゴール、先頭はハロンタイムどおり
    win = [h for h in facts.horses if h.finish_pos == 1][0]
    j = rec.nums.index(win.umaban)
    assert rec.pass_time(j, facts.distance) == pytest.approx(win.finish_time, abs=0.06)
    lp = facts.leader_pass
    for p, tp in zip(facts.poles, lp):
        # 公式記録は 0.1 秒単位。先頭のラップ合計と各馬の上がり3F の丸めが食い違う分（0.15 秒 ≒ 2.5m）まで許す
        assert rec.positions(tp).max() == pytest.approx(p, abs=2.5)
    for t in np.linspace(0, rec.end_time, 40):
        d = rec.positions(t)
        assert np.all(np.isfinite(d)) and d.min() >= -1e-6


def test_positions_monotonic(store):
    _, rec, _ = P.prepare(store, P.Job(store.races()[4]["key"]))
    ts = np.arange(0, rec.end_time, 0.2)
    D = np.array([rec.positions(t) for t in ts])
    assert np.all(np.diff(D, axis=0) >= -1e-6)


def test_accuracy_synthetic_guard():
    """推定精度の退行チェック（合成レース 4 本の中央値誤差 4m 以内）。"""
    errs = []
    for seed in range(4):
        t, trav, ft, ra, ses = synth_race(200 + seed, 2000, "06", "芝", "A", n=14)
        f = from_records(R.parse_ra(ra), [R.parse_se(s) for s in ses])
        rec = reconstruct(f)
        idx = [u - 1 for u in rec.nums]
        for tt in np.arange(1, ft.min(), 1.0):
            k = int(np.searchsorted(t, tt))
            errs += list(np.abs(rec.positions(tt) - trav[k, idx]))
    assert np.median(errs) < 4.0


def test_render_layouts_and_credit(store):
    _, rec, _ = P.prepare(store, P.Job(store.races()[0]["key"]))
    for lay, ed, size in (("landscape", "pro", (1920, 1080)), ("shorts", "pro", (1080, 1920)),
                          ("landscape", "free", (1280, 720)), ("shorts", "free", (720, 1280))):
        r = Renderer(rec, RenderOptions.for_layout(lay, ed, highlight=rec.nums[:2]))
        im = r.frame(rec.end_time / 2)
        assert im.size == size and im.mode == "RGBA"
        a = np.asarray(im)[..., 3]
        assert (a == 0).mean() > 0.5        # 背景は透明
    assert "JRA-VAN" in CREDIT and "推定" in CREDIT


@pytest.mark.skipif(not encoders(), reason="ffmpeg がない")
def test_export_formats_and_no_raw_data(store, tmp_path):
    key = store.races()[3]["key"]
    facts, rec, _ = P.prepare(store, P.Job(key))
    r = Renderer(rec, RenderOptions.for_layout("shorts", "pro"))
    files = render_files(r, tmp_path, ["mp4", "webm", "mov_animation"], "x", t_from=10, t_to=13)
    for f in files.values():
        p = tmp_path / f
        assert p.stat().st_size > 1000
        meta = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_format", "-of", "json", str(p)],
                                         capture_output=True, text=True).stdout)["format"].get("tags", {})
        text = json.dumps(meta, ensure_ascii=False)
        assert "出典" in text
        # 元データ（走破タイム・ラップ）が埋め込まれていないこと
        for h in facts.horses:
            if h.finish_time:
                assert R.fmt_time(h.finish_time) not in text
        assert not any(f"{x:.1f}" in text for x in facts.leader_laps)
    assert check_alpha(tmp_path / files["webm"])["transparent_pct"] > 50
    assert check_alpha(tmp_path / files["mov_animation"])["transparent_pct"] > 50


def test_free_edition_limits(store, tmp_path):
    _, rec, _ = P.prepare(store, P.Job(store.races()[3]["key"]))
    r = Renderer(rec, RenderOptions.for_layout("landscape", "free"))
    files = render_files(r, tmp_path, ["mp4", "mov_prores", "png_zip"], "y", t_from=0, t_to=1)
    assert set(files) == {"mp4"}
