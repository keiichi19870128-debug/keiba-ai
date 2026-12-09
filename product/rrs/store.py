"""利用者の PC 内だけに置くレースの索引（SQLite）。

- JV-Link から取得した RA・SE レコードのうち、動画生成に必要なものだけを保存する。
- 保存先は利用者の作業フォルダ（config.data_dir()）。外部へ送る機能・書き出す機能は持たない（元データの再配布防止）。
"""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path

from . import config
from .jvdata import records as R

# データ区分: 6=速報成績（全馬着順＋コーナー通過順）, 7=成績（月曜）。5 以下はコーナー通過順がそろわないことがある
USABLE = {"5": 1, "6": 2, "7": 3}

SCHEMA = """
CREATE TABLE IF NOT EXISTS race (
  key TEXT PRIMARY KEY, date TEXT, jyo TEXT, race_num INTEGER, name TEXT, grade TEXT, distance INTEGER,
  surface TEXT, runners INTEGER, data_kubun TEXT, ra BLOB, updated REAL);
CREATE TABLE IF NOT EXISTS runner (
  key TEXT, umaban INTEGER, data_kubun TEXT, se BLOB, PRIMARY KEY (key, umaban));
CREATE INDEX IF NOT EXISTS race_date ON race(date);
"""


class Store:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else config.data_dir() / "races.sqlite3"
        self.db = sqlite3.connect(str(self.path), check_same_thread=False)
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def _rank(self, kubun: str) -> int:
        return USABLE.get(kubun, 0)

    def add_record(self, raw: bytes) -> str | None:
        spec = raw[:2]
        if spec == b"RA":
            ra = R.parse_ra(raw)
            if ra.data_kubun == "0":            # 削除
                self.db.execute("DELETE FROM race WHERE key=?", (ra.key,))
                self.db.execute("DELETE FROM runner WHERE key=?", (ra.key,))
                return "RA"
            if not self._rank(ra.data_kubun) or not ra.surface or ra.surface == "障":
                return None
            cur = self.db.execute("SELECT data_kubun FROM race WHERE key=?", (ra.key,)).fetchone()
            if cur and self._rank(cur[0]) > self._rank(ra.data_kubun):
                return None
            self.db.execute("INSERT OR REPLACE INTO race VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                            (ra.key, ra.date, ra.jyo_cd, ra.race_num, ra.name or ra.short_name, ra.grade, ra.distance,
                             ra.surface, ra.runners, ra.data_kubun, raw, time.time()))
            return "RA"
        if spec == b"SE":
            se = R.parse_se(raw)
            if se.data_kubun == "0":
                self.db.execute("DELETE FROM runner WHERE key=? AND umaban=?", (se.key, se.umaban))
                return "SE"
            if not self._rank(se.data_kubun):
                return None
            cur = self.db.execute("SELECT data_kubun FROM runner WHERE key=? AND umaban=?", (se.key, se.umaban)).fetchone()
            if cur and self._rank(cur[0]) > self._rank(se.data_kubun):
                return None
            self.db.execute("INSERT OR REPLACE INTO runner VALUES (?,?,?,?)", (se.key, se.umaban, se.data_kubun, raw))
            return "SE"
        return None

    def add_many(self, recs, progress=None) -> dict:
        n = {"RA": 0, "SE": 0}
        with self.db:
            for i, raw in enumerate(recs):
                k = self.add_record(raw)
                if k:
                    n[k] += 1
                if progress and i % 500 == 0:
                    progress(i)
        return n

    def races(self, date_from="00000000", date_to="99999999", grades=None, venues=None, surface=None, limit=500):
        q = "SELECT key,date,jyo,race_num,name,grade,distance,surface,runners,data_kubun FROM race WHERE date BETWEEN ? AND ?"
        args = [f"{date_from[:4]}-{date_from[4:6]}-{date_from[6:]}", f"{date_to[:4]}-{date_to[4:6]}-{date_to[6:]}"]
        if grades:
            q += f" AND grade IN ({','.join('?' * len(grades))})"
            args += list(grades)
        if venues:
            q += f" AND jyo IN ({','.join('?' * len(venues))})"
            args += list(venues)
        if surface:
            q += " AND surface=?"
            args.append(surface)
        q += " ORDER BY date DESC, jyo, race_num LIMIT ?"
        args.append(limit)
        cols = "key date jyo race_num name grade distance surface runners data_kubun".split()
        out = []
        with closing(self.db.execute(q, args)) as cur:
            for row in cur:
                d = dict(zip(cols, row))
                d["venue"] = R.JYO.get(d["jyo"], d["jyo"])
                out.append(d)
        return out

    def load(self, key: str):
        row = self.db.execute("SELECT ra FROM race WHERE key=?", (key,)).fetchone()
        if not row:
            raise KeyError(f"レース {key} が見つかりません。先にデータを取得してください。")
        ses = [R.parse_se(r[0]) for r in self.db.execute("SELECT se FROM runner WHERE key=? ORDER BY umaban", (key,))]
        return R.parse_ra(row[0]), ses

    def runners_brief(self, key: str):
        """画面表示用（馬番・枠・馬名・着順）。"""
        _, ses = self.load(key)
        return [dict(umaban=s.umaban, wakuban=s.wakuban, name=s.name, finish_pos=s.finish_pos, anomaly=s.anomaly) for s in ses]

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM race").fetchone()[0]
