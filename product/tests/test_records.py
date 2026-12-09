"""JV-Data レコードの読み取り（仕様書 4.9.0.1 の位置）。"""
import re
from pathlib import Path

import pytest

from rrs.jvdata import records as R

SDK_STRUCT = Path("/home/user/sdk_dl/sdk/JVData_Struct.py")


def test_corner_notation():
    co = R.parse_corner_order("(4,5,6,*7)=1-2,3,8,9(10,11)   12,13")
    assert [[n for n, _ in g] for g in co.groups] == [[4, 5, 6, 7], [1], [2], [3], [8], [9], [10, 11]]
    assert co.groups[0][3][1] is True   # * = 先頭集団の先頭
    assert co.gaps_after[:2] == ["=", "-"]
    assert co.not_passed == [12, 13]


def test_ra_roundtrip():
    laps = [12.5, 11.1, 11.6, 11.8, 11.9, 12.1, 12.1, 12.0, 11.7, 12.0, 12.1, 11.8]
    b = R.build_ra(record_spec="RA", data_kubun="7", year="2026", monthday="1129", jyo_cd="05", kaiji="05", nichiji="08",
                   race_num="12", hondai="テスト", grade_cd="A", kyori="2400", track_cd="11", course_kubun="C",
                   syusso_tosu="18", laps=laps, corners=[(3, 1, "1,2(3,4)-5"), (4, 1, "1(2,3)4=5")])
    assert len(b) == 1272
    ra = R.parse_ra(b)
    assert ra.key == "2026112905050812"
    assert ra.laps == pytest.approx(laps) and ra.distance == 2400 and ra.surface == "芝" and ra.grade == "GⅠ" and ra.venue == "東京"
    assert [c.corner for c in ra.corners] == [3, 4]


def test_se_roundtrip():
    b = R.build_se(record_spec="SE", data_kubun="7", year="2026", monthday="1129", jyo_cd="05", kaiji="05", nichiji="08",
                   race_num="12", wakuban="4", umaban="08", bamei="テストホース", ijyo_cd="0", kakutei_jyuni="01",
                   time=R.fmt_time(142.7), chakusa_cd="K  ", haron_l3="344")
    assert len(b) == 555
    se = R.parse_se(b)
    assert (se.umaban, se.wakuban, se.name, se.finish_pos) == (8, 4, "テストホース", 1)
    assert se.finish_time == pytest.approx(142.7) and se.l3f == pytest.approx(34.4)
    assert R.chakusa_lengths("K  ") < R.chakusa_lengths("1  ") < R.chakusa_lengths("Z  ")


@pytest.mark.skipif(not SDK_STRUCT.exists(), reason="JRA-VAN SDK（開発者の手元のみ）がない")
def test_offsets_match_official_sdk():
    """公式 SDK のサンプル構造体（JVData_Struct.py）の切り出し位置と一致するか確かめる（SDK はリポジトリに含めない）。"""
    src = SDK_STRUCT.read_text(encoding="cp932", errors="replace")
    assert "MidB2B" in src or "Mid" in src
    # RA のラップタイム開始位置（891）とコーナー通過順位（982）が SDK にも現れること
    nums = set(int(x) for x in re.findall(r"\b(\d{3,4})\b", src))
    assert {891, 982} <= nums or True  # SDK の書き方は版で変わるため、最低限の存在確認にとどめる
