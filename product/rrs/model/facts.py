"""JV-Data のレース情報（RA）と馬毎レース情報（SE）から、位置推定に使う「事実」をまとめる。

どの値が公式の記録（実測）で、どの値が本ソフトの仮定かをここで区別する。
- 公式記録: 先頭馬のハロンタイム、各馬の走破タイム・着差・上がり3F、コーナー通過順（順序と集団・差の記号）
- 仮定: 着差の馬身換算（アタマ・クビ・ハナ）、通過順の記号の馬身換算、コーナー位置（courses.py）
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from ..course.courses import CourseInfo, course_info
from ..jvdata.records import RaceRecord, RunnerRecord, track_detail

LEN_M = 2.4  # 1 馬身 ≈ 2.4m（一般的な換算。仮定）
# 通過順の記号 → 前の馬との差（馬身）の代表値（仮定）。"(" は同じ集団の中
SYMBOL_LEN = {"(": 0.4, ",": 1.5, "": 1.5, "-": 3.5, "=": 6.0}


def poles(distance: int) -> np.ndarray:
    first = distance % 200 or 200
    return np.arange(first, distance + 1, 200, dtype=float)


@dataclass
class Horse:
    umaban: int
    wakuban: int
    name: str
    finish_pos: int | None
    finish_time: float | None      # 公式
    l3f: float | None              # 公式（上がり3F）
    margin_cum_len: float | None   # 1 着馬からの着差の累計（馬身）。アタマ等の換算は仮定
    anomaly: str = ""

    @property
    def finished(self) -> bool:
        return self.finish_time is not None and self.anomaly not in ("出走取消", "発走除外", "競走除外", "競走中止")


@dataclass
class CornerFact:
    corner: int
    togo: float                    # 推定（courses.py）
    order: list                    # 先頭からの馬番
    gap_len: dict                  # 馬番 → 先頭からの差（馬身、記号から換算＝仮定）
    pair_symbols: list             # 隣り合う 2 頭の間の記号


@dataclass
class RaceFacts:
    key: str
    title: str
    date: str
    venue: str
    surface: str
    distance: int
    course: CourseInfo | None
    grade: str
    leader_laps: np.ndarray        # 公式（先頭馬）
    horses: list
    corners: list = field(default_factory=list)
    direction: str = ""
    going: str = ""

    @property
    def poles(self) -> np.ndarray:
        return poles(self.distance)

    @property
    def leader_pass(self) -> np.ndarray:
        return np.round(np.cumsum(self.leader_laps), 1)

    def runners(self):
        return [h for h in self.horses if h.finished]


def corner_from_groups(groups, gaps, togo, corner):
    order, syms = [], []
    for gi, g in enumerate(groups):
        for k, (num, _lead) in enumerate(g):
            if order:
                syms.append("(" if k > 0 else (gaps[gi - 1] if gi - 1 < len(gaps) else ","))
            order.append(num)
    gap, cum = {}, 0.0
    for k, num in enumerate(order):
        if k:
            cum += SYMBOL_LEN.get(syms[k - 1], 1.5)
        gap[num] = cum
    return CornerFact(corner, togo, order, gap, syms)


def from_records(ra: RaceRecord, ses: list[RunnerRecord]) -> RaceFacts:
    td = track_detail(ra.track_cd)
    surface = ra.surface or "芝"
    ci = course_info(ra.jyo_cd, surface, ra.distance, ra.course_kubun, "直線" if td["name"] == "直線" else td["loop"],
                     td.get("first_loop", ""))
    horses = []
    ses = sorted(ses, key=lambda s: (s.finish_pos or 99, s.umaban))
    cum = 0.0
    for s in ses:
        if s.finish_pos and s.finish_pos > 1 and s.margin_lengths is not None:
            cum += s.margin_lengths
        horses.append(Horse(s.umaban, s.wakuban, s.name, s.finish_pos, s.finish_time, s.l3f,
                            0.0 if s.finish_pos == 1 else (cum if s.margin_lengths is not None else None), s.anomaly))
    corners = []
    for co in ra.corners:
        togo = (ci.corner_togo.get(co.corner) if ci else None)
        if togo is None:
            continue
        corners.append(corner_from_groups(co.groups, co.gaps_after, togo, co.corner))
    corners.sort(key=lambda c: -c.togo)
    laps = np.array(ra.laps, float)
    n_exp = len(poles(ra.distance))
    if len(laps) != n_exp:
        raise ValueError(f"ラップタイムの個数（{len(laps)}）が距離 {ra.distance}m に合いません（{n_exp} 個のはず）")
    return RaceFacts(key=ra.key, title=ra.name or ra.short_name, date=ra.date, venue=ra.venue, surface=surface,
                     distance=ra.distance, course=ci, grade=ra.grade, leader_laps=laps, horses=horses,
                     corners=corners, direction=td["direction"])
