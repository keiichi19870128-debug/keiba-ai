"""【開発者専用・製品に同梱しない・結果は非公開】本物の JV-Data で推定精度を確かめる（Windows + JV-Link）。

正解: JRA が公表している各馬のハロンラップ PDF（GⅠ等）を、開発者がブラウザで個人的に保存し、
      jra_lap_ocr.py で読み取った JSON（目視で確認済み）。製品は JRA ホームページからデータを取得しない（登録基準 6）。
入力: 本製品で JV-Link から取り込んだレース（アプリの races.sqlite3）。実際のコーナー通過順・着差を使う。

使い方（Windows、アプリで該当期間を取り込んだあと）:
  python verify_with_jvlink.py --key 2026112905050812 --truth jc.json [--db %LOCALAPPDATA%\\RaceReplayStudio\\races.sqlite3]
  複数: --batch races.csv（列: key,truth_json）
出力: 標準出力と verify_results.json（手元のみ。公開・コミットしない）
"""
import argparse
import csv
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from eval_jv import pole_metrics  # noqa: E402
from rrs.model.facts import from_records  # noqa: E402
from rrs.model.reconstruct import reconstruct  # noqa: E402
from rrs.store import Store  # noqa: E402


def check(store: Store, key: str, truth_path: str) -> dict:
    ra, ses = store.load(key)
    facts = from_records(ra, ses)
    d = json.loads(Path(truth_path).read_text(encoding="utf-8"))
    hs = [h for h in d["horses"] if h.get("laps")]
    nums = [h["umaban"] for h in hs]
    Tt = np.cumsum(np.array([h["laps"] for h in hs]), axis=1)
    off = np.array(facts.leader_laps)
    # 事実の突き合わせ（JV-Data と PDF の公式欄が一致するか）
    fin = {h.umaban: h.finish_time for h in facts.horses}
    facts_check = {
        "ハロンタイム一致": bool(np.allclose(off, d["halon_official"]["laps"], atol=0.05)),
        "走破タイム不一致の馬": [h["umaban"] for h in hs if fin.get(h["umaban"]) and abs(fin[h["umaban"]] - h["time"]) > 0.05],
        "コーナー数": len(facts.corners),
        "コーナー推定位置(残りm)": {c.corner: round(c.togo) for c in facts.corners},
    }
    missing = [u for u in nums if u not in fin]
    if missing:
        raise SystemExit(f"JV-Data に無い馬番: {missing}（取り込み・レースキーを確認）")
    res = {"race": f"{facts.date} {facts.venue} {facts.title}", "facts_check": facts_check}
    for m in ("M0", "M6"):
        res[m] = pole_metrics(reconstruct(facts, m), nums, Tt, off)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--key")
    ap.add_argument("--truth")
    ap.add_argument("--batch")
    ap.add_argument("--db", default=None)
    ap.add_argument("--out", default="verify_results.json")
    a = ap.parse_args()
    st = Store(a.db) if a.db else Store()
    jobs = [(a.key, a.truth)] if a.key else [(r["key"], r["truth_json"]) for r in csv.DictReader(open(a.batch, encoding="utf-8"))]
    out = {}
    for key, tp in jobs:
        out[key] = r = check(st, key, tp)
        print(r["race"], json.dumps(r["facts_check"], ensure_ascii=False))
        for m in ("M0", "M6"):
            print(f"  {m}: 中央値 {r[m]['err_m_med']}m  95% {r[m]['err_m_p95']}m  最大 {r[m]['err_m_max']}m  順序一致 {r[m]['order_at_poles']}%")
    if len(out) > 1:
        for m in ("M0", "M6"):
            print(m, "平均中央値", round(float(np.mean([r[m]["err_m_med"] for r in out.values()])), 2), "m")
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
