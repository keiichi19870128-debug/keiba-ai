"""レースを選ぶ → 動画ができる、までの一連の処理（すべて利用者の PC 内）。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import config
from .jvdata.jvlink import JVLinkClient
from .model.facts import from_records
from .model.reconstruct import reconstruct
from .render.export import render_files
from .render.renderer import RenderOptions, make_renderer
from .store import Store


def sync(store: Store, client: JVLinkClient, date_from: str, date_to: str, option: int = 1, progress=None, cancel=None) -> dict:
    """JV-Link（蓄積系 RACE）から期間のレース情報を取り込む。"""
    recs = client.fetch_race_period(date_from, date_to, option=option,
                                    progress=(lambda a, b: progress("download", a, b)) if progress else None, cancel=cancel)
    return store.add_many(recs, progress=(lambda i: progress("read", i, 0)) if progress else None)


def sync_one_realtime(store: Store, client: JVLinkClient, key16: str) -> dict:
    """速報系（成績確定後）で 1 レースだけ取り込む（当日のレースを急いで作るとき）。"""
    return store.add_many(client.fetch_race_realtime(key16))


@dataclass
class Job:
    key: str
    layout: str = "landscape"              # landscape / shorts
    view: str = "course"                   # course（コース図）/ line（直線表示）
    formats: list = field(default_factory=lambda: ["mp4", "webm"])
    highlight: list = field(default_factory=list)
    dim_others: bool = True
    show_names: str = "highlight"
    edition: str = "free"
    title: str | None = None
    outdir: str | None = None
    t_from: float | None = None            # 秒（省略時は発走から）
    t_to: float | None = None


def safe_name(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", s).strip("_")[:60] or "race"


def prepare(store: Store, job: Job):
    ra, ses = store.load(job.key)
    facts = from_records(ra, ses)
    rec = reconstruct(facts)
    opts = RenderOptions.for_layout(job.layout, job.edition, highlight=list(job.highlight), dim_others=job.dim_others,
                                    show_names=job.show_names, title=job.title, view=job.view)
    return facts, rec, make_renderer(rec, opts)


def generate(store: Store, job: Job, progress=None, cancel=None) -> dict:
    facts, rec, r = prepare(store, job)
    outdir = Path(job.outdir) if job.outdir else config.output_dir()
    base = safe_name(f"{facts.date.replace('-', '')}_{facts.venue}{int(job.key[-2:])}R_{facts.title}_{job.layout}{'' if job.view == 'course' else '_line'}")
    files = render_files(r, outdir, job.formats, base, t_from=job.t_from, t_to=job.t_to, progress=progress, cancel=cancel)
    return {"outdir": str(outdir), "files": files, "title": facts.title, "preview": f"{base}_preview.png"}
