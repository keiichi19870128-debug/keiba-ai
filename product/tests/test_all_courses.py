"""全 10 競馬場のコース図・走路・描画の検証。

- コース図: 一周距離（芝の各コース区分・ダート）、閉じていること、回り、最後の直線、ダートと芝の間隔
- 走路: JRA 公表のすべての発走距離（芝の内回り・外回り、ダート、コース区分 A〜D）について
  スタート地点がゴールから走破距離ちょうど手前にあること、途切れがないこと、ポケットがコースの外にあること
- 描画: 体験用の架空レース（10 場）で、横長・Shorts の全フレームが描けること、ゴールと走破距離の一致、
  馬番の重なり、柵の内側に収まること
"""
import numpy as np
import pytest

from rrs import pipeline as P
from rrs.course.courses import _db
from rrs.course.geometry import SHAPES, course_map
from rrs.jvdata.jvlink import JVLinkClient
from rrs.jvdata.mock import MockJVLink
from rrs.jvdata.records import track_detail
from rrs.render.course_view import CourseRenderer
from rrs.render.renderer import RenderOptions
from rrs.store import Store

VENUES = [f"{i:02d}" for i in range(1, 11)]


def _area(xy):
    return 0.5 * np.sum(xy[:-1, 0] * xy[1:, 1] - xy[1:, 0] * xy[:-1, 1])


def measured_straight(ln, published):
    """4 コーナーの一定半径の曲線が終わる点からゴールまでの距離（コース図から測る）。
    ゴールから逆にたどり、曲がり始め（緩和曲線）の後で曲率が一定になった点。"""
    s = np.arange(0, published + 400, 0.5)
    k = np.interp(np.mod(ln.goal_s - s, ln.length), ln.s, ln.curv)
    i0 = int(np.where(k > 2e-4)[0].min())
    for i in range(i0, len(s) - 8):
        if abs(k[i + 8] - k[i]) < 0.003 * k[i] and abs(k[i + 4] - k[i]) < 0.003 * k[i]:
            return float(s[i])
    return float("nan")


def official_starts():
    out = []
    for j, c in _db().items():
        for lay in c["turf"]:
            letters = list(lay["circ"]) or ["A"]
            for d in lay["starts"]:
                for letter in letters:
                    out.append((j, "芝", lay["loop"], d, letter))
        for d in c["dirt"]["starts"]:
            out.append((j, "ダ", "", d, "A"))
    return out


@pytest.mark.parametrize("jyo", VENUES)
def test_course_map_matches_published(jyo):
    cm, db = course_map(jyo), _db()[jyo]
    assert cm.solved["closure_err_m"] < 0.05
    layouts = {lay["loop"]: lay for lay in db["turf"] if lay["loop"] != "直線"}
    assert set(cm.loops) == set(layouts)
    for nm, lay in layouts.items():
        for letter, circ in lay["circ"].items():
            assert cm.turf[nm][letter].length == pytest.approx(circ, abs=0.5)
        # 最後の直線（A コース）が公表値と一致
        st = lay["straight"]["A"]
        assert measured_straight(cm.turf[nm]["A"], st) == pytest.approx(st, abs=1.5)
    assert cm.dirt_line.length == pytest.approx(db["dirt"]["circ"], abs=0.5)
    assert cm.checks["dirt_clearance_m"] >= 2.5            # ダートの外柵と芝の内柵が重ならない
    sign = 1 if SHAPES[jyo]["direction"] == "左" else -1
    for nm in cm.loops:
        assert sign * _area(cm.turf[nm]["A"].xy) > 0         # 左回り＝反時計回り、右回り＝時計回り
    assert sign * _area(cm.dirt_line.xy) > 0


@pytest.mark.parametrize("jyo", VENUES)
def test_goal_line_common(jyo):
    """どのコース区分・回り・ダートでも、ゴールは同じゴール線（正面直線に直角な線）の上。"""
    cm = course_map(jyo)
    g = cm.goal_xy
    base = cm.turf[cm.loops[0]]["A"]
    t = base.tan[int(np.argmin(np.hypot(*(base.xy - g).T)))]
    lines = [ln for nm in cm.loops for ln in cm.turf[nm].values()] + [cm.dirt_line]
    for ln in lines:
        p = ln.at_togo(0.0)
        assert abs(float(np.dot(p - g, t))) < 0.6


@pytest.mark.parametrize("jyo,surface,loop,dist,letter", official_starts())
def test_race_path_every_official_start(jyo, surface, loop, dist, letter):
    cm = course_map(jyo)
    path = cm.race_path(surface, letter, loop, dist)
    assert path.goal_s == pytest.approx(dist)
    # ゴール地点は、その回り・コース区分の距離測定線上のゴール
    goal = path.at_togo(0.0)
    if loop == "直線":
        ref = cm.line("芝", "A", "外").at_togo(0.0)
    else:
        ref = cm.line(surface, letter, loop).at_togo(0.0)
    assert np.hypot(*(goal - ref)) < 0.6
    # 途切れがない（0.5m 刻み）
    step = np.hypot(*np.diff(path.xy, axis=0).T)
    assert step.max() < 0.75
    assert path.length - path.goal_s == pytest.approx(260.0, abs=0.01)     # ゴール後も走れる
    w = cm.width(surface, letter, loop)
    start = path.at_togo(float(dist))
    if path.info["kind"] == "pocket":
        # ポケットのスタート地点はコースの外側（本線の距離測定線より外）にあり、本線へ接線方向に合流する
        G = cm.line(surface, letter, loop)
        i = int(np.argmin(np.hypot(*(G.xy - start).T)))
        assert float(np.dot(start - G.xy[i], G.nrm[i])) > 1.0
        jt = path.info["join_togo"]
        tp = path.at_togo(jt + 1.0) - path.at_togo(jt - 1.0)
        tl = G.at_togo(jt + 1.0) - G.at_togo(jt - 1.0)
        cosang = np.dot(tp, tl) / np.hypot(*tp) / np.hypot(*tl)
        assert cosang > 0.99
        # 合流点までの長さ＋合流点からゴールまで＝走破距離
        assert path.info["pocket"] + path.info["join_togo"] == pytest.approx(dist)
    if loop == "直線":
        assert path.info["kind"] == "straight"
        assert np.hypot(*(start - goal)) == pytest.approx(dist, abs=0.5)


def test_multi_lap_and_mixed_loops():
    cm = course_map("09")
    # 阪神 3200（外→内）: 最後の 1 周は内回り、その前は外回り
    p = cm.race_path("芝", "A", "内", 3200, "外")
    inner, outer = cm.line("芝", "A", "内"), cm.line("芝", "A", "外")
    q = p.at_togo(inner.length + 300.0)
    assert np.min(np.hypot(*(outer.xy - q).T)) < 0.6
    q2 = p.at_togo(500.0)
    assert np.min(np.hypot(*(inner.xy - q2).T)) < 0.6
    # 東京 3400（同じ回りを 1 周半以上）
    t = course_map("05")
    p = t.race_path("芝", "A", "", 3400)
    assert p.goal_s == pytest.approx(3400)


def test_track_codes_inner_outer():
    assert track_detail("19") == {"name": "右内→外", "direction": "右", "loop": "外", "first_loop": "内"}
    assert track_detail("20")["loop"] == "内" and track_detail("20")["first_loop"] == "外"
    assert track_detail("18")["loop"] == "外"
    assert track_detail("10")["name"] == "直線"


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    st = Store(tmp_path_factory.mktemp("a") / "t.sqlite3")
    P.sync(st, JVLinkClient(com=MockJVLink(), sid="UNKNOWN"), "20260101", "20260101")
    return st


def _race(st, venue):
    key = [r for r in st.races() if r["venue"] == venue][0]["key"]
    return P.prepare(st, P.Job(key))


@pytest.mark.parametrize("venue", ["札幌", "函館", "福島", "新潟", "東京", "中山", "中京", "京都", "阪神", "小倉"])
def test_render_every_venue(demo, venue):
    facts, rec, r = _race(demo, venue)
    assert isinstance(r, CourseRenderer)
    # 1 着馬は 1 着のタイムでちょうどゴール線上
    win = [h for h in facts.horses if h.finish_pos == 1][0]
    i = rec.nums.index(win.umaban)
    d = rec.positions(win.finish_time)[i]
    assert d == pytest.approx(facts.distance, abs=0.5)
    assert np.hypot(*(r.line.at_togo(facts.distance - d) - r.line.at_togo(0.0))) < 1.0
    for layout in ("landscape", "shorts"):
        rr = CourseRenderer(rec, RenderOptions.for_layout(layout, "pro", highlight=rec.nums[:1]))
        n = len(rr.nums)
        mins = []
        for t in np.arange(0, rec.end_time, 0.5):
            cam, D, lat = rr._interp(rr.cam, t), rr._interp(rr.D, t), rr._interp(rr.lat, t)
            assert lat.min() >= 0 and lat.max() <= rr.track_w               # 柵の内側
            s = rr._to_screen(rr.line.at_togo(facts.distance - D, lat), cam)
            dd = np.hypot(s[:, None, 0] - s[None, :, 0], s[:, None, 1] - s[None, :, 1])
            dd[np.eye(n, dtype=bool)] = 1e9
            mins.append(dd.min() / rr.icon_px)
        assert np.percentile(mins, 5) > 0.95 and min(mins) > 0.75
        for t in (rr.t0, 0.0, rec.end_time * 0.5, rec.end_time + 1):
            im = rr.frame(t)
            assert im.size == (rr.W, rr.H)


def test_eighteen_runners_kyoto(demo):
    """18 頭（京都の体験レース）でも重ならない。"""
    _, rec, _ = _race(demo, "京都")
    assert len(rec.nums) == 18


def test_parallel_export_same_frames(demo, tmp_path):
    """並列に描いても、順番に描いた場合と同じフレームになる（全体図の位置も含めて）。"""
    from concurrent.futures import ThreadPoolExecutor
    _, rec, _ = _race(demo, "中山")
    times = [10 + q / 30 for q in range(40)]
    a = CourseRenderer(rec, RenderOptions.for_layout("landscape", "pro"))
    seq = [np.asarray(a.frame(t)) for t in times]
    b = CourseRenderer(rec, RenderOptions.for_layout("landscape", "pro"))
    b.plan(times)
    with ThreadPoolExecutor(4) as ex:
        par = list(ex.map(lambda t: np.asarray(b.frame(t)), times))
    for x, y in zip(seq, par):
        assert np.array_equal(x, y)
