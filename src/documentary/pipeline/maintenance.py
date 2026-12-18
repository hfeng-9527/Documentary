"""受控数据维护操作：按品牌定向清理（用于从 v0.1 试点库切换到 v0.2 收口库）。"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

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
