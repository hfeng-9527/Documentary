"""IMDb 离线评分同步管线（v0.3.3）：按本库已有 `imdb_id` 精确写入 `rating(source="imdb")`."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from documentary.core.config import Settings
from documentary.core.models import ExternalRef, Rating
from documentary.pipeline.discover import record_rating
from documentary.sources.imdb import IMDB_RATINGS_URL, fetch_ratings, load_ratings_file


@dataclass
class ImdbSyncResult:
    dry_run: bool = False
    source: str = IMDB_RATINGS_URL
    titles_with_imdb: int = 0
    rows_scanned: int = 0
    matched: int = 0
    created: int = 0
    updated: int = 0
    unchanged: int = 0

    @property
    def unmatched(self) -> int:
        return max(0, self.titles_with_imdb - self.matched)

    def stats(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "source": self.source,
            "titles_with_imdb": self.titles_with_imdb,
            "rows_scanned": self.rows_scanned,
            "matched": self.matched,
            "created": self.created,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "unmatched": self.unmatched,
        }


def sync_imdb_ratings(
    engine: Engine,
    settings: Settings,
    *,
    dry_run: bool = False,
    from_file: Path | None = None,
    url: str = IMDB_RATINGS_URL,
    progress: Callable[[str], None] = lambda _msg: None,
    transport: httpx.BaseTransport | None = None,
) -> ImdbSyncResult:
    """下载或读取 IMDb 官方评分数据包，为本库所有带 `imdb_id` 的作品写入/更新评分。"""
    res = ImdbSyncResult(
        dry_run=dry_run,
        source=str(from_file) if from_file else url,
    )
    with Session(engine) as s:
        refs = list(
            s.scalars(
                select(ExternalRef).where(
                    ExternalRef.entity_type == "title",
                    ExternalRef.source == "imdb",
                )
            )
        )
        imdb_to_title: dict[str, int] = {
            r.external_id.strip().lower(): r.entity_id for r in refs if r.external_id
        }
        res.titles_with_imdb = len(imdb_to_title)
        if not imdb_to_title:
            return res

        wanted = set(imdb_to_title)
        if from_file is not None:
            progress(f"从本地文件读取 IMDb 评分：{from_file}（待匹配 {len(wanted)} 部）…")
            ratings_map, scanned = load_ratings_file(from_file, wanted)
        else:
            progress(f"流式下载 IMDb 官方评分包（待匹配 {len(wanted)} 部）…")
            ratings_map, scanned = fetch_ratings(settings, wanted, url=url, transport=transport)
        res.rows_scanned = scanned
        res.matched = len(ratings_map)

        # 一次性加载当前最新 IMDb 评分，用于准确统计新增 / 变动 / 未变
        title_ids = [imdb_to_title[k] for k in ratings_map]
        latest_map: dict[int, tuple[float | None, int | None]] = {}
        if title_ids:
            last_ids = (
                select(func.max(Rating.id))
                .where(
                    Rating.entity_type == "title",
                    Rating.source == "imdb",
                    Rating.entity_id.in_(title_ids),
                )
                .group_by(Rating.entity_id)
            )
            for eid, sc, vt in s.execute(
                select(Rating.entity_id, Rating.score, Rating.votes).where(Rating.id.in_(last_ids))
            ).all():
                latest_map[int(eid)] = (sc, vt)

        for tconst, (score, votes) in ratings_map.items():
            tid = imdb_to_title[tconst]
            prev = latest_map.get(tid)
            if prev is None:
                res.created += 1
            elif prev == (score, votes):
                res.unchanged += 1
            else:
                res.updated += 1
            if not dry_run:
                record_rating(s, "title", tid, "imdb", score, votes, origin="auto")

        if dry_run:
            s.rollback()
        else:
            s.commit()

    return res
