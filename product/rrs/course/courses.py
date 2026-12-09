"""全 10 競馬場のコース情報。

- 公表値（courses.json）: JRA「コース紹介」の一周距離・直線距離・高低差・発走距離。
- 推定値: コーナー通過順位を記録する地点（コーナー位置）は公表されていない。
  ここでは「最後の直線＝公表の直線距離」「向正面も同じ長さ」「残りを 2 つのカーブに等分」という
  楕円近似で、各コーナーの中間点をゴールからの残り距離で求める。誤差は数十 m 程度ありうる（推定）。
  位置推定ではこの不確かさを考慮し、画面にはコーナー位置を事実として表示しない。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).with_name("courses.json")


@lru_cache(maxsize=1)
def _db():
    return json.loads(DATA.read_text(encoding="utf-8"))["courses"]


@dataclass
class CourseInfo:
    jyo_cd: str
    venue: str
    surface: str              # 芝 / ダ
    loop: str                 # "" / 内 / 外 / 直線
    circumference: float | None
    straight: float | None    # 最後の直線（公表値）
    height: float | None
    official_starts: list
    source: str
    corner_togo: dict         # {コーナー番号: ゴールまでの残り距離（推定）}
    straight_course: bool = False
    letter: str = ""                 # 芝のコース区分（A〜D）
    first_loop: str = ""             # 内→外 / 外→内 のとき、スタートからの回り

    def describe(self) -> str:
        s = f"{self.venue}{'芝' if self.surface == '芝' else 'ダート'}"
        if self.loop in ("内", "外"):
            s += f"（{self.loop}回り）"
        if self.loop == "直線":
            s += "（直線）"
        return s


def course_info(jyo_cd: str, surface: str, distance: int, course_kubun: str = "", loop_hint: str = "",
                first_loop: str = "") -> CourseInfo | None:
    c = _db().get(jyo_cd)
    if c is None:
        return None
    letter = (course_kubun or "A").strip()[:1] or "A"
    if surface == "ダ":
        d = c["dirt"]
        circ, straight, height, starts, loop = d["circ"], d["straight"], d["height"], d["starts"], ""
    else:
        layouts = c["turf"]
        if loop_hint == "直線" or (jyo_cd == "04" and distance == 1000):
            lay = next(x for x in layouts if x["loop"] == "直線")
        elif loop_hint in ("内", "外"):
            lay = next((x for x in layouts if x["loop"] == loop_hint), layouts[0])
        else:
            # トラックコードで内外の区別がない場合は、その距離の発走がある回りを選ぶ（両方あれば先頭）
            cand = [x for x in layouts if distance in x["starts"]] or layouts
            lay = cand[0]
        circ = lay["circ"].get(letter) or next(iter(lay["circ"].values()), None)
        straight = lay["straight"].get(letter) or next(iter(lay["straight"].values()), None)
        height, starts, loop = lay["height"], lay["starts"], lay["loop"]
    info = CourseInfo(jyo_cd, c["name"], surface, loop, circ, straight, height, starts, c["source"], {}, loop == "直線",
                      letter if surface != "ダ" else "", first_loop if surface != "ダ" and first_loop != loop else "")
    if circ and straight and not info.straight_course:
        lc = max(50.0, (circ - 2 * straight) / 2)  # カーブ 1 つ分（推定）
        togo = {4: straight + 0.25 * lc, 3: straight + 0.75 * lc,
                2: 2 * straight + lc + 0.25 * lc, 1: 2 * straight + lc + 0.75 * lc}
        info.corner_togo = {k: round(v, 1) for k, v in togo.items() if v < distance - 50}
    return info


def all_venues():
    return {k: v["name"] for k, v in _db().items()}
