"""受控数据维护操作：按品牌定向清理、从 raw.db 零请求回填季海报/分集剧照与译文。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session, selectinload

from documentary.core.models import (
    Brand,
    Episode,
    ExternalRef,
    Rating,
    Season,
    SourceCheckpoint,
    StatusEvent,
    Title,
)
from documentary.core.raw import RawStore
from documentary.sources.tmdb import parse_episode, parse_series


@dataclass
class PruneReport:
    brand_code: str
    brand_name: str | None
    found: bool
    dry_run: bool
    titles: int = 0
    seasons: int = 0
    episodes: int = 0
    external_refs: int = 0
    ratings: int = 0
    status_events: int = 0
    manual_events: int = 0
    checkpoints: int = 0
    kept_series_watch: int = 0


def prune_brand(engine: Engine, brand_code: str, *, dry_run: bool = True) -> PruneReport:
    """定向清理指定品牌下非重点栏目的作品及全部关联记录（默认 dry-run）。"""
    code = brand_code.strip().upper()
    with Session(engine) as s:
        brand = s.scalar(select(Brand).where(Brand.code == code))
        if brand is None:
            return PruneReport(brand_code=code, brand_name=None, found=False, dry_run=dry_run)

        titles = list(
            s.scalars(
                select(Title).where(Title.brand_id == brand.id, Title.series_watch_id.is_(None))
            )
        )
        kept = len(
            list(
                s.scalars(
                    select(Title.id).where(
                        Title.brand_id == brand.id, Title.series_watch_id.is_not(None)
                    )
                )
            )
        )
        title_ids = [t.id for t in titles]
        season_ids = (
            list(s.scalars(select(Season.id).where(Season.title_id.in_(title_ids))))
            if title_ids
            else []
        )
        episode_ids = (
            list(s.scalars(select(Episode.id).where(Episode.season_id.in_(season_ids))))
            if season_ids
            else []
        )

        def _entity_cond(model):
            conds = []
            if title_ids:
                conds.append((model.entity_type == "title") & model.entity_id.in_(title_ids))
            if season_ids:
                conds.append((model.entity_type == "season") & model.entity_id.in_(season_ids))
            if episode_ids:
                conds.append((model.entity_type == "episode") & model.entity_id.in_(episode_ids))
            if not conds:
                return None
            expr = conds[0]
            for c in conds[1:]:
                expr = expr | c
            return expr

        ref_cond = _entity_cond(ExternalRef)
        rating_cond = _entity_cond(Rating)
        event_cond = _entity_cond(StatusEvent)

        n_refs = (
            len(list(s.scalars(select(ExternalRef.id).where(ref_cond))))
            if ref_cond is not None
            else 0
        )
        n_ratings = (
            len(list(s.scalars(select(Rating.id).where(rating_cond))))
            if rating_cond is not None
            else 0
        )
        n_events = (
            len(list(s.scalars(select(StatusEvent.id).where(event_cond))))
            if event_cond is not None
            else 0
        )
        n_manual = (
            len(
                list(
                    s.scalars(
                        select(StatusEvent.id).where(event_cond, StatusEvent.actor == "manual")
                    )
                )
            )
            if event_cond is not None
            else 0
        )
        cps = list(
            s.scalars(select(SourceCheckpoint).where(SourceCheckpoint.scope_key == f"brand:{code}"))
        )

        report = PruneReport(
            brand_code=code,
            brand_name=brand.name,
            found=True,
            dry_run=dry_run,
            titles=len(title_ids),
            seasons=len(season_ids),
            episodes=len(episode_ids),
            external_refs=n_refs,
            ratings=n_ratings,
            status_events=n_events,
            manual_events=n_manual,
            checkpoints=len(cps),
            kept_series_watch=kept,
        )
        if dry_run:
            return report

        if ref_cond is not None:
            s.execute(delete(ExternalRef).where(ref_cond))
        if rating_cond is not None:
            s.execute(delete(Rating).where(rating_cond))
        if event_cond is not None:
            s.execute(delete(StatusEvent).where(event_cond))
        for cp in cps:
            s.delete(cp)
        for t in titles:
            s.delete(t)  # 触发 ORM cascade 清理 season/episode/title_theme 及 SQLite FTS5 触发器
        if kept == 0:
            s.delete(brand)
        else:
            brand.enabled = False
        s.commit()
        return report


@dataclass
class BackfillMediaReport:
    dry_run: bool
    raw_exists: bool
    titles_scanned: int = 0
    titles_backdrop: int = 0
    titles_zh_rescued: int = 0
    seasons_poster: int = 0
    seasons_overview: int = 0
    episodes_still: int = 0


def backfill_media_from_raw(
    engine: Engine, raw_db_path: Path, *, dry_run: bool = True
) -> BackfillMediaReport:
    """从现有 raw.db 零 API 请求回填作品横幅、被丢弃的中文简介、季海报/简介与单集剧照。"""
    if not raw_db_path.is_file():
        return BackfillMediaReport(dry_run=dry_run, raw_exists=False)

    report = BackfillMediaReport(dry_run=dry_run, raw_exists=True)
    with RawStore(raw_db_path) as raw, Session(engine) as s:
        refs = {
            r.entity_id: r.external_id.removeprefix("tv/")
            for r in s.scalars(
                select(ExternalRef).where(
                    ExternalRef.entity_type == "title",
                    ExternalRef.source == "tmdb",
                    ExternalRef.external_id.like("tv/%"),
                )
            )
        }
        titles = list(
            s.scalars(
                select(Title)
                .options(selectinload(Title.seasons).selectinload(Season.episodes))
                .where(Title.id.in_(refs))
            )
        )
        for t in titles:
            tv_id = refs[t.id]
            raw_tv = raw.get("tmdb", "tv", tv_id)
            if not raw_tv:
                continue
            report.titles_scanned += 1
            parsed = parse_series(raw_tv)

            if not t.poster_path and parsed.poster_path:
                t.poster_path = parsed.poster_path
            if not t.backdrop_path and parsed.backdrop_path:
                t.backdrop_path = parsed.backdrop_path
                report.titles_backdrop += 1

            # 修复旧版 _zh_translation 有简介无译名时被丢弃的条目（不覆盖人工/Jellyfin/LLM 译文）
            if t.zh_origin in (None, "tmdb"):
                rescued = False
                if not t.title_zh and parsed.name_zh:
                    t.title_zh = parsed.name_zh
                    rescued = True
                if not t.overview_zh and parsed.overview_zh:
                    t.overview_zh = parsed.overview_zh
                    rescued = True
                if rescued:
                    report.titles_zh_rescued += 1
                if (t.title_zh or t.overview_zh) and t.zh_origin is None:
                    t.zh_origin = "tmdb"

            by_num = {ts.number: ts for ts in parsed.seasons}
            for se in t.seasons:
                ts = by_num.get(se.season_number)
                if ts:
                    if not se.poster_path and ts.poster_path:
                        se.poster_path = ts.poster_path
                        report.seasons_poster += 1
                    if not se.overview_en and ts.overview:
                        se.overview_en = ts.overview
                        report.seasons_overview += 1

                if se.episodes:
                    raw_se = raw.get("tmdb", "season", f"{tv_id}/{se.season_number}")
                    if not raw_se:
                        continue
                    ep_by_num = {
                        pe.number: pe
                        for pe in (parse_episode(e) for e in raw_se.get("episodes") or [])
                    }
                    for ep in se.episodes:
                        pe = ep_by_num.get(ep.episode_number)
                        if pe and not ep.still_path and pe.still_path:
                            ep.still_path = pe.still_path
                            report.episodes_still += 1

        if dry_run:
            s.rollback()
        else:
            s.commit()
    return report
