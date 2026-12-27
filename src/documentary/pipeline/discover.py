"""发现新内容：`doc discover`（v0.2：支持 TMDB 品牌/重点栏目 + YouTube 频道 + 单集主题自动标定）。

流程：同步清单 → 逐个重点栏目 / 品牌 / YouTube 频道抓取 → 初筛 → 写库 → 更新各自检查时间。
- 重点栏目：每次重取详情，补上新季、新集并自动给单集打内容主题（不覆盖人工确认），直接“已收录”。
- 品牌：首次从品牌起始年份全量发现，以后按上次成功时间往前多查 30 天增量发现；已入库跳过。
- YouTube 频道：利用 uploads playlist 倒序拉取（极省配额），过滤直播与低于 10 分钟的视频；
  精选频道（auto_include=true）未命中排除规则直接“已收录”，命中疑似排除规则进“待审核”。
- dry-run：照常抓取和初筛，最后整体回滚，不写数据库也不写 raw.db。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

import httpx
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, selectinload

from documentary.core.config import Catalog, Include, Settings
from documentary.core.http import NotFound, SourceError
from documentary.core.models import (
    Brand,
    Channel,
    Episode,
    EpisodeTheme,
    ExternalRef,
    Rating,
    Season,
    SeriesWatch,
    SourceCheckpoint,
    Theme,
    Title,
    TitleTheme,
    YoutubeVideo,
    utcnow,
)
from documentary.core.raw import RawStore
from documentary.pipeline.catalog import sync_catalog
from documentary.pipeline.prescreen import (
    EXCLUDE,
    Screening,
    classify_episode,
    screen,
    screen_video,
)
from documentary.pipeline.states import (
    INCLUDED,
    MISSING,
    PENDING,
    UPCOMING,
    set_tracking,
)
from documentary.sources.tmdb import Tmdb, TmdbMovie, TmdbSeries
from documentary.sources.youtube import Youtube, YoutubeVideoItem, has_cjk

log = logging.getLogger(__name__)

# 增量查询往前多查一段，防止晚录入或边界条目漏掉（重复的会按编号跳过）
OVERLAP = timedelta(days=30)


@dataclass
class NewItem:
    tmdb_id: int | None
    title: str
    year: int | None
    status: str
    suggestion: str | None
    reasons: list[str]
    external_id: str = ""


@dataclass
class TargetResult:
    key: str  # brand:UK-2 / series:nova / channel:veritasium
    label: str
    since: date | None = None
    found: int = 0
    known: int = 0
    filtered: int = 0
    new: list[NewItem] = field(default_factory=list)
    updated: int = 0
    seasons_added: int = 0
    episodes_added: int = 0
    error: str | None = None
    skipped: bool = False  # 前面出了致命错误，没有运行


@dataclass
class DiscoverResult:
    dry_run: bool
    targets: list[TargetResult] = field(default_factory=list)
    requests: int = 0
    fatal: str | None = None

    @property
    def status(self) -> str:
        failed = [t for t in self.targets if t.error or t.skipped]
        if not failed:
            return "success"
        return "failed" if len(failed) == len(self.targets) else "partial"

    def stats(self) -> dict:
        return {
            "dry_run": self.dry_run,
            "requests": self.requests,
            "new": sum(len(t.new) for t in self.targets),
            "targets": {
                t.key: {
                    "found": t.found,
                    "known": t.known,
                    "filtered": t.filtered,
                    "new": len(t.new),
                    "updated": t.updated,
                    "seasons_added": t.seasons_added,
                    "episodes_added": t.episodes_added,
                    "error": t.error,
                    "skipped": t.skipped,
                }
                for t in self.targets
            },
            "fatal": self.fatal,
        }


class TargetNotFound(ValueError):
    pass


def discover_tmdb(
    engine: Engine,
    settings: Settings,
    catalog: Catalog,
    *,
    brand: str | None = None,
    series: str | None = None,
    full: bool = False,
    dry_run: bool = False,
    run_id: int | None = None,
    progress: Callable[[str], None] = lambda _msg: None,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] | None = None,
    today: date | None = None,
) -> DiscoverResult:
    today = today or datetime.now(UTC).date()
    result = DiscoverResult(dry_run=dry_run)
    raw = None if dry_run else RawStore(settings.raw_db_path)
    tmdb = None
    with Session(engine) as s:
        try:
            sync_catalog(s, catalog)
            if not dry_run:
                s.commit()  # 清单先提交，后面某个品牌失败回滚时不会连带撤掉
            targets = _pick_tmdb_targets(s, brand, series)
            tmdb = Tmdb(settings, raw, transport=transport, sleep=sleep)
            job = _TmdbJob(s, tmdb, catalog, run_id, today, dry_run, progress, full=full)
            for target in targets:
                tr = TargetResult(*_target_key(target))
                result.targets.append(tr)
                if result.fatal:
                    tr.skipped = True
                    continue
                progress(f"[{tr.label}] 开始")
                try:
                    if isinstance(target, SeriesWatch):
                        job.run_series(target, tr)
                    else:
                        job.run_brand(target, tr)
                except SourceError as e:
                    tr.error = str(e)
                    job.checkpoint_failed(tr.key, tr.error)
                    if e.fatal:
                        result.fatal = tr.error
                    progress(f"[{tr.label}] 失败：{tr.error}")
                    continue
                job.checkpoint_ok(tr.key)
                progress(
                    f"[{tr.label}] 完成：新增 {len(tr.new)}，更新 {tr.updated}"
                    + (f"，新季 {tr.seasons_added}" if tr.seasons_added else "")
                    + (f"，新集 {tr.episodes_added}" if tr.episodes_added else "")
                )
        finally:
            if tmdb:
                result.requests = tmdb.requests
                tmdb.close()
            if raw:
                raw.close()
            if dry_run:
                s.rollback()
    return result


def discover_youtube(
    engine: Engine,
    settings: Settings,
    catalog: Catalog,
    *,
    channel: str | None = None,
    dry_run: bool = False,
    run_id: int | None = None,
    progress: Callable[[str], None] = lambda _msg: None,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] | None = None,
    today: date | None = None,
) -> DiscoverResult:
    today = today or datetime.now(UTC).date()
    result = DiscoverResult(dry_run=dry_run)
    raw = None if dry_run else RawStore(settings.raw_db_path)
    yt = None
    with Session(engine) as s:
        try:
            sync_catalog(s, catalog)
            if not dry_run:
                s.commit()
            targets = _pick_youtube_targets(s, channel)
            yt = Youtube(settings, raw, transport=transport, sleep=sleep)
            job = _YoutubeJob(s, yt, catalog, run_id, today, dry_run, progress)
            for ch in targets:
                tr = TargetResult(f"channel:{ch.key}", f"YT {ch.name}")
                result.targets.append(tr)
                if result.fatal:
                    tr.skipped = True
                    continue
                progress(f"[{tr.label}] 开始")
                try:
                    job.run_channel(ch, tr)
                except SourceError as e:
                    tr.error = str(e)
                    job.checkpoint_failed(tr.key, tr.error)
                    if e.fatal:
                        result.fatal = tr.error
                    progress(f"[{tr.label}] 失败：{tr.error}")
                    continue
                job.checkpoint_ok(tr.key)
                progress(
                    f"[{tr.label}] 完成：发现 {tr.found}，已知 {tr.known}，"
                    f"过滤 {tr.filtered}，新增 {len(tr.new)}"
                )
        finally:
            if yt:
                result.requests = yt.requests
                yt.close()
            if raw:
                raw.close()
            if dry_run:
                s.rollback()
    return result


def sync_includes(
    engine: Engine,
    settings: Settings,
    catalog: Catalog,
    *,
    dry_run: bool = False,
    run_id: int | None = None,
    progress: Callable[[str], None] = lambda _msg: None,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] | None = None,
    today: date | None = None,
) -> DiscoverResult:
    """导入 config/includes.yaml 中已填 TMDB 编号的经典作品（直接标为已收录，幂等跳过已有）。"""
    today = today or datetime.now(UTC).date()
    result = DiscoverResult(dry_run=dry_run)
    tr = TargetResult("includes", "经典回补 (includes.yaml)")
    result.targets.append(tr)
    items = [inc for inc in catalog.includes if inc.tmdb_id is not None]
    tr.found = len(items)
    if not items:
        return result

    raw = None if dry_run else RawStore(settings.raw_db_path)
    tmdb = None
    with Session(engine) as s:
        try:
            sync_catalog(s, catalog)
            if not dry_run:
                s.commit()
            tmdb = Tmdb(settings, raw, transport=transport, sleep=sleep)
            job = _TmdbJob(s, tmdb, catalog, run_id, today, dry_run, progress)
            for inc in items:
                try:
                    job.run_include(inc, tr)
                except SourceError as e:
                    if e.fatal:
                        result.fatal = str(e)
                        tr.error = str(e)
                        break
                    log.warning(
                        "经典回补 %s (%s/%s) 失败，跳过：%s", inc.title, inc.kind, inc.tmdb_id, e
                    )
                    progress(f"[经典回补] 跳过 {inc.title}：{e}")
            if not result.fatal:
                job.commit()
        finally:
            if tmdb:
                result.requests = tmdb.requests
                tmdb.close()
            if raw:
                raw.close()
            if dry_run:
                s.rollback()
    return result


def reclassify_episodes(
    engine: Engine,
    catalog: Catalog,
    *,
    series_key: str | None = None,
    dry_run: bool = False,
) -> dict[str, int]:
    """批量重跑长青栏目单集内容主题自动标定（绝不覆盖人工确认过的单集）。"""
    stats = {
        "series": 0,
        "episodes_scanned": 0,
        "episodes_classified": 0,
        "episodes_unclassified": 0,
        "skipped_confirmed": 0,
    }
    with Session(engine) as s:
        sync_catalog(s, catalog)
        theme_ids = {t.key: t.id for t in s.scalars(select(Theme))}
        q = (
            select(Title)
            .join(SeriesWatch, Title.series_watch_id == SeriesWatch.id)
            .options(
                selectinload(Title.series_watch),
                selectinload(Title.seasons)
                .selectinload(Season.episodes)
                .selectinload(Episode.themes),
            )
            .where(SeriesWatch.per_episode.is_(True))
        )
        if series_key:
            q = q.where(SeriesWatch.key == series_key.lower())
        titles = list(s.scalars(q))
        if series_key and not titles:
            raise TargetNotFound(f"数据库里找不到简称为 {series_key} 的长青栏目")
        stats["series"] = len(titles)
        for title in titles:
            for se in title.seasons:
                for ep in se.episodes:
                    stats["episodes_scanned"] += 1
                    if any(et.confirmed for et in ep.themes):
                        stats["skipped_confirmed"] += 1
                        continue
                    matched = classify_episode(ep.name_en, ep.name_zh, ep.overview, catalog.rules)
                    if matched:
                        stats["episodes_classified"] += 1
                    else:
                        stats["episodes_unclassified"] += 1
                    if not dry_run:
                        ep.themes.clear()
                        s.flush()
                        for key, origin in matched.items():
                            tid = theme_ids.get(key)
                            if tid:
                                ep.themes.append(
                                    EpisodeTheme(theme_id=tid, origin=origin, confirmed=False)
                                )
        if dry_run:
            s.rollback()
        else:
            s.commit()
    return stats


def _pick_tmdb_targets(s: Session, brand: str | None, series: str | None) -> list:
    if brand:
        row = s.scalar(select(Brand).where(Brand.code == brand.upper()))
        if not row or not (row.tmdb_networks or row.tmdb_companies):
            raise TargetNotFound(f"brands.yaml 里没有编号为 {brand} 且填了 TMDB 编号的品牌")
        return [row]
    if series:
        row = s.scalar(select(SeriesWatch).where(SeriesWatch.key == series.lower()))
        if not row or row.tmdb_tv_id is None:
            raise TargetNotFound(f"series.yaml 里没有简称为 {series} 且填了 tmdb_tv_id 的栏目")
        return [row]
    sw = s.scalars(
        select(SeriesWatch)
        .where(SeriesWatch.enabled, SeriesWatch.tmdb_tv_id.is_not(None))
        .order_by(SeriesWatch.id)
    ).all()
    br = s.scalars(select(Brand).where(Brand.enabled).order_by(Brand.id)).all()
    br = [b for b in br if b.tmdb_networks or b.tmdb_companies]
    return [*sw, *br]


def _pick_youtube_targets(s: Session, channel: str | None) -> list[Channel]:
    if channel:
        row = s.scalar(select(Channel).where(Channel.key == channel.lower()))
        if not row or not row.youtube_channel_id:
            raise TargetNotFound(
                f"channels.yaml 里没有简称为 {channel} 且填了 youtube_channel_id 的频道"
            )
        return [row]
    return list(
        s.scalars(
            select(Channel)
            .where(Channel.enabled, Channel.youtube_channel_id.is_not(None))
            .order_by(Channel.id)
        )
    )


def _target_key(t) -> tuple[str, str]:
    if isinstance(t, SeriesWatch):
        return f"series:{t.key}", t.name
    return f"brand:{t.code}", f"{t.code} {t.name}"


class _BaseJob:
    source_name: str = ""

    def __init__(
        self, s: Session, catalog: Catalog, run_id: int | None, today: date, dry_run: bool, progress
    ):
        self.s = s
        self.catalog = catalog
        self.rules = catalog.rules
        self.names = catalog.theme_names()
        self.run_id = run_id
        self.today = today
        self.dry_run = dry_run
        self.progress = progress
        self.theme_ids = {t.key: t.id for t in s.scalars(select(Theme))}

    def commit(self) -> None:
        if self.dry_run:
            self.s.flush()
        else:
            self.s.commit()

    def _checkpoint(self, key: str) -> SourceCheckpoint:
        cp = self.s.scalar(
            select(SourceCheckpoint).where(
                SourceCheckpoint.source == self.source_name, SourceCheckpoint.scope_key == key
            )
        )
        if cp is None:
            cp = SourceCheckpoint(source=self.source_name, scope_key=key, consecutive_failures=0)
            self.s.add(cp)
        return cp

    def checkpoint_ok(self, key: str) -> None:
        cp = self._checkpoint(key)
        cp.last_success_at = cp.last_attempt_at = utcnow()
        cp.consecutive_failures, cp.last_error = 0, None
        self.commit()

    def checkpoint_failed(self, key: str, error: str) -> None:
        if self.dry_run:
            return
        self.s.rollback()
        cp = self._checkpoint(key)
        cp.last_attempt_at = utcnow()
        cp.consecutive_failures = (cp.consecutive_failures or 0) + 1
        cp.last_error = error
        self.s.commit()

    def _ref(self, entity_type: str, entity_id: int, external_id: str, source: str) -> None:
        exists = self.s.scalar(
            select(ExternalRef).where(
                ExternalRef.source == source, ExternalRef.external_id == external_id
            )
        )
        if exists:
            return
        self.s.add(
            ExternalRef(
                entity_type=entity_type,
                entity_id=entity_id,
                source=source,
                external_id=external_id,
                match_method="source",
            )
        )

    def _apply_themes(self, title: Title, sc: Screening) -> None:
        have = {tt.theme_id for tt in title.themes}
        for key, origin in sc.themes.items():
            tid = self.theme_ids.get(key)
            if tid and tid not in have:
                title.themes.append(
                    TitleTheme(theme_id=tid, origin=origin, confirmed=origin == "preset")
                )


class _TmdbJob(_BaseJob):
    source_name = "tmdb"

    def __init__(
        self, s, tmdb: Tmdb, catalog, run_id, today, dry_run, progress, *, full: bool = False
    ):
        super().__init__(s, catalog, run_id, today, dry_run, progress)
        self.tmdb = tmdb
        self.full = full

    def run_series(self, sw: SeriesWatch, tr: TargetResult) -> None:
        tv = self.tmdb.series(sw.tmdb_tv_id)
        tr.found = 1
        sc = screen(tv, self.rules, self.names, preset=sw.themes)
        title = self._find_title(tv.tmdb_id)
        reason = "重点栏目，直接收录"
        if title is None:
            title = self._create_title(tv, sc, brand=self._brand(sw.brand_code), via="series_watch")
            title.series_watch_id = sw.id
            set_tracking(self.s, title, INCLUDED, reason=reason, actor="system", run_id=self.run_id)
            tr.new.append(self._new_item(title, tv, sc))
        else:
            self._update_title(title, tv, sc)
            title.series_watch_id = sw.id
            if title.tracking_status in (PENDING, UPCOMING):
                set_tracking(
                    self.s, title, INCLUDED, reason=reason, actor="system", run_id=self.run_id
                )
            tr.updated = 1
        self._apply_themes(title, sc)
        self.s.flush()
        self._sync_seasons(title, tv, per_episode=sw.per_episode, since_year=sw.since_year, tr=tr)
        self.commit()

    def run_brand(self, b: Brand, tr: TargetResult) -> None:
        cp = self._checkpoint(tr.key)
        if not self.full and cp.last_success_at:
            last = cp.last_success_at
            last = last if last.tzinfo else last.replace(tzinfo=UTC)
            since = (last - OVERLAP).date()
        else:
            since = date(b.start_year, 1, 1)
        tr.since = since
        ids: dict[int, None] = {}
        for kind, values in (("networks", b.tmdb_networks), ("companies", b.tmdb_companies)):
            if values:
                for item in self.tmdb.discover_tv(since=since, **{kind: values}):
                    ids.setdefault(int(item["id"]), None)
        tr.found = len(ids)
        self.progress(f"[{tr.label}] {since} 以来找到 {len(ids)} 部，逐部取详情…")
        for n, tv_id in enumerate(ids, start=1):
            if self._find_title(tv_id) is not None:
                tr.known += 1
                continue
            try:
                tv = self.tmdb.series(tv_id)
            except NotFound:
                log.warning("TMDB 剧集 %s 已不存在，跳过", tv_id)
                continue
            sc = screen(tv, self.rules, self.names, brand_default=b.default_themes)
            title = self._create_title(tv, sc, brand=b, via="brand")
            if tv.first_air_date and tv.first_air_date > self.today:
                status, reason = UPCOMING, f"首播日期 {tv.first_air_date}，未播出"
            else:
                status, reason = PENDING, f"按品牌发现（{b.name}），待审核"
            set_tracking(self.s, title, status, reason=reason, actor="system", run_id=self.run_id)
            self._apply_themes(title, sc)
            self.s.flush()
            self._sync_seasons(title, tv, per_episode=False, since_year=None, tr=None)
            tr.new.append(self._new_item(title, tv, sc))
            self.commit()
            if n % 50 == 0:
                self.progress(f"[{tr.label}] 已处理 {n}/{len(ids)}")

    def run_include(self, inc: Include, tr: TargetResult) -> None:
        if inc.tmdb_id is None:
            return
        prefix = "tv" if inc.kind == "series" else "movie"
        existing = self._find_title_ref(f"{prefix}/{inc.tmdb_id}")
        reason = "经典手动收录（includes.yaml）"
        if existing is not None:
            tr.known += 1
            if existing.tracking_status in (PENDING, UPCOMING):
                set_tracking(
                    self.s, existing, INCLUDED, reason=reason, actor="system", run_id=self.run_id
                )
                tr.updated += 1
            return

        brand = self._brand(inc.brand_code)
        brand_default = brand.default_themes if brand else ()
        self.progress(f"[经典回补] 拉取 {inc.title}（{prefix}/{inc.tmdb_id}）…")
        if inc.kind == "series":
            tv = self.tmdb.series(inc.tmdb_id)
            sc = screen(tv, self.rules, self.names, brand_default=brand_default)
            title = self._create_title(tv, sc, brand=brand, via="manual_include")
            set_tracking(self.s, title, INCLUDED, reason=reason, actor="system", run_id=self.run_id)
            self._apply_themes(title, sc)
            self.s.flush()
            self._sync_seasons(title, tv, per_episode=False, since_year=None, tr=tr)
            tr.new.append(self._new_item(title, tv, sc))
        else:
            mv = self.tmdb.movie(inc.tmdb_id)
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
            sc = screen(fake_tv, self.rules, self.names, brand_default=brand_default)
            title = self._create_movie_title(mv, sc, brand=brand, via="manual_include")
            set_tracking(self.s, title, INCLUDED, reason=reason, actor="system", run_id=self.run_id)
            self._apply_themes(title, sc)
            self.s.flush()
            tr.new.append(
                NewItem(
                    tmdb_id=mv.tmdb_id,
                    external_id=f"TMDB movie/{mv.tmdb_id}",
                    title=title.display_title,
                    year=title.year,
                    status=title.tracking_status,
                    suggestion=sc.suggestion,
                    reasons=sc.reasons,
                )
            )
        self.commit()

    def _find_title_ref(self, external_id: str) -> Title | None:
        ref = self.s.scalar(
            select(ExternalRef).where(
                ExternalRef.source == "tmdb", ExternalRef.external_id == external_id
            )
        )
        return self.s.get(Title, ref.entity_id) if ref else None

    def _find_title(self, tv_id: int) -> Title | None:
        return self._find_title_ref(f"tv/{tv_id}")

    def _create_movie_title(self, mv: TmdbMovie, sc: Screening, *, brand, via: str) -> Title:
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
            brand=brand,
            producers=[name for _id, name in mv.companies if name],
            discovered_via=via,
            tracking_status="",
            library_status=MISSING,
            poster_path=mv.poster_path,
            backdrop_path=mv.backdrop_path,
            zh_origin="tmdb" if (mv.title_zh or mv.overview_zh) else None,
            screen_suggestion=sc.suggestion,
            screen_reasons=sc.reasons,
        )
        self.s.add(title)
        self.s.flush()
        self._ref("title", title.id, f"movie/{mv.tmdb_id}", "tmdb")
        if mv.imdb_id:
            self._ref("title", title.id, mv.imdb_id, "imdb")
        if mv.vote_count:
            record_rating(self.s, "title", title.id, "tmdb", mv.vote_average, mv.vote_count)
        return title

    def _brand(self, code: str | None) -> Brand | None:
        return self.s.scalar(select(Brand).where(Brand.code == code)) if code else None

    def _create_title(self, tv: TmdbSeries, sc: Screening, *, brand, via: str) -> Title:
        title = Title(kind="series", discovered_via=via, tracking_status="", producers=[])
        title.brand = brand
        self._fill(title, tv, sc)
        self.s.add(title)
        self.s.flush()
        self._ref("title", title.id, f"tv/{tv.tmdb_id}", "tmdb")
        if tv.imdb_id:
            self._ref("title", title.id, tv.imdb_id, "imdb")
        self._rating(title, tv)
        return title

    def _update_title(self, title: Title, tv: TmdbSeries, sc: Screening) -> None:
        self._fill(title, tv, sc)
        if tv.imdb_id and not self.s.scalar(
            select(ExternalRef).where(
                ExternalRef.source == "imdb", ExternalRef.external_id == tv.imdb_id
            )
        ):
            self._ref("title", title.id, tv.imdb_id, "imdb")
        self._rating(title, tv)

    def _fill(self, title: Title, tv: TmdbSeries, sc: Screening) -> None:
        title.title_en = tv.name_en
        title.title_original = tv.original_name
        title.original_language = tv.original_language
        title.release_date = tv.first_air_date
        title.year = tv.first_air_date.year if tv.first_air_date else None
        title.overview_en = tv.overview_en
        if title.zh_origin in (None, "tmdb"):
            if tv.name_zh:
                title.title_zh = tv.name_zh
            if tv.overview_zh:
                title.overview_zh = tv.overview_zh
            if tv.name_zh or tv.overview_zh:
                title.zh_origin = "tmdb"
        title.poster_path = tv.poster_path
        title.backdrop_path = tv.backdrop_path
        title.producers = [name for _id, name in tv.companies if name]
        title.upcoming_date = tv.next_air_date
        title.screen_suggestion = sc.suggestion
        title.screen_reasons = sc.reasons

    def _rating(self, title: Title, tv: TmdbSeries) -> None:
        if not tv.vote_count:
            return
        record_rating(self.s, "title", title.id, "tmdb", tv.vote_average, tv.vote_count)

    def _new_item(self, title: Title, tv: TmdbSeries, sc: Screening) -> NewItem:
        return NewItem(
            tmdb_id=tv.tmdb_id,
            external_id=f"TMDB {tv.tmdb_id}",
            title=title.display_title,
            year=title.year,
            status=title.tracking_status,
            suggestion=sc.suggestion,
            reasons=sc.reasons,
        )

    def _sync_seasons(
        self,
        title: Title,
        tv: TmdbSeries,
        *,
        per_episode: bool,
        since_year: int | None,
        tr: TargetResult | None,
    ) -> None:
        existing = {se.season_number: se for se in title.seasons}
        latest = max((x.number for x in tv.seasons if x.number > 0), default=0)
        for ts in tv.seasons:
            if ts.number == 0:  # 第 0 季是特辑，默认不收
                continue
            if since_year and ts.air_date and ts.air_date.year < since_year:
                continue
            se = existing.get(ts.number)
            is_new = se is None
            if is_new:
                se = Season(
                    season_number=ts.number, library_status=None if per_episode else MISSING
                )
                title.seasons.append(se)
                if tr:
                    tr.seasons_added += 1
            changed = se.episode_count != ts.episode_count
            se.name, se.air_date, se.episode_count = ts.name, ts.air_date, ts.episode_count
            if ts.poster_path:
                se.poster_path = ts.poster_path
            if ts.overview:
                se.overview_en = ts.overview
            self.s.flush()
            if ts.tmdb_id:
                self._ref("season", se.id, f"season/{ts.tmdb_id}", "tmdb")
            if per_episode and (is_new or changed or ts.number == latest):
                self._sync_episodes(tv.tmdb_id, se, since_year, tr)

    def _sync_episodes(
        self, tv_id: int, se: Season, since_year: int | None, tr: TargetResult | None
    ) -> None:
        episodes = self.tmdb.season(tv_id, se.season_number)
        existing = {e.episode_number: e for e in se.episodes}
        for te in episodes:
            if since_year and te.air_date and te.air_date.year < since_year:
                continue
            ep = existing.get(te.number)
            if ep is None:
                ep = Episode(
                    episode_number=te.number,
                    tracking_status=PENDING,
                    library_status=MISSING,
                )
                se.episodes.append(ep)
                if tr:
                    tr.episodes_added += 1
            ep.name_en, ep.air_date = te.name, te.air_date
            ep.runtime_min, ep.overview = te.runtime, te.overview
            if te.still_path:
                ep.still_path = te.still_path
            self.s.flush()
            self._apply_episode_themes(ep)
            if te.tmdb_id:
                self._ref("episode", ep.id, f"episode/{te.tmdb_id}", "tmdb")

    def _apply_episode_themes(self, ep: Episode) -> None:
        if any(et.confirmed for et in ep.themes):
            return
        matched = classify_episode(ep.name_en, ep.name_zh, ep.overview, self.rules)
        have = {et.theme_id for et in ep.themes}
        for key, origin in matched.items():
            tid = self.theme_ids.get(key)
            if tid and tid not in have:
                ep.themes.append(EpisodeTheme(theme_id=tid, origin=origin, confirmed=False))
                have.add(tid)


class _YoutubeJob(_BaseJob):
    source_name = "youtube"

    def __init__(self, s, yt: Youtube, catalog, run_id, today, dry_run, progress):
        super().__init__(s, catalog, run_id, today, dry_run, progress)
        self.yt = yt

    def run_channel(self, ch: Channel, tr: TargetResult) -> None:
        cp = self._checkpoint(tr.key)
        if cp.last_success_at:
            last = cp.last_success_at
            last = last if last.tzinfo else last.replace(tzinfo=UTC)
            since_dt = last - OVERLAP
        else:
            since_dt = datetime(2010, 1, 1, tzinfo=UTC)
        tr.since = since_dt.date()

        uploads_id = ch.uploads_playlist_id
        if not uploads_id:
            uploads_id = self.yt.uploads_playlist(ch.youtube_channel_id)
            ch.uploads_playlist_id = uploads_id
            self.s.flush()

        video_ids = self.yt.playlist_video_ids(uploads_id, since=since_dt)
        tr.found = len(video_ids)
        if not video_ids:
            self.commit()
            return

        existing_ids = set(
            self.s.scalars(
                select(ExternalRef.external_id).where(
                    ExternalRef.source == "youtube", ExternalRef.external_id.in_(video_ids)
                )
            )
        )
        new_ids = [vid for vid in video_ids if vid not in existing_ids]
        tr.known = len(video_ids) - len(new_ids)
        if not new_ids:
            self.commit()
            return

        self.progress(
            f"[{tr.label}] 找到 {len(video_ids)} 条（已知 {tr.known}），拉取 {len(new_ids)} 条详情…"
        )
        items = self.yt.videos(new_ids)
        min_sec = ch.min_duration_min * 60
        now = utcnow()
        for v in items:
            if v.live_broadcast_content in ("live", "upcoming"):
                tr.filtered += 1
                continue
            if not v.title or v.title in ("Private video", "Deleted video"):
                tr.filtered += 1
                continue
            if v.duration_sec is None or v.duration_sec < min_sec:
                tr.filtered += 1
                continue
            if v.published_at and v.published_at < since_dt:
                tr.filtered += 1
                continue

            sc = screen_video(
                v,
                self.rules,
                self.names,
                channel_default=ch.default_themes,
                channel_filters=ch.filters,
            )
            title = self._create_video_title(ch, v, sc, now)
            if ch.auto_include and sc.suggestion != EXCLUDE:
                status = INCLUDED
                reason = f"精选 YouTube 频道（{ch.name}），自动收录"
            else:
                status = PENDING
                reason = f"YouTube 频道发现（{ch.name}），待审核"
            set_tracking(self.s, title, status, reason=reason, actor="system", run_id=self.run_id)
            self._apply_themes(title, sc)
            self.s.flush()
            tr.new.append(
                NewItem(
                    tmdb_id=None,
                    external_id=f"YT {v.video_id}",
                    title=title.display_title,
                    year=title.year,
                    status=title.tracking_status,
                    suggestion=sc.suggestion,
                    reasons=sc.reasons,
                )
            )
        self.commit()

    def _create_video_title(
        self, ch: Channel, v: YoutubeVideoItem, sc: Screening, now: datetime
    ) -> Title:
        is_zh = has_cjk(v.title)
        pub_date = v.published_at.date() if v.published_at else None
        title = Title(
            kind="video",
            title_zh=v.title if is_zh else None,
            title_en=None if is_zh else v.title,
            title_original=v.title,
            original_language=v.default_audio_language or ("zh" if is_zh else "en"),
            year=pub_date.year if pub_date else None,
            release_date=pub_date,
            overview_zh=v.description if is_zh else None,
            overview_en=None if is_zh else v.description,
            runtime_min=max(1, round(v.duration_sec / 60)) if v.duration_sec else None,
            channel=ch,
            producers=[ch.name],
            discovered_via="channel",
            tracking_status="",
            screen_suggestion=sc.suggestion,
            screen_reasons=sc.reasons,
            library_status=MISSING,
        )
        self.s.add(title)
        self.s.flush()
        self.s.add(
            YoutubeVideo(
                title_id=title.id,
                video_id=v.video_id,
                published_at=v.published_at,
                duration_sec=v.duration_sec,
                view_count=v.view_count,
                like_count=v.like_count,
                stats_at=now,
                youtube_category=v.category_id,
                thumbnail_url=v.thumbnail_url,
            )
        )
        self._ref("title", title.id, v.video_id, "youtube")
        return title


def sync_season_episodes_from_tmdb(
    s: Session,
    settings: Settings,
    season: Season,
    *,
    tmdb: Tmdb | None = None,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] | None = None,
) -> int:
    """按需从 TMDB 拉取某一季的分集与剧照（方案 A），写入主库与 raw.db。返回写入/更新的集数。"""
    ref = s.scalar(
        select(ExternalRef).where(
            ExternalRef.entity_type == "title",
            ExternalRef.entity_id == season.title_id,
            ExternalRef.source == "tmdb",
        )
    )
    if ref is None or not ref.external_id.startswith("tv/"):
        return 0
    tv_id = int(ref.external_id.removeprefix("tv/"))

    owns_client = tmdb is None
    raw = RawStore(settings.raw_db_path) if owns_client else None
    client = tmdb or Tmdb(settings, raw, transport=transport, sleep=sleep)
    try:
        episodes = client.season(tv_id, season.season_number)
    finally:
        if owns_client:
            client.close()
        if raw:
            raw.close()

    existing = {e.episode_number: e for e in season.episodes}
    per_ep = bool(season.title and season.title.per_episode)
    for te in episodes:
        ep = existing.get(te.number)
        if ep is None:
            ep = Episode(
                episode_number=te.number,
                tracking_status=PENDING if per_ep else None,
                library_status=MISSING if per_ep else None,
            )
            season.episodes.append(ep)
        ep.name_en = te.name
        ep.air_date = te.air_date
        ep.runtime_min = te.runtime
        ep.overview = te.overview
        if te.still_path:
            ep.still_path = te.still_path
        s.flush()
        if te.tmdb_id:
            ext = f"episode/{te.tmdb_id}"
            exists = s.scalar(
                select(ExternalRef).where(
                    ExternalRef.source == "tmdb", ExternalRef.external_id == ext
                )
            )
            if not exists:
                s.add(
                    ExternalRef(
                        entity_type="episode",
                        entity_id=ep.id,
                        source="tmdb",
                        external_id=ext,
                        match_method="source",
                    )
                )
    if episodes and not season.episode_count:
        season.episode_count = len(episodes)
    s.flush()
    return len(episodes)


def sync_included_episodes(
    engine: Engine,
    settings: Settings,
    *,
    title_id: int | None = None,
    force: bool = False,
    dry_run: bool = False,
    progress: Callable[[str], None] = lambda _msg: None,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] | None = None,
) -> dict[str, int]:
    """方案 A 批量命令：为已收录普通系列（或指定作品）补拉缺失的分集与剧照。"""
    stats = {"titles": 0, "seasons": 0, "episodes": 0, "requests": 0}
    raw = None if dry_run else RawStore(settings.raw_db_path)
    tmdb = None
    with Session(engine) as s:
        try:
            q = (
                select(Title)
                .options(
                    selectinload(Title.series_watch),
                    selectinload(Title.seasons).selectinload(Season.episodes),
                )
                .where(Title.kind == "series")
            )
            if title_id is not None:
                q = q.where(Title.id == title_id)
            else:
                q = q.where(Title.tracking_status == INCLUDED)
            titles = [t for t in s.scalars(q) if not t.per_episode]
            pending_seasons: list[tuple[Title, Season]] = []
            for t in titles:
                for se in t.seasons:
                    if force or not se.episodes:
                        pending_seasons.append((t, se))
            if not pending_seasons:
                return stats

            tmdb = Tmdb(settings, raw, transport=transport, sleep=sleep)
            touched_titles: set[int] = set()
            for t, se in pending_seasons:
                progress(f"[{t.display_title}] 拉取第 {se.season_number} 季分集…")
                try:
                    n = sync_season_episodes_from_tmdb(s, settings, se, tmdb=tmdb)
                except NotFound:
                    log.warning("TMDB 找不到 %s 第 %s 季，跳过", t.display_title, se.season_number)
                    continue
                touched_titles.add(t.id)
                stats["seasons"] += 1
                stats["episodes"] += n
                if not dry_run:
                    s.commit()
            stats["titles"] = len(touched_titles)
        finally:
            if tmdb:
                stats["requests"] = tmdb.requests
                tmdb.close()
            if raw:
                raw.close()
            if dry_run:
                s.rollback()
    return stats


def record_rating(
    s: Session,
    entity_type: str,
    entity_id: int,
    source: str,
    score: float | None,
    votes: int | None,
    origin: str = "auto",
) -> None:
    """分数或人数变了才新增一行；没变只更新确认时间（data-model.md 第 2.3 节）。"""
    last = s.scalar(
        select(Rating)
        .where(
            Rating.entity_type == entity_type,
            Rating.entity_id == entity_id,
            Rating.source == source,
        )
        .order_by(Rating.id.desc())
        .limit(1)
    )
    now = utcnow()
    if last and last.score == score and last.votes == votes:
        last.confirmed_at = now
        return
    s.add(
        Rating(
            entity_type=entity_type,
            entity_id=entity_id,
            source=source,
            score=score,
            votes=votes,
            fetched_at=now,
            confirmed_at=now,
            origin=origin,
        )
    )
