"""Jellyfin 只读对齐管线（v0.3）。

核心规则（已确认）：
1. 仅按 TMDB / IMDb 编号精确匹配（不按标题猜测），库外普通影片静默跳过；
   无编号条目写入 jellyfin_item 供网页 /jellyfin/unmatched 手工绑定或忽略并记忆。
2. 一切以 Jellyfin 有的为最优先：凡精确命中，无论作品当前为何种跟踪状态，
   一律自动转为 included（已收录）+ 对应作品/季/集标为 have（已入库），actor = jellyfin。
3. 回退保护（data-model.md 第 3.2 节）：人工标记的 have 永不回退；仅 Jellyfin 自己标为 have
   的条目在其从 Jellyfin 移除且本次全量拉取非空时回退为 missing。
4. 中文译名与简介对齐（manual > jellyfin > tmdb > llm）：逐字段仅用含中文的内容写入非 manual 条目，
   不拿英文或空串覆盖已有 TMDB 中文。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session, selectinload

from documentary.core.config import Catalog, Settings
from documentary.core.http import SourceError
from documentary.core.models import (
    Brand,
    Episode,
    ExternalRef,
    JellyfinItem,
    Rating,
    Season,
    StatusEvent,
    Theme,
    Title,
    TitleTheme,
    utcnow,
)
from documentary.core.raw import RawStore
from documentary.pipeline.prescreen import screen
from documentary.pipeline.states import (
    HAVE,
    INCLUDED,
    MISSING,
    set_episode_tracking,
    set_library,
    set_tracking,
)
from documentary.sources.jellyfin import (
    Jellyfin,
    JellyfinMediaItem,
    has_cjk,
    load_snapshot,
    save_snapshot,
)
from documentary.sources.tmdb import Tmdb, TmdbMovie, TmdbSeries

JELLYFIN_ACTOR = "jellyfin"
log = logging.getLogger(__name__)


@dataclass
class MatchPreview:
    jf_name: str
    jf_type: str
    target_label: str
    method: str
    promoted_from: str | None = None
    marked_have: bool = False
    zh_updated: bool = False


@dataclass
class JellyfinSyncResult:
    dry_run: bool = False
    server_name: str | None = None
    server_version: str | None = None
    requests: int = 0
    snapshot_saved: str | None = None
    empty_library: bool = False

    fetched: int = 0
    matched_titles: int = 0
    matched_seasons: int = 0
    matched_episodes: int = 0
    manual_reused: int = 0
    promoted_included: int = 0
    promoted_episodes: int = 0
    library_marked_have: int = 0
    library_reverted_missing: int = 0
    partial_seasons: int = 0
    zh_titles_updated: int = 0
    zh_episodes_updated: int = 0
    unmatched_items: int = 0
    ignored_items: int = 0
    skipped_outside: int = 0
    imported_films: int = 0
    imported_series: int = 0
    tmdb_requests: int = 0

    previews: list[MatchPreview] = field(default_factory=list)
    imported_labels: list[str] = field(default_factory=list)
    unmatched_names: list[str] = field(default_factory=list)
    reverted_labels: list[str] = field(default_factory=list)

    def stats(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "server_name": self.server_name,
            "server_version": self.server_version,
            "requests": self.requests,
            "fetched": self.fetched,
            "matched_titles": self.matched_titles,
            "matched_seasons": self.matched_seasons,
            "matched_episodes": self.matched_episodes,
            "manual_reused": self.manual_reused,
            "promoted_included": self.promoted_included,
            "promoted_episodes": self.promoted_episodes,
            "library_marked_have": self.library_marked_have,
            "library_reverted_missing": self.library_reverted_missing,
            "partial_seasons": self.partial_seasons,
            "zh_titles_updated": self.zh_titles_updated,
            "zh_episodes_updated": self.zh_episodes_updated,
            "unmatched_items": self.unmatched_items,
            "ignored_items": self.ignored_items,
            "skipped_outside": self.skipped_outside,
            "imported_films": self.imported_films,
            "imported_series": self.imported_series,
            "tmdb_requests": self.tmdb_requests,
            "empty_library": self.empty_library,
        }


def apply_zh_from_jellyfin_title(title: Title, name: str | None, overview: str | None) -> bool:
    """按 manual > jellyfin > tmdb > llm 规则对齐作品中文片名与简介。返回是否有字段变化。"""
    if title.zh_origin == "manual":
        return False
    cjk_name = has_cjk(name)
    cjk_ov = has_cjk(overview)
    if not cjk_name and not cjk_ov:
        return False
    changed = False
    if cjk_name and name and title.title_zh != name:
        title.title_zh = name
        changed = True
    if cjk_ov and overview and title.overview_zh != overview:
        title.overview_zh = overview
        changed = True
    if title.zh_origin != JELLYFIN_ACTOR:
        title.zh_origin = JELLYFIN_ACTOR
        changed = True
    return changed


def apply_zh_from_jellyfin_episode(ep: Episode, name: str | None, overview: str | None) -> bool:
    """按 manual > jellyfin > tmdb > llm 规则对齐单集中文名与简介。返回是否有字段变化。"""
    if ep.zh_origin == "manual":
        return False
    cjk_name = has_cjk(name)
    cjk_ov = has_cjk(overview)
    if not cjk_name and not cjk_ov:
        return False
    changed = False
    if cjk_name and name and ep.name_zh != name:
        ep.name_zh = name
        changed = True
    if cjk_ov and overview and ep.overview_zh != overview:
        ep.overview_zh = overview
        changed = True
    if ep.zh_origin != JELLYFIN_ACTOR:
        ep.zh_origin = JELLYFIN_ACTOR
        changed = True
    return changed


def sync_jellyfin(
    engine: Engine,
    settings: Settings,
    *,
    dry_run: bool = False,
    import_missing_docs: bool = False,
    catalog: Catalog | None = None,
    run_id: int | None = None,
    save_snapshot_path: Path | None = None,
    from_snapshot_path: Path | None = None,
    progress: Callable[[str], None] = lambda _msg: None,
    transport: httpx.BaseTransport | None = None,
    tmdb_transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] | None = None,
) -> JellyfinSyncResult:
    """拉取（或从快照加载）Jellyfin 条目，执行精确对齐、状态同步、中文对齐与安全回退。"""
    result = JellyfinSyncResult(dry_run=dry_run)

    if from_snapshot_path is not None:
        progress(f"从离线快照加载 Jellyfin 数据：{from_snapshot_path}")
        server, items = load_snapshot(from_snapshot_path)
    else:
        progress("连接 Jellyfin（只读内网直连）…")
        with (
            RawStore(settings.raw_db_path) as raw,
            Jellyfin(settings, raw, transport=transport, sleep=sleep) as jf,
        ):
            server, items, raw_items = jf.fetch_snapshot()
            result.requests = jf.requests
        if save_snapshot_path is not None:
            saved = save_snapshot(save_snapshot_path, server, raw_items)
            result.snapshot_saved = str(saved)
            progress(f"已保存快照：{saved}")

    result.server_name = server.get("ServerName")
    result.server_version = server.get("Version")
    result.fetched = len(items)
    progress(
        f"拉取完成：{result.server_name or 'Jellyfin'}"
        f"{' v' + result.server_version if result.server_version else ''}，共 {len(items)} 条"
    )

    if not items:
        result.empty_library = True
        return result

    with Session(engine) as s:
        if import_missing_docs:
            _import_missing_docs_from_tmdb(
                s,
                settings,
                items,
                result,
                catalog=catalog,
                dry_run=dry_run,
                run_id=run_id,
                progress=progress,
                tmdb_transport=tmdb_transport,
                sleep=sleep,
            )
        _reconcile(s, items, result, run_id=run_id)
        if dry_run:
            s.rollback()
        else:
            s.commit()

    return result


def _import_missing_docs_from_tmdb(
    s: Session,
    settings: Settings,
    items: list[JellyfinMediaItem],
    result: JellyfinSyncResult,
    *,
    catalog: Catalog | None,
    dry_run: bool,
    run_id: int | None,
    progress: Callable[[str], None],
    tmdb_transport: httpx.BaseTransport | None,
    sleep: Callable[[float], None] | None,
) -> None:
    """将 Jellyfin 里 Genres 含“纪录/Documentary”且带 TMDB ID、但本库尚无记录的片源从 TMDB 建档。"""
    existing_tmdb = set(
        s.scalars(select(ExternalRef.external_id).where(ExternalRef.source == "tmdb"))
    )
    existing_imdb = {
        x.lower()
        for x in s.scalars(select(ExternalRef.external_id).where(ExternalRef.source == "imdb"))
    }
    ignored_jf_ids = set(
        s.scalars(select(JellyfinItem.jellyfin_id).where(JellyfinItem.ignored.is_(True)))
    )

    candidates: list[JellyfinMediaItem] = []
    seen_ext: set[str] = set()
    for item in items:
        if item.item_type not in ("Movie", "Series"):
            continue
        if item.jellyfin_id in ignored_jf_ids or item.youtube_id:
            continue
        if not item.is_documentary or not item.tmdb_id or not item.tmdb_id.isdigit():
            continue
        prefix = "movie" if item.item_type == "Movie" else "tv"
        ext = f"{prefix}/{item.tmdb_id}"
        if ext in existing_tmdb or ext in seen_ext:
            continue
        if item.imdb_id and item.imdb_id.lower() in existing_imdb:
            continue
        seen_ext.add(ext)
        candidates.append(item)

    if not candidates:
        return

    if dry_run:
        for item in candidates:
            if item.item_type == "Movie":
                result.imported_films += 1
            else:
                result.imported_series += 1
            yr = f" ({item.year})" if item.year else ""
            result.imported_labels.append(
                f"[{item.item_type}] {item.name}{yr} (tmdb:{item.tmdb_id})"
            )
        return

    theme_ids = {t.key: t.id for t in s.scalars(select(Theme))}
    brands = list(s.scalars(select(Brand)))
    rules = catalog.rules if catalog else None
    theme_names = catalog.theme_names() if catalog else {}

    with RawStore(settings.raw_db_path) as raw:
        tmdb = Tmdb(settings, raw, transport=tmdb_transport, sleep=sleep)
        try:
            for item in candidates:
                tmdb_num = int(item.tmdb_id or "0")
                progress(
                    f"从 TMDB 建档 Jellyfin 已有纪录片：{item.name} ({item.item_type}/{tmdb_num})…"
                )
                try:
                    if item.item_type == "Movie":
                        mv = tmdb.movie(tmdb_num)
                        _create_title_from_tmdb_movie(
                            s,
                            mv,
                            theme_ids=theme_ids,
                            rules=rules,
                            theme_names=theme_names,
                            run_id=run_id,
                        )
                        result.imported_films += 1
                    else:
                        tv = tmdb.series(tmdb_num)
                        _create_title_from_tmdb_series(
                            s,
                            tv,
                            brands=brands,
                            theme_ids=theme_ids,
                            rules=rules,
                            theme_names=theme_names,
                            run_id=run_id,
                        )
                        result.imported_series += 1
                    yr = f" ({item.year})" if item.year else ""
                    result.imported_labels.append(
                        f"[{item.item_type}] {item.name}{yr} (tmdb:{tmdb_num})"
                    )
                except SourceError as e:
                    if e.fatal:
                        raise
                    log.warning("从 TMDB 建档 %s (%s) 失败，跳过：%s", item.name, tmdb_num, e)
        finally:
            result.tmdb_requests = tmdb.requests
            tmdb.close()
    s.flush()


def _create_title_from_tmdb_movie(
    s: Session,
    mv: TmdbMovie,
    *,
    theme_ids: dict[str, int],
    rules,
    theme_names: dict[str, str],
    run_id: int | None,
) -> Title:
    title = Title(
        kind="film",
        title_en=mv.title_en,
        title_zh=mv.title_zh,
        title_original=mv.original_title,
        original_language=mv.original_language,
        year=mv.release_date.year if mv.release_date else None,
        release_date=mv.release_date,
        overview_en=mv.overview_en,
        overview_zh=mv.overview_zh,
        runtime_min=mv.runtime_min,
        producers=[name for _, name in mv.companies if name],
        discovered_via="jellyfin",
        tracking_status="",
        library_status=MISSING,
        poster_path=mv.poster_path,
        backdrop_path=mv.backdrop_path,
        zh_origin="tmdb" if (mv.title_zh or mv.overview_zh) else None,
    )
    s.add(title)
    set_tracking(
        s,
        title,
        INCLUDED,
        reason="Jellyfin 已有纪录长片自动建档",
        actor=JELLYFIN_ACTOR,
        run_id=run_id,
    )
    s.flush()
    _add_ref_if_absent(s, "title", title.id, "tmdb", f"movie/{mv.tmdb_id}")
    if mv.imdb_id:
        _add_ref_if_absent(s, "title", title.id, "imdb", mv.imdb_id)
    if mv.vote_count:
        s.add(
            Rating(
                entity_type="title",
                entity_id=title.id,
                source="tmdb",
                score=mv.vote_average,
                votes=mv.vote_count,
            )
        )
    if rules is not None:
        # 复用 prescreen 对关键词和文本提取主题标签
        fake_tv = TmdbSeries(
            tmdb_id=mv.tmdb_id,
            name_en=mv.title_en,
            name_zh=mv.title_zh,
            original_name=mv.original_title,
            original_language=mv.original_language,
            first_air_date=mv.release_date,
            overview_en=mv.overview_en,
            overview_zh=mv.overview_zh,
            companies=mv.companies,
            genre_ids=mv.genre_ids,
            keywords=mv.keywords,
        )
        sc = screen(fake_tv, rules, theme_names)
        for key, origin in sc.themes.items():
            tid = theme_ids.get(key)
            if tid:
                title.themes.append(TitleTheme(theme_id=tid, origin=origin, confirmed=False))
    return title


def _create_title_from_tmdb_series(
    s: Session,
    tv: TmdbSeries,
    *,
    brands: list[Brand],
    theme_ids: dict[str, int],
    rules,
    theme_names: dict[str, str],
    run_id: int | None,
) -> Title:
    tv_nets = {nid for nid, _ in tv.networks}
    tv_comps = {cid for cid, _ in tv.companies}
    brand = next(
        (
            b
            for b in brands
            if (tv_nets & set(b.tmdb_networks or [])) or (tv_comps & set(b.tmdb_companies or []))
        ),
        None,
    )
    title = Title(
        kind="series",
        title_en=tv.name_en,
        title_zh=tv.name_zh,
        title_original=tv.original_name,
        original_language=tv.original_language,
        year=tv.first_air_date.year if tv.first_air_date else None,
        release_date=tv.first_air_date,
        overview_en=tv.overview_en,
        overview_zh=tv.overview_zh,
        brand_id=brand.id if brand else None,
        producers=[name for _, name in tv.companies if name],
        discovered_via="jellyfin",
        tracking_status="",
        upcoming_date=tv.next_air_date,
        poster_path=tv.poster_path,
        backdrop_path=tv.backdrop_path,
        zh_origin="tmdb" if (tv.name_zh or tv.overview_zh) else None,
    )
    s.add(title)
    set_tracking(
        s,
        title,
        INCLUDED,
        reason="Jellyfin 已有纪录剧集自动建档",
        actor=JELLYFIN_ACTOR,
        run_id=run_id,
    )
    s.flush()
    _add_ref_if_absent(s, "title", title.id, "tmdb", f"tv/{tv.tmdb_id}")
    if tv.imdb_id:
        _add_ref_if_absent(s, "title", title.id, "imdb", tv.imdb_id)
    if tv.vote_count:
        s.add(
            Rating(
                entity_type="title",
                entity_id=title.id,
                source="tmdb",
                score=tv.vote_average,
                votes=tv.vote_count,
            )
        )
    if rules is not None:
        sc = screen(tv, rules, theme_names, brand_default=(brand.default_themes if brand else ()))
        for key, origin in sc.themes.items():
            tid = theme_ids.get(key)
            if tid:
                title.themes.append(TitleTheme(theme_id=tid, origin=origin, confirmed=False))
    for ts in tv.seasons:
        if ts.number == 0:
            continue
        se = Season(
            season_number=ts.number,
            name=ts.name,
            air_date=ts.air_date,
            episode_count=ts.episode_count,
            poster_path=ts.poster_path,
            overview_en=ts.overview,
            library_status=MISSING,
        )
        title.seasons.append(se)
        s.flush()
        if ts.tmdb_id:
            _add_ref_if_absent(s, "season", se.id, "tmdb", f"season/{ts.tmdb_id}")
    return title


def _add_ref_if_absent(
    s: Session, entity_type: str, entity_id: int, source: str, external_id: str
) -> None:
    exists = s.scalar(
        select(ExternalRef.id).where(
            ExternalRef.source == source, ExternalRef.external_id == external_id
        )
    )
    if exists is None:
        s.add(
            ExternalRef(
                entity_type=entity_type,
                entity_id=entity_id,
                source=source,
                external_id=external_id,
                match_method="source",
            )
        )


def _reconcile(
    s: Session,
    items: list[JellyfinMediaItem],
    result: JellyfinSyncResult,
    *,
    run_id: int | None,
) -> None:
    now = utcnow()

    # 1. 预加载编号索引、现有 Jellyfin 缓存、作品与季集结构
    tmdb_refs: dict[str, tuple[str, int]] = {}
    imdb_refs: dict[str, tuple[str, int]] = {}
    youtube_refs: dict[str, tuple[str, int]] = {}
    jf_refs: dict[str, ExternalRef] = {}
    for ref in s.scalars(select(ExternalRef)):
        if ref.source == "tmdb":
            tmdb_refs[ref.external_id] = (ref.entity_type, ref.entity_id)
        elif ref.source == "imdb":
            imdb_refs[ref.external_id.lower()] = (ref.entity_type, ref.entity_id)
        elif ref.source == "youtube":
            youtube_refs[ref.external_id] = (ref.entity_type, ref.entity_id)
        elif ref.source == "jellyfin":
            jf_refs[ref.external_id] = ref

    titles_by_id: dict[int, Title] = {
        t.id: t
        for t in s.scalars(
            select(Title).options(
                selectinload(Title.series_watch),
                selectinload(Title.seasons).selectinload(Season.episodes),
            )
        )
    }
    seasons_by_id: dict[int, Season] = {}
    seasons_by_key: dict[tuple[int, int], Season] = {}
    episodes_by_id: dict[int, Episode] = {}
    episodes_by_key: dict[tuple[int, int, int], Episode] = {}
    for t in titles_by_id.values():
        for se in t.seasons:
            seasons_by_id[se.id] = se
            seasons_by_key[(t.id, se.season_number)] = se
            for ep in se.episodes:
                episodes_by_id[ep.id] = ep
                episodes_by_key[(t.id, se.season_number, ep.episode_number)] = ep

    existing_jf: dict[str, JellyfinItem] = {
        row.jellyfin_id: row for row in s.scalars(select(JellyfinItem))
    }

    def _upsert_row(item: JellyfinMediaItem) -> JellyfinItem:
        row = existing_jf.get(item.jellyfin_id)
        if row is None:
            row = JellyfinItem(
                jellyfin_id=item.jellyfin_id, item_type=item.item_type, name=item.name
            )
            s.add(row)
            existing_jf[item.jellyfin_id] = row
        row.item_type = item.item_type
        row.name = item.name
        row.original_title = item.original_title
        row.overview = item.overview
        row.year = item.year
        row.parent_jellyfin_id = item.parent_jellyfin_id
        row.season_number = item.season_number
        row.episode_number = item.episode_number
        row.tmdb_id = item.tmdb_id
        row.imdb_id = item.imdb_id
        row.path = item.path
        row.present = True
        row.last_seen_at = now
        row.synced_at = now
        return row

    def _valid_entity(etype: str | None, eid: int | None) -> bool:
        if not etype or eid is None:
            return False
        if etype == "title":
            return eid in titles_by_id
        if etype == "season":
            return eid in seasons_by_id
        if etype == "episode":
            return eid in episodes_by_id
        return False

    def _upsert_jf_ref(jf_id: str, etype: str, eid: int, method: str) -> None:
        m = "manual" if method == "manual" else "id"
        ref = jf_refs.get(jf_id)
        if ref is None:
            ref = ExternalRef(
                entity_type=etype,
                entity_id=eid,
                source="jellyfin",
                external_id=jf_id,
                match_method=m,
            )
            s.add(ref)
            jf_refs[jf_id] = ref
        else:
            ref.entity_type = etype
            ref.entity_id = eid
            ref.match_method = m

    # 2. 按层级分组：Series/Movie/Video → Season → Episode
    top_items = [x for x in items if x.item_type not in ("Season", "Episode")]
    season_items = [x for x in items if x.item_type == "Season"]
    episode_items = [x for x in items if x.item_type == "Episode"]

    seen_ids: set[str] = {x.jellyfin_id for x in items}
    series_jf_to_title: dict[str, int] = {}
    outside_series_jf: set[str] = set()
    ignored_series_jf: set[str] = set()

    # 记录本轮精确命中的目标集合
    hit_title_ids: set[int] = set()
    have_title_ids: set[int] = set()
    have_season_ids: set[int] = set()
    have_episode_ids: set[int] = set()
    # 普通剧按季统计本轮实际命中的独立 Jellyfin 单集数，避免半残季被误标成整季已入库
    season_matched_directly: set[int] = set()
    season_matched_jf_episodes: dict[int, set[str]] = {}
    partial_season_ids: set[int] = set()
    title_zh_sources: dict[int, JellyfinMediaItem] = {}
    episode_zh_sources: dict[int, JellyfinMediaItem] = {}
    preview_map: dict[tuple[str, int], MatchPreview] = {}

    # Pass A: Movie / Series / Video
    for item in top_items:
        row = _upsert_row(item)
        if row.match_method == "manual" and _valid_entity(row.entity_type, row.entity_id):
            result.manual_reused += 1
            if row.entity_type == "title" and row.entity_id is not None:
                hit_title_ids.add(row.entity_id)
                t = titles_by_id[row.entity_id]
                if item.item_type == "Series":
                    series_jf_to_title[item.jellyfin_id] = t.id
                elif t.kind != "series":
                    have_title_ids.add(t.id)
                title_zh_sources[t.id] = item
                _upsert_jf_ref(item.jellyfin_id, "title", t.id, "manual")
                result.matched_titles += 1
                preview_map[("title", t.id)] = MatchPreview(
                    jf_name=item.name,
                    jf_type=item.item_type,
                    target_label=t.display_title,
                    method="manual",
                )
            continue

        if row.ignored:
            if item.item_type == "Series":
                ignored_series_jf.add(item.jellyfin_id)
            result.ignored_items += 1
            continue

        matched_tid: int | None = None
        method: str | None = None
        if item.tmdb_id:
            prefix = "tv" if item.item_type == "Series" else "movie"
            hit = tmdb_refs.get(f"{prefix}/{item.tmdb_id}")
            if hit and hit[0] == "title" and hit[1] in titles_by_id:
                matched_tid, method = hit[1], "tmdb"
        if matched_tid is None and item.imdb_id:
            hit = imdb_refs.get(item.imdb_id.lower())
            if hit and hit[0] == "title" and hit[1] in titles_by_id:
                matched_tid, method = hit[1], "imdb"
        if matched_tid is None and item.youtube_id:
            hit = youtube_refs.get(item.youtube_id)
            if hit and hit[0] == "title" and hit[1] in titles_by_id:
                matched_tid, method = hit[1], "youtube"

        if matched_tid is not None and method is not None:
            row.entity_type = "title"
            row.entity_id = matched_tid
            row.match_method = method
            _upsert_jf_ref(item.jellyfin_id, "title", matched_tid, method)
            t = titles_by_id[matched_tid]
            hit_title_ids.add(t.id)
            if item.item_type == "Series":
                series_jf_to_title[item.jellyfin_id] = t.id
            elif t.kind != "series":
                have_title_ids.add(t.id)
            title_zh_sources[t.id] = item
            result.matched_titles += 1
            preview_map[("title", t.id)] = MatchPreview(
                jf_name=item.name,
                jf_type=item.item_type,
                target_label=t.display_title,
                method=method,
            )
        else:
            row.entity_type = None
            row.entity_id = None
            if item.has_external_id:
                row.match_method = "outside"
                if item.item_type == "Series":
                    outside_series_jf.add(item.jellyfin_id)
                result.skipped_outside += 1
            else:
                row.match_method = None
                result.unmatched_items += 1
                result.unmatched_names.append(f"[{item.item_type}] {item.name}")

    # Pass B: Season
    for item in season_items:
        row = _upsert_row(item)
        if row.match_method == "manual" and _valid_entity(row.entity_type, row.entity_id):
            result.manual_reused += 1
            if row.entity_type == "season" and row.entity_id is not None:
                se = seasons_by_id[row.entity_id]
                t = titles_by_id[se.title_id]
                hit_title_ids.add(t.id)
                if not t.per_episode:
                    season_matched_directly.add(se.id)
                _upsert_jf_ref(item.jellyfin_id, "season", se.id, "manual")
                result.matched_seasons += 1
            continue

        if row.ignored or (
            item.parent_jellyfin_id and item.parent_jellyfin_id in ignored_series_jf
        ):
            result.ignored_items += 1
            continue

        matched_se: Season | None = None
        method = None
        if item.tmdb_id:
            hit = tmdb_refs.get(f"season/{item.tmdb_id}")
            if hit and hit[0] == "season" and hit[1] in seasons_by_id:
                matched_se, method = seasons_by_id[hit[1]], "tmdb"
        if matched_se is None and item.parent_jellyfin_id in series_jf_to_title:
            parent_tid = series_jf_to_title[item.parent_jellyfin_id]
            if item.season_number is not None:
                matched_se = seasons_by_key.get((parent_tid, item.season_number))
                if matched_se is not None:
                    method = "parent"

        if matched_se is not None and method is not None:
            row.entity_type = "season"
            row.entity_id = matched_se.id
            row.match_method = method
            _upsert_jf_ref(item.jellyfin_id, "season", matched_se.id, method)
            t = titles_by_id[matched_se.title_id]
            hit_title_ids.add(t.id)
            if not t.per_episode:
                season_matched_directly.add(matched_se.id)
            result.matched_seasons += 1
            preview_map[("season", matched_se.id)] = MatchPreview(
                jf_name=item.name,
                jf_type="Season",
                target_label=f"{t.display_title} S{matched_se.season_number:02d}",
                method=method,
            )
        else:
            row.entity_type = None
            row.entity_id = None
            parent_known = bool(
                item.parent_jellyfin_id
                and (
                    item.parent_jellyfin_id in outside_series_jf
                    or item.parent_jellyfin_id in series_jf_to_title
                )
            )
            if item.has_external_id or parent_known:
                row.match_method = "outside"
                result.skipped_outside += 1
            else:
                row.match_method = None
                result.unmatched_items += 1

    # Pass C: Episode
    for item in episode_items:
        row = _upsert_row(item)
        if row.match_method == "manual" and _valid_entity(row.entity_type, row.entity_id):
            result.manual_reused += 1
            if row.entity_type == "episode" and row.entity_id is not None:
                ep = episodes_by_id[row.entity_id]
                se = seasons_by_id[ep.season_id]
                t = titles_by_id[se.title_id]
                hit_title_ids.add(t.id)
                if t.per_episode:
                    have_episode_ids.add(ep.id)
                else:
                    season_matched_jf_episodes.setdefault(se.id, set()).add(item.jellyfin_id)
                episode_zh_sources[ep.id] = item
                _upsert_jf_ref(item.jellyfin_id, "episode", ep.id, "manual")
                result.matched_episodes += 1
            elif row.entity_type == "season" and row.entity_id is not None:
                se = seasons_by_id[row.entity_id]
                t = titles_by_id[se.title_id]
                hit_title_ids.add(t.id)
                if not t.per_episode:
                    season_matched_jf_episodes.setdefault(se.id, set()).add(item.jellyfin_id)
                _upsert_jf_ref(item.jellyfin_id, "season", se.id, "manual")
                result.matched_seasons += 1
            continue

        if row.ignored or (
            item.parent_jellyfin_id and item.parent_jellyfin_id in ignored_series_jf
        ):
            result.ignored_items += 1
            continue

        matched_ep: Episode | None = None
        matched_se_fallback: Season | None = None
        method = None
        if item.tmdb_id:
            hit = tmdb_refs.get(f"episode/{item.tmdb_id}")
            if hit and hit[0] == "episode" and hit[1] in episodes_by_id:
                matched_ep, method = episodes_by_id[hit[1]], "tmdb"
        if matched_ep is None and item.imdb_id:
            hit = imdb_refs.get(item.imdb_id.lower())
            if hit and hit[0] == "episode" and hit[1] in episodes_by_id:
                matched_ep, method = episodes_by_id[hit[1]], "imdb"
        if matched_ep is None and item.parent_jellyfin_id in series_jf_to_title:
            parent_tid = series_jf_to_title[item.parent_jellyfin_id]
            parent_title = titles_by_id[parent_tid]
            eff_season_num = item.season_number
            if eff_season_num is None and len(parent_title.seasons) == 1:
                eff_season_num = parent_title.seasons[0].season_number
            if eff_season_num is not None and item.episode_number is not None:
                matched_ep = episodes_by_key.get((parent_tid, eff_season_num, item.episode_number))
                if matched_ep is not None:
                    method = "parent"
            if matched_ep is None and eff_season_num is not None:
                # 普通系列尚未按需加载单集行时，按父剧 + 季号落到 Season，确保该季标为已入库
                se = seasons_by_key.get((parent_tid, eff_season_num))
                if se is not None:
                    matched_se_fallback = se
                    method = "parent"

        if matched_ep is not None and method is not None:
            row.entity_type = "episode"
            row.entity_id = matched_ep.id
            row.match_method = method
            _upsert_jf_ref(item.jellyfin_id, "episode", matched_ep.id, method)
            se = seasons_by_id[matched_ep.season_id]
            t = titles_by_id[se.title_id]
            hit_title_ids.add(t.id)
            if t.per_episode:
                have_episode_ids.add(matched_ep.id)
            else:
                season_matched_jf_episodes.setdefault(se.id, set()).add(item.jellyfin_id)
            episode_zh_sources[matched_ep.id] = item
            result.matched_episodes += 1
            preview_map[("episode", matched_ep.id)] = MatchPreview(
                jf_name=item.name,
                jf_type="Episode",
                target_label=(
                    f"{t.display_title} S{se.season_number:02d}E{matched_ep.episode_number:02d}"
                ),
                method=method,
            )
        elif matched_se_fallback is not None and method is not None:
            row.entity_type = "season"
            row.entity_id = matched_se_fallback.id
            row.match_method = method
            _upsert_jf_ref(item.jellyfin_id, "season", matched_se_fallback.id, method)
            t = titles_by_id[matched_se_fallback.title_id]
            hit_title_ids.add(t.id)
            if not t.per_episode:
                season_matched_jf_episodes.setdefault(matched_se_fallback.id, set()).add(
                    item.jellyfin_id
                )
                if ("season", matched_se_fallback.id) not in preview_map:
                    preview_map[("season", matched_se_fallback.id)] = MatchPreview(
                        jf_name=item.name,
                        jf_type="Episode→Season",
                        target_label=f"{t.display_title} S{matched_se_fallback.season_number:02d}",
                        method=method,
                    )
            result.matched_episodes += 1
        else:
            row.entity_type = None
            row.entity_id = None
            parent_known = bool(
                item.parent_jellyfin_id
                and (
                    item.parent_jellyfin_id in outside_series_jf
                    or item.parent_jellyfin_id in series_jf_to_title
                )
            )
            if item.has_external_id or parent_known:
                row.match_method = "outside"
                result.skipped_outside += 1
            else:
                row.match_method = None
                result.unmatched_items += 1

    # 2.5 普通剧按季判定整季已入库 vs 半残季（v0.3.3：防止 3/6 集或 2/10 集被误标成整季已入库）
    for sid in season_matched_directly | set(season_matched_jf_episodes):
        se = seasons_by_id.get(sid)
        if se is None:
            continue
        t = titles_by_id.get(se.title_id)
        if t is None or t.per_episode:
            continue
        ep_hits = len(season_matched_jf_episodes.get(sid, ()))
        expected = se.episode_count or len(se.episodes) or 0
        if ep_hits > 0:
            if expected > 0 and ep_hits < expected:
                partial_season_ids.add(sid)
            else:
                have_season_ids.add(sid)
        elif sid in season_matched_directly:
            have_season_ids.add(sid)
    result.partial_seasons = len(partial_season_ids)

    # 3. 标记本轮未再出现的旧缓存项
    for jf_id, row in existing_jf.items():
        if jf_id not in seen_ids and row.present:
            row.present = False

    # 4. 自动收录（一切以 Jellyfin 有的为最优先）
    for tid in sorted(hit_title_ids):
        t = titles_by_id[tid]
        if t.tracking_status != INCLUDED:
            old_st = t.tracking_status
            if set_tracking(
                s,
                t,
                INCLUDED,
                reason="Jellyfin 已入库自动收录",
                actor=JELLYFIN_ACTOR,
                run_id=run_id,
            ):
                result.promoted_included += 1
                pv = preview_map.get(("title", tid))
                if pv is not None:
                    pv.promoted_from = old_st

    # 5. 片源状态标为已入库（作品 / 季 / 集）
    for tid in sorted(have_title_ids):
        t = titles_by_id[tid]
        if set_library(s, t, HAVE, actor=JELLYFIN_ACTOR, reason="Jellyfin 同步匹配", run_id=run_id):
            result.library_marked_have += 1
            if ("title", tid) in preview_map:
                preview_map[("title", tid)].marked_have = True

    for sid in sorted(have_season_ids):
        se = seasons_by_id[sid]
        if set_library(
            s, se, HAVE, actor=JELLYFIN_ACTOR, reason="Jellyfin 同步匹配", run_id=run_id
        ):
            result.library_marked_have += 1
            if ("season", sid) in preview_map:
                preview_map[("season", sid)].marked_have = True

    for eid in sorted(have_episode_ids):
        ep = episodes_by_id[eid]
        se = seasons_by_id[ep.season_id]
        t = titles_by_id[se.title_id]
        if (
            t.per_episode
            and ep.tracking_status != INCLUDED
            and set_episode_tracking(
                s,
                ep,
                INCLUDED,
                reason="Jellyfin 已入库自动收录",
                actor=JELLYFIN_ACTOR,
                run_id=run_id,
            )
        ):
            result.promoted_episodes += 1
        if set_library(
            s, ep, HAVE, actor=JELLYFIN_ACTOR, reason="Jellyfin 同步匹配", run_id=run_id
        ):
            result.library_marked_have += 1
            if ("episode", eid) in preview_map:
                preview_map[("episode", eid)].marked_have = True

    # 6. 中文译名与简介对齐（manual > jellyfin > tmdb > llm）
    for tid, jf_item in title_zh_sources.items():
        t = titles_by_id[tid]
        if apply_zh_from_jellyfin_title(t, jf_item.name, jf_item.overview):
            result.zh_titles_updated += 1
            if ("title", tid) in preview_map:
                preview_map[("title", tid)].zh_updated = True

    for eid, jf_item in episode_zh_sources.items():
        ep = episodes_by_id[eid]
        if apply_zh_from_jellyfin_episode(ep, jf_item.name, jf_item.overview):
            result.zh_episodes_updated += 1
            if ("episode", eid) in preview_map:
                preview_map[("episode", eid)].zh_updated = True

    # 7. 安全回退：仅回退“上一条片源事件为 jellyfin 且本轮不再存在”的条目（永不覆盖人工）
    latest_lib_actor = _latest_library_actors(s)

    for tid, t in titles_by_id.items():
        if t.kind == "series":
            continue
        if (
            t.library_status == HAVE
            and tid not in have_title_ids
            and latest_lib_actor.get(("title", tid)) == JELLYFIN_ACTOR
            and set_library(
                s, t, MISSING, actor=JELLYFIN_ACTOR, reason="Jellyfin 库中已移除", run_id=run_id
            )
        ):
            result.library_reverted_missing += 1
            result.reverted_labels.append(t.display_title)

    for sid, se in seasons_by_id.items():
        t = titles_by_id[se.title_id]
        if t.per_episode:
            continue
        if (
            se.library_status == HAVE
            and sid not in have_season_ids
            and latest_lib_actor.get(("season", sid)) == JELLYFIN_ACTOR
        ):
            revert_reason = (
                "Jellyfin 仅入库部分分集" if sid in partial_season_ids else "Jellyfin 库中已移除"
            )
            if set_library(
                s, se, MISSING, actor=JELLYFIN_ACTOR, reason=revert_reason, run_id=run_id
            ):
                result.library_reverted_missing += 1
                result.reverted_labels.append(f"{t.display_title} S{se.season_number:02d}")

    for eid, ep in episodes_by_id.items():
        se = seasons_by_id[ep.season_id]
        t = titles_by_id[se.title_id]
        if not t.per_episode:
            continue
        if (
            ep.library_status == HAVE
            and eid not in have_episode_ids
            and latest_lib_actor.get(("episode", eid)) == JELLYFIN_ACTOR
            and set_library(
                s, ep, MISSING, actor=JELLYFIN_ACTOR, reason="Jellyfin 库中已移除", run_id=run_id
            )
        ):
            result.library_reverted_missing += 1
            result.reverted_labels.append(
                f"{t.display_title} S{se.season_number:02d}E{ep.episode_number:02d}"
            )

    result.previews = list(preview_map.values())
    s.flush()


def _latest_library_actors(s: Session) -> dict[tuple[str, int], str]:
    """查出每个实体最近一次 library 状态事件的 actor（用于回退保护）。"""
    last_ids = (
        select(func.max(StatusEvent.id))
        .where(StatusEvent.field == "library")
        .group_by(StatusEvent.entity_type, StatusEvent.entity_id)
    )
    rows = s.execute(
        select(StatusEvent.entity_type, StatusEvent.entity_id, StatusEvent.actor).where(
            StatusEvent.id.in_(last_ids)
        )
    ).all()
    return {(etype, int(eid)): actor for etype, eid, actor in rows}
