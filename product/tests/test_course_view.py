"""コース図（東京）と、推定距離→コース座標の変換。"""
import numpy as np
import pytest

from rrs import pipeline as P
from rrs.course.courses import _db
from rrs.course.geometry import course_map
from rrs.jvdata.jvlink import JVLinkClient
from rrs.jvdata.mock import MockJVLink
from rrs.render.course_view import CourseRenderer
from rrs.render.renderer import RenderOptions, make_renderer
from rrs.store import Store


@pytest.fixture(scope="module")
def tokyo(tmp_path_factory):
    st = Store(tmp_path_factory.mktemp("c") / "t.sqlite3")
    P.sync(st, JVLinkClient(com=MockJVLink(), sid="UNKNOWN"), "20260101", "20260101")
    key = [r for r in st.races() if r["venue"] == "東京"][0]["key"]
    return P.prepare(st, P.Job(key))


def test_tokyo_lengths_match_published():
    cm, db = course_map("05"), _db()["05"]
    for letter, circ in db["turf"][0]["circ"].items():
        assert cm.turf_lines[letter].length == pytest.approx(circ, abs=0.5)
    assert cm.dirt_line.length == pytest.approx(db["dirt"]["circ"], abs=0.5)
    xy = cm.turf_lines["A"].xy
    area = 0.5 * np.sum(xy[:-1, 0] * xy[1:, 1] - xy[1:, 0] * xy[:-1, 1])
    assert area > 0                        # 左回り（反時計回り）
    assert cm.direction == "左"


def test_goal_and_start_points():
    ln = course_map("05").turf_lines["C"]
    g = ln.at_togo(0.0)
    ga = course_map("05").goal_xy                # A コースの線上のゴール点
    assert abs(g[0] - ga[0]) < 0.5               # 同じゴール線（正面直線に直角）の上
    assert np.hypot(*(g - ga)) == pytest.approx((2120.8 - 2083.1) / (2 * np.pi), abs=0.3)   # C は A の 6.0m 外
    # 2400m は一周 2120.8m の C コースで、ゴールの 279.2m 手前（正面直線上）から発走
    s = ln.at_togo(2400.0)
    assert np.allclose(s, ln.at_togo(2400.0 - ln.length), atol=0.6)
    assert np.hypot(*(s - g)) == pytest.approx(2400 - ln.length, abs=2.0)


def test_course_renderer_used_and_winner_at_goal(tokyo):
    facts, rec, r = tokyo
    assert isinstance(r, CourseRenderer) and r.letter == "C"
    win = [h for h in facts.horses if h.finish_pos == 1][0]
    i = rec.nums.index(win.umaban)
    d = rec.positions(win.finish_time)[i]
    assert d == pytest.approx(facts.distance, abs=0.5)
    p = r.line.at_togo(facts.distance - d)
    assert np.hypot(*(p - course_map("05").turf_lines["C"].at_togo(0.0))) < 1.0


@pytest.mark.parametrize("layout", ["landscape", "shorts"])
def test_no_overlap_and_inside_rails(tokyo, layout):
    facts, rec, _ = tokyo
    r = CourseRenderer(rec, RenderOptions.for_layout(layout, "pro"))
    n = len(r.nums)
    mins = []
    for t in np.arange(0, rec.end_time, 0.5):
        cam, D, lat = r._interp(r.cam, t), r._interp(r.D, t), r._interp(r.lat, t)
        assert lat.min() >= 0 and lat.max() <= r.track_w
        s = r._to_screen(r.line.at_togo(facts.distance - D, lat), cam)
        dd = np.hypot(s[:, None, 0] - s[None, :, 0], s[:, None, 1] - s[None, :, 1])
        dd[np.eye(n, dtype=bool)] = 1e9
        mins.append(dd.min() / r.icon_px)
    assert np.percentile(mins, 5) > 0.95 and min(mins) > 0.75


def test_frames_all_layouts(tokyo):
    _, rec, _ = tokyo
    for lay, ed in (("landscape", "pro"), ("shorts", "pro"), ("landscape", "free")):
        r = make_renderer(rec, RenderOptions.for_layout(lay, ed, highlight=rec.nums[:2]))
        for t in (r.t0, 0.0, rec.end_time / 2, rec.end_time + 1):
            im = r.frame(t)
            assert im.size == (r.W, r.H)
        a = np.asarray(im)[..., 3]
        assert (a == 0).mean() > 0.05           # 背景（コースの外）は透明


def test_line_view_still_available(tokyo):
    from rrs.render.renderer import Renderer
    _, rec, _ = tokyo
    r = make_renderer(rec, RenderOptions.for_layout("landscape", "pro", view="line"))
    assert type(r) is Renderer


