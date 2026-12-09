"""JV-Data レコードの読み取り（本ソフトで使う項目だけ）。

出典: JRA-VAN「JV-Data仕様書」Ver.4.9.0.1（JRA-VAN SDK Ver.5.0.0 同梱, 2024/8/7 版）。
位置は仕様書と同じ 1 始まりのバイト位置。文字コードは Shift_JIS（cp932）。

この読み取り結果は、利用者の PC 内で位置推定と描画に使うだけで、表やファイルとして書き出す機能は持たない
（JRA-VAN 投稿ガイドライン「JV-Link から取得したデータは投稿できません」への対応。docs/registration 参照）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

ENC = "cp932"

# ---- 仕様書のレイアウト（項目名, 位置, 長さ） ----
RA_LEN = 1272
RA_LAYOUT = {
    "record_spec": (1, 2), "data_kubun": (3, 1), "make_date": (4, 8),
    "year": (12, 4), "monthday": (16, 4), "jyo_cd": (20, 2), "kaiji": (22, 2), "nichiji": (24, 2), "race_num": (26, 2),
    "youbi_cd": (28, 1), "hondai": (33, 60), "fukudai": (93, 60), "kakko": (153, 60), "ryakusyo10": (573, 20),
    "grade_cd": (615, 1), "kyori": (698, 4), "track_cd": (706, 2), "course_kubun": (710, 2),
    "hasso_time": (874, 4), "toroku_tosu": (882, 2), "syusso_tosu": (884, 2), "nyusen_tosu": (886, 2),
    "tenko_cd": (888, 1), "siba_baba_cd": (889, 1), "dirt_baba_cd": (890, 1),
    "haron_s3": (970, 3), "haron_s4": (973, 3), "haron_l3": (976, 3), "haron_l4": (979, 3),
    "record_up": (1270, 1),
}
RA_LAP = (891, 3, 25)          # ラップタイム: 3 バイト × 25（先頭馬の 1 ハロン毎）
RA_CORNER = (982, 72, 4)       # コーナー通過順位: [コーナー(1) 周回数(1) 各通過順位(70)] × 4

SE_LEN = 555
SE_LAYOUT = {
    "record_spec": (1, 2), "data_kubun": (3, 1), "make_date": (4, 8),
    "year": (12, 4), "monthday": (16, 4), "jyo_cd": (20, 2), "kaiji": (22, 2), "nichiji": (24, 2), "race_num": (26, 2),
    "wakuban": (28, 1), "umaban": (29, 2), "ketto_num": (31, 10), "bamei": (41, 36),
    "kisyu_ryakusyo": (307, 8), "ijyo_cd": (332, 1), "nyusen_jyuni": (333, 2), "kakutei_jyuni": (335, 2),
    "dochaku_kubun": (337, 1), "time": (339, 4), "chakusa_cd": (343, 3), "chakusa_cd_p": (346, 3), "chakusa_cd_pp": (349, 3),
    "jyuni_1c": (352, 2), "jyuni_2c": (354, 2), "jyuni_3c": (356, 2), "jyuni_4c": (358, 2),
    "haron_l4": (388, 3), "haron_l3": (391, 3), "time_diff": (532, 4),
}

JYO = {"01": "札幌", "02": "函館", "03": "福島", "04": "新潟", "05": "東京",
       "06": "中山", "07": "中京", "08": "京都", "09": "阪神", "10": "小倉"}
GRADE = {"A": "GⅠ", "B": "GⅡ", "C": "GⅢ", "D": "重賞", "E": "特別", "F": "J・GⅠ", "G": "J・GⅡ", "H": "J・GⅢ", "L": "L"}
IJYO = {"0": "", "1": "出走取消", "2": "発走除外", "3": "競走除外", "4": "競走中止", "5": "失格", "6": "落馬再騎乗", "7": "降着"}
# 着差コード（仕様書コード表 2102）→ 馬身。アタマ・クビ・ハナは慣例の目安値（推定扱い）
CHAKUSA_LEN = {"H": 0.05, "A": 0.1, "K": 0.25, "D": 0.0, "T": 12.0, "Z": 10.0}


def turf_dirt(track_cd: str) -> str | None:
    """トラックコード（コード表 2009）→ 芝/ダ/障。"""
    try:
        c = int(track_cd)
    except ValueError:
        return None
    if 10 <= c <= 22:
        return "芝"
    if 23 <= c <= 29:
        return "ダ"
    if 51 <= c <= 59:
        return "障"
    return None


def track_detail(track_cd: str) -> dict:
    c = int(track_cd) if track_cd.strip().isdigit() else 0
    names = {10: "直線", 11: "左", 12: "左外", 13: "左内→外", 14: "左外→内", 15: "左内2周", 16: "左外2周",
             17: "右", 18: "右外", 19: "右内→外", 20: "右外→内", 21: "右内2周", 22: "右外2周",
             23: "左", 24: "右", 25: "左内", 26: "右外", 27: "左", 28: "右", 29: "直線"}
    n = names.get(c, "")
    # loop: ゴールする周回の回り（最後の直線）。first_loop: スタートしてからの回り（「外→内」なら外）。
    if "→" in n:
        first_loop, loop = n[1], n[-1]
    else:
        loop = "外" if "外" in n else ("内" if "内" in n else "")
        first_loop = loop
    return {"name": n, "direction": "左" if n.startswith("左") else "右" if n.startswith("右") else "直線" if n == "直線" else "",
            "loop": loop, "first_loop": first_loop}


def _f(b: bytes, pos: int, ln: int) -> str:
    return b[pos - 1:pos - 1 + ln].decode(ENC, errors="replace")


def _num(s: str, scale: float = 1.0) -> float | None:
    s = s.strip()
    if not s or not s.isdigit() or set(s) == {"0"} or set(s) == {"9"}:
        return None
    return int(s) * scale


def parse_time(s: str) -> float | None:
    """走破タイム「9分99秒9」（4 桁）→ 秒。"""
    s = s.strip()
    if len(s) != 4 or not s.isdigit() or s in ("0000", "9999"):
        return None
    return int(s[0]) * 60 + int(s[1:3]) + int(s[3]) / 10


def chakusa_lengths(code: str) -> float | None:
    """着差コード（3 バイト）→ 馬身。1 バイト目整数部、2・3 バイト目が分数（例 '112' = 1 1/2）。"""
    code = code.replace(" ", "_")
    if code == "___" or not code.strip("_"):
        return None
    if code[0] in CHAKUSA_LEN:
        return CHAKUSA_LEN[code[0]]
    whole = int(code[0]) if code[0].isdigit() else 0
    frac = int(code[1]) / int(code[2]) if code[1].isdigit() and code[2].isdigit() and code[2] != "0" else 0.0
    return whole + frac


@dataclass
class CornerOrder:
    corner: int            # 1〜4
    lap: int               # 周回数
    groups: list           # [[(馬番, 先頭集団の先頭か), ...], ...] 集団ごと
    gaps_after: list       # 各集団の後ろの差: ",", "-", "=", "(" 同一集団内は含まない
    not_passed: list       # コーナーを通過しなかった馬番
    raw: str = ""


TOKEN = re.compile(r"\(|\)|=|-|,|\*?\d+")


def parse_corner_order(s: str) -> CornerOrder | None:
    """「各通過順位」の表記を読む。仕様書の説明: 順位を先頭内側から設定。
    例 (4,5,6,*7)=1-2,3,8,9(10,11)   12,13
    ():集団 =:大差 -:小差 *:先頭集団のうちで先頭の馬番 ,:馬番の区切
    スペース 3 桁後ろの馬番はコーナーを通過しなかった馬番。
    返り値の gaps_after[k] は k 番目と k+1 番目の集団の間の記号（記号なしは "" ）。
    """
    raw = s.rstrip()
    if not raw.strip():
        return None
    main, _, rest = raw.strip().partition("   ")
    not_passed = [int(x) for x in re.findall(r"\d+", rest)]
    groups, gaps, cur, in_paren, pending = [], [], [], False, ""
    for tok in TOKEN.findall(main):
        if tok == "(":
            if groups:
                gaps.append(pending)
            cur, in_paren, pending = [], True, ""
        elif tok == ")":
            groups.append(cur)
            in_paren, pending = False, ""
        elif tok in ("=", "-", ","):
            if not in_paren:
                pending = tok
        else:
            item = (int(tok.lstrip("*")), tok.startswith("*"))
            if in_paren:
                cur.append(item)
            else:
                if groups:
                    gaps.append(pending)
                groups.append([item])
                pending = ""
    return CornerOrder(corner=0, lap=0, groups=groups, gaps_after=gaps, not_passed=not_passed, raw=raw)


@dataclass
class RaceRecord:
    key: str
    year: int
    monthday: str
    jyo_cd: str
    kaiji: int
    nichiji: int
    race_num: int
    data_kubun: str
    name: str
    short_name: str
    grade: str
    distance: int
    track_cd: str
    surface: str | None
    course_kubun: str
    start_time: str
    runners: int
    laps: list
    haron_l3: float | None
    haron_l4: float | None
    corners: list = field(default_factory=list)

    @property
    def venue(self) -> str:
        return JYO.get(self.jyo_cd, self.jyo_cd)

    @property
    def date(self) -> str:
        return f"{self.year:04d}-{self.monthday[:2]}-{self.monthday[2:]}"


@dataclass
class RunnerRecord:
    key: str
    data_kubun: str
    wakuban: int
    umaban: int
    name: str
    jockey: str
    anomaly: str
    finish_pos: int | None
    finish_time: float | None
    margin_lengths: float | None
    corner_pos: list
    l3f: float | None
    l4f: float | None
    time_diff: float | None


def race_key(b: bytes) -> str:
    return _f(b, 12, 16)


def parse_ra(b: bytes) -> RaceRecord:
    if len(b) < RA_LEN - 2 or _f(b, 1, 2) != "RA":
        raise ValueError("RA レコードではありません")
    g = {k: _f(b, *v) for k, v in RA_LAYOUT.items()}
    pos, ln, n = RA_LAP
    laps = [_num(_f(b, pos + ln * i, ln), 0.1) for i in range(n)]
    laps = [x for x in laps if x is not None]
    corners = []
    cpos, cln, cn = RA_CORNER
    for i in range(cn):
        blk = b[cpos - 1 + cln * i: cpos - 1 + cln * (i + 1)]
        c = blk[0:1].decode(ENC, "replace").strip()
        if not c or c == "0":
            continue
        co = parse_corner_order(blk[2:72].decode(ENC, "replace"))
        if co:
            co.corner = int(c)
            lap_s = blk[1:2].decode(ENC, "replace").strip()
            co.lap = int(lap_s) if lap_s.isdigit() else 0
            corners.append(co)
    return RaceRecord(
        key=race_key(b), year=int(g["year"]), monthday=g["monthday"], jyo_cd=g["jyo_cd"],
        kaiji=int(g["kaiji"] or 0), nichiji=int(g["nichiji"] or 0), race_num=int(g["race_num"] or 0),
        data_kubun=g["data_kubun"], name=g["hondai"].strip().replace("　", " ").strip(),
        short_name=g["ryakusyo10"].strip().replace("　", ""), grade=GRADE.get(g["grade_cd"], ""),
        distance=int(g["kyori"]) if g["kyori"].strip().isdigit() else 0, track_cd=g["track_cd"],
        surface=turf_dirt(g["track_cd"]), course_kubun=g["course_kubun"].strip(), start_time=g["hasso_time"],
        runners=int(g["syusso_tosu"]) if g["syusso_tosu"].strip().isdigit() else 0, laps=laps,
        haron_l3=_num(g["haron_l3"], 0.1), haron_l4=_num(g["haron_l4"], 0.1), corners=corners)


def parse_se(b: bytes) -> RunnerRecord:
    if len(b) < SE_LEN - 2 or _f(b, 1, 2) != "SE":
        raise ValueError("SE レコードではありません")
    g = {k: _f(b, *v) for k, v in SE_LAYOUT.items()}
    td = g["time_diff"].strip()
    tdiff = None
    if len(td) == 4 and td not in ("9999", "    ") and td[1:].isdigit():
        tdiff = (-1 if td[0] == "-" else 1) * int(td[1:]) / 10
    cp = [int(g[f"jyuni_{k}c"]) if g[f"jyuni_{k}c"].strip().isdigit() and int(g[f"jyuni_{k}c"]) > 0 else None for k in range(1, 5)]
    fp = g["kakutei_jyuni"].strip()
    return RunnerRecord(
        key=race_key(b), data_kubun=g["data_kubun"], wakuban=int(g["wakuban"]) if g["wakuban"].isdigit() else 0,
        umaban=int(g["umaban"]), name=g["bamei"].strip().replace("　", ""), jockey=g["kisyu_ryakusyo"].strip().replace("　", ""),
        anomaly=IJYO.get(g["ijyo_cd"], ""), finish_pos=int(fp) if fp.isdigit() and int(fp) > 0 else None,
        finish_time=parse_time(g["time"]), margin_lengths=chakusa_lengths(g["chakusa_cd"]), corner_pos=cp,
        l3f=_num(g["haron_l3"], 0.1), l4f=_num(g["haron_l4"], 0.1), time_diff=tdiff)


# ---- テスト・体験版用: 仕様書レイアウトでレコードを組み立てる（自作の合成データ専用） ----
def _put(buf: bytearray, pos: int, ln: int, value: str):
    raw = value.encode(ENC)[:ln]
    raw = raw + b" " * (ln - len(raw))
    buf[pos - 1:pos - 1 + ln] = raw


def build_ra(**v) -> bytes:
    buf = bytearray(b" " * RA_LEN)
    for k, (p, ln) in RA_LAYOUT.items():
        if k in v:
            _put(buf, p, ln, str(v[k]))
    pos, ln, n = RA_LAP
    for i, lap in enumerate(v.get("laps", [])[:n]):
        _put(buf, pos + ln * i, ln, f"{int(round(lap * 10)):03d}")
    cpos, cln, _ = RA_CORNER
    for i, (corner, lap, text) in enumerate(v.get("corners", [])[:4]):
        _put(buf, cpos + cln * i, 1, str(corner))
        _put(buf, cpos + cln * i + 1, 1, str(lap))
        _put(buf, cpos + cln * i + 2, 70, text)
    buf[RA_LEN - 2:RA_LEN] = b"\r\n"
    return bytes(buf)


def build_se(**v) -> bytes:
    buf = bytearray(b" " * SE_LEN)
    for k, (p, ln) in SE_LAYOUT.items():
        if k in v:
            _put(buf, p, ln, str(v[k]))
    buf[SE_LEN - 2:SE_LEN] = b"\r\n"
    return bytes(buf)


def fmt_time(sec: float) -> str:
    t = int(round(sec * 10))
    return f"{t // 600}{(t // 10) % 60:02d}{t % 10}"
