"""网页用的查询：频道分流、多维筛选、排序、搜索、审核队列、连审定位、长青栏目去重分页、统计。

网页只读写数据库，不调外部接口（按需单季分集拉取由路由显式调用 pipeline 完成）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urlencode

from sqlalchemy import case, func, or_, select, text
from sqlalchemy.orm import Session, selectinload

from documentary.core.models import (
    Brand,
    Channel,
    Episode,
    EpisodeTheme,
    ExternalRef,
    JellyfinItem,
    Rating,
    Run,
    Season,
    SeriesWatch,
    StatusEvent,
    Theme,
    Title,
    TitleTheme,
)
from documentary.pipeline.prescreen import EXCLUDE, INCLUDE
from documentary.pipeline.states import (
    EXCLUDED,
    HAVE,
    INCLUDED,
    MISSING,
    PENDING,
    PLANNED,
    UPCOMING,
    LibrarySummary,
    library_summaries,
)

PAGE_SIZE = 50
EP_PAGE_SIZE = 30
JF_MATCHED_PAGE_SIZE = 30
ALL_STATUS = "all"
EP_STATUS_ZH = {
    INCLUDED: "已收录",
    PENDING: "待审核",
    ALL_STATUS: "全部",
    EXCLUDED: "已排除",
}
TABS = {"tv": "电视纪录片", "youtube": "YouTube 科普", "all": "全部形态"}
SORTS = {"year": "最新在前", "rating": "高分优先（加权）", "title": "标题"}
REVIEW_SORTS = {"group": "按来源分组", "rating": "高分优先（加权）", "year": "最新优先"}
KINDS = {"series": "电视系列", "film": "纪录长片", "video": "YouTube"}
LIBRARY_FILTERS = {
    "missing": "未入库",
    "planned": "有计划中",
    "partial": "部分入库",
    "have": "全部已入库",
}
REVIEW_SUGGESTIONS = {
    "include": "建议收录",
    "none": "需人工判断",
    "exclude": "建议排除",
}
YEAR_PRESETS = [2010, 2014, 2018, 2020, 2022, 2024]


def bayesian_score(
    score: float | None, votes: int | None, *, m: float = 30.0, c: float = 7.2
) -> float:
    """贝叶斯加权评分：避免 1 票 10 分的冷门片压过几百票的高口碑经典。"""
    if not score or score <= 0 or not votes or votes <= 0:
        return 0.0
    return (votes / (votes + m)) * float(score) + (m / (votes + m)) * c


@dataclass
class Filters:
    tab: str = ""  # tv / youtube / all / ""（按默认规则自动推断）
    brand: str = ""  # 品牌 code 或 "none"（跨品牌/无品牌剧集）
    channel: str = ""
    theme: str = ""
    kind: str = ""
    per_episode: bool = False  # True = 仅按集精选系列（NOVA / 地平线 / 造物工厂等）
    year_from: int | None = None
    year_to: int | None = None
    library: str = ""
    status: str = INCLUDED
    sort: str = "year"
    q: str = ""
    page: int = 1

    @property
    def effective_tab(self) -> str:
        """未显式传 tab 时自动分流：默认 /titles 聚焦电视，选频道切 YouTube，status=all 全形态。"""
        if self.tab in TABS:
            return self.tab
        if self.channel or self.kind == "video":
            return "youtube"
        if self.brand or self.per_episode or self.kind in ("series", "film"):
            return "tv"
        if self.status == ALL_STATUS:
            return "all"
        return "tv"

    def query_string(self, **override) -> str:
        d = {**self.__dict__, **override}
        cleaned: dict[str, str | int] = {}
        for k, v in d.items():
            if v in (None, "", False):
                continue
            if k == "per_episode" and v is True:
                cleaned[k] = "1"
            else:
                cleaned[k] = v
        return urlencode(cleaned)

    @property
    def active_advanced_filter_count(self) -> int:
        """折叠筛选区中已生效的条件组数（来源/形态、主题、年份、页内关键词）。"""
        return (
            int(bool(self.brand or self.channel or self.kind or self.per_episode))
            + int(bool(self.theme))
            + int(bool(self.year_from or self.year_to))
            + int(bool(self.q))
        )

    @property
    def has_active_filters(self) -> bool:
        return bool(self.active_advanced_filter_count or self.library)


@dataclass
class Row:
    title: Title
    library: LibrarySummary
    rating: tuple[float | None, int | None, str] | None = None
    season_count: int = 0
    episode_total: int = 0
    year_span: str = ""
    latest_date: date | None = None
    fallback_poster: str | None = None
    fallback_still: str | None = None
    themes: list[str] = field(default_factory=list)


@dataclass
class Page:
    rows: list[Row]
    total: int
    page: int
    pages: int
    status_counts: dict[str, int] = field(default_factory=dict)


def _apply_tab_cond(q, tab: str):
    if tab == "tv":
        return q.where(Title.kind != "video")
    if tab == "youtube":
        return q.where(Title.kind == "video")
    return q


def _latest_air_date(t: Title) -> date | None:
    """系列作品取所有季里最新的播出日期，避免 1964/1974 年开播的长青栏目在“最新在前”排序里沉底。"""
    dates: list[date] = []
    if t.release_date:
        dates.append(t.release_date)
    for se in t.seasons:
        if se.air_date:
            dates.append(se.air_date)
    if dates:
        return max(dates)
    if t.year:
        return date(t.year, 1, 1)
    return None


def _year_span(t: Title) -> str:
    years: list[int] = []
    if t.year:
        years.append(t.year)
    for se in t.seasons:
        if se.air_date:
            years.append(se.air_date.year)
    if not years:
        return "—"
    lo, hi = min(years), max(years)
    return f"{lo}–{hi}" if hi > lo else str(lo)


def _season_fallback_poster(t: Title) -> str | None:
    if t.poster_path:
        return t.poster_path
    for se in reversed(t.seasons):
        if se.poster_path:
            return se.poster_path
    return None


def _tab_status_counts(s: Session, tab: str) -> dict[str, int]:
    q = _apply_tab_cond(
        select(Title.tracking_status, func.count(Title.id)).group_by(Title.tracking_status), tab
    )
    by_st = {st: int(cnt) for st, cnt in s.execute(q).all()}
    by_st[ALL_STATUS] = sum(by_st.values())
    return by_st


def _title_matches_years(t: Title, year_from: int | None, year_to: int | None) -> bool:
    if year_from is None and year_to is None:
        return True
    years: set[int] = set()
    if t.year:
        years.add(t.year)
    for se in t.seasons:
        if se.air_date:
            years.add(se.air_date.year)
    if not years:
        return False
    return any(
        (year_from is None or y >= year_from) and (year_to is None or y <= year_to) for y in years
    )


def _first_episode_stills(s: Session, title_ids: list[int]) -> dict[int, str]:
    """为缺失海报与横幅的作品借用首张单集剧照作兜底封面（仅查当页缺图作品，零额外开销）。"""
    if not title_ids:
        return {}
    rows = s.execute(
        select(Season.title_id, Episode.still_path)
        .join(Episode, Episode.season_id == Season.id)
        .where(Season.title_id.in_(title_ids), Episode.still_path.is_not(None))
        .order_by(Season.title_id, Season.season_number, Episode.episode_number)
    ).all()
    out: dict[int, str] = {}
    for tid, sp in rows:
        if tid not in out and sp:
            out[int(tid)] = sp
    return out


def _apply_common_title_filters(q, f: Filters, eff_tab: str):
    q = _apply_tab_cond(q, eff_tab)
    if f.brand == "none":
        q = q.where(
            Title.brand_id.is_(None),
            Title.kind == "series",
        )
    elif f.brand:
        q = q.join(Brand, Title.brand_id == Brand.id).where(Brand.code == f.brand)
    if f.channel:
        q = q.join(Channel, Title.channel_id == Channel.id).where(Channel.key == f.channel)
    if f.kind:
        q = q.where(Title.kind == f.kind)
    if f.per_episode:
        q = q.join(SeriesWatch, Title.series_watch_id == SeriesWatch.id).where(
            SeriesWatch.per_episode.is_(True)
        )
    if f.theme:
        sub = (
            select(TitleTheme.title_id)
            .join(Theme, TitleTheme.theme_id == Theme.id)
            .where(or_(Theme.key == f.theme, Theme.key.like(f.theme + ".%")))
        )
        q = q.where(Title.id.in_(sub))
    if f.q:
        like = f"%{f.q.strip()}%"
        q = q.where(
            or_(
                Title.title_en.ilike(like),
                Title.title_zh.like(like),
                Title.title_original.ilike(like),
                Title.overview_en.ilike(like),
                Title.overview_zh.like(like),
            )
        )
    return q


def _filtered_status_counts(s: Session, f: Filters, eff_tab: str) -> dict[str, int]:
    """状态芯片计数：有筛选条件时联动统计，无筛选时直接 SQL 聚合。"""
    if not (
        f.brand
        or f.channel
        or f.kind
        or f.per_episode
        or f.theme
        or f.q
        or f.year_from
        or f.year_to
    ):
        return _tab_status_counts(s, eff_tab)
    q = select(Title).options(
        selectinload(Title.series_watch),
        selectinload(Title.seasons),
    )
    q = _apply_common_title_filters(q, f, eff_tab)
    titles = list(s.scalars(q))
    if f.year_from or f.year_to:
        titles = [t for t in titles if _title_matches_years(t, f.year_from, f.year_to)]
    by_st: dict[str, int] = {}
    for t in titles:
        by_st[t.tracking_status] = by_st.get(t.tracking_status, 0) + 1
    by_st[ALL_STATUS] = len(titles)
    return by_st


def _build_title_rows(s: Session, f: Filters, *, to_download: bool = False) -> list[Row]:
    eff_tab = f.effective_tab if not to_download else (f.tab if f.tab in TABS else "all")
    q = select(Title).options(
        selectinload(Title.series_watch),
        selectinload(Title.brand),
        selectinload(Title.channel),
        selectinload(Title.youtube_video),
        selectinload(Title.seasons),
        selectinload(Title.themes).selectinload(TitleTheme.theme),
    )
    q = _apply_common_title_filters(q, f, eff_tab)

    if to_download:
        q = q.where(Title.tracking_status == INCLUDED)
    elif f.status and f.status != ALL_STATUS:
        q = q.where(Title.tracking_status == f.status)

    titles = list(s.scalars(q))
    if f.year_from or f.year_to:
        titles = [t for t in titles if _title_matches_years(t, f.year_from, f.year_to)]

    lib = library_summaries(s, titles)
    rows = [
        Row(
            title=t,
            library=lib[t.id],
            season_count=len(t.seasons),
            episode_total=sum(se.episode_count or 0 for se in t.seasons),
            year_span=_year_span(t),
            latest_date=_latest_air_date(t),
            fallback_poster=_season_fallback_poster(t),
        )
        for t in titles
    ]
    if to_download:
        rows = [r for r in rows if r.library.status not in (HAVE, "none")]
    if f.library:
        rows = [r for r in rows if _match_library(r.library, f.library)]

    ratings = best_ratings(s, [r.title.id for r in rows])
    for r in rows:
        r.rating = ratings.get(r.title.id)

    demote_upcoming = not to_download and f.status == ALL_STATUS
    if f.sort == "rating":
        rows.sort(
            key=lambda r: (
                0 if (demote_upcoming and r.title.tracking_status == UPCOMING) else 1,
                bayesian_score(r.rating[0], r.rating[1]) if r.rating else 0.0,
                (r.rating[1] or 0) if r.rating else 0,
                (r.title.youtube_video.view_count or 0) if r.title.youtube_video else 0,
                r.latest_date.toordinal() if r.latest_date else 0,
            ),
            reverse=True,
        )
    elif f.sort == "title":
        rows.sort(key=lambda r: r.title.display_title.lower())
    else:  # year：按最新季/集播出日期降序；status=all 时把未开播空壳降权到末尾
        rows.sort(
            key=lambda r: (
                0 if (demote_upcoming and r.title.tracking_status == UPCOMING) else 1,
                r.latest_date.toordinal() if r.latest_date else 0,
                r.title.id,
            ),
            reverse=True,
        )
    return rows


def list_titles(s: Session, f: Filters, *, to_download: bool = False) -> Page:
    eff_tab = f.effective_tab if not to_download else (f.tab if f.tab in TABS else "all")
    rows = _build_title_rows(s, f, to_download=to_download)
    total = len(rows)
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(1, f.page), pages)
    page_rows = rows[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
    missing_cover_ids = [
        r.title.id
        for r in page_rows
        if r.title.kind != "video"
        and not r.title.poster_path
        and not r.fallback_poster
        and not r.title.backdrop_path
    ]
    if missing_cover_ids:
        stills = _first_episode_stills(s, missing_cover_ids)
        for r in page_rows:
            if r.title.id in stills:
                r.fallback_still = stills[r.title.id]
    st_counts = {} if to_download else _filtered_status_counts(s, f, eff_tab)
    return Page(
        rows=page_rows,
        total=total,
        page=page,
        pages=pages,
        status_counts=st_counts,
    )


def _match_library(lib: LibrarySummary, want: str) -> bool:
    if want == "planned":
        return lib.planned > 0
    if want == "missing":
        return lib.status == MISSING
    return lib.status == want


def best_ratings(
    s: Session, title_ids: list[int]
) -> dict[int, tuple[float | None, int | None, str]]:
    """优先返回 IMDb 评分，缺失时回退 TMDB 评分：(score, votes, source)。"""
    if not title_ids:
        return {}
    imdb = latest_ratings(s, title_ids, source="imdb")
    tmdb = latest_ratings(s, title_ids, source="tmdb")
    out: dict[int, tuple[float | None, int | None, str]] = {}
    for tid in title_ids:
        ir = imdb.get(tid)
        if ir and ir[0] and ir[1]:
            out[tid] = (ir[0], ir[1], "imdb")
            continue
        tr = tmdb.get(tid)
        if tr and tr[0]:
            out[tid] = (tr[0], tr[1], "tmdb")
    return out


def latest_ratings(
    s: Session, title_ids: list[int], source: str = "tmdb"
) -> dict[int, tuple[float | None, int | None]]:
    if not title_ids:
        return {}
    last = (
        select(func.max(Rating.id))
        .where(
            Rating.entity_type == "title",
            Rating.source == source,
            Rating.entity_id.in_(title_ids),
        )
        .group_by(Rating.entity_id)
    )
    rows = s.execute(
        select(Rating.entity_id, Rating.score, Rating.votes).where(Rating.id.in_(last))
    )
    return {tid: (score, votes) for tid, score, votes in rows}


def ratings_for(s: Session, title: Title) -> list[Rating]:
    """详情页：各来源最新一次评分（IMDb 优先在前）。"""
    last = (
        select(func.max(Rating.id))
        .where(Rating.entity_type == "title", Rating.entity_id == title.id)
        .group_by(Rating.source)
    )
    order = {"imdb": 0, "douban": 1, "tmdb": 2}
    rows = list(s.scalars(select(Rating).where(Rating.id.in_(last))))
    rows.sort(key=lambda r: (order.get(r.source, 9), r.source))
    return rows


def search_episodes(s: Session, q: str, limit: int = 40) -> list[Episode]:
    """全局搜索单集名与简介（覆盖长青栏目与已加载单集）。"""
    q = q.strip()
    if not q:
        return []
    like = f"%{q}%"
    return list(
        s.scalars(
            select(Episode)
            .options(
                selectinload(Episode.themes).selectinload(EpisodeTheme.theme),
                selectinload(Episode.season)
                .selectinload(Season.title)
                .options(selectinload(Title.brand), selectinload(Title.series_watch)),
            )
            .where(
                or_(
                    Episode.name_en.ilike(like),
                    Episode.name_zh.like(like),
                    Episode.overview.ilike(like),
                    Episode.overview_zh.like(like),
                )
            )
            .order_by(Episode.air_date.desc().nullslast(), Episode.id.desc())
            .limit(limit)
        )
    )


def search(s: Session, q: str, limit: int = 100) -> list[Title]:
    q = q.strip()
    if not q:
        return []
    if len(q) >= 3:
        ids = s.execute(
            text("SELECT rowid FROM title_fts WHERE title_fts MATCH :q LIMIT :n"),
            {"q": '"' + q.replace('"', '""') + '"', "n": limit},
        ).scalars()
        cond = Title.id.in_(list(ids))
    else:
        like = f"%{q}%"
        cond = or_(
            Title.title_en.ilike(like),
            Title.title_zh.like(like),
            Title.title_original.ilike(like),
        )
    rows = s.scalars(
        select(Title)
        .options(
            selectinload(Title.brand),
            selectinload(Title.channel),
            selectinload(Title.series_watch),
            selectinload(Title.youtube_video),
            selectinload(Title.seasons),
            selectinload(Title.themes).selectinload(TitleTheme.theme),
        )
        .where(cond)
        .limit(limit)
    ).all()
    order = {INCLUDED: 0, PENDING: 1, UPCOMING: 2}
    return sorted(rows, key=lambda t: (order.get(t.tracking_status, 3), -(t.year or 0)))


# ---------- 审核页与连审定位 ----------


@dataclass
class ReviewFilters:
    source: str = ""  # "brand:UK-2" / "channel:veritasium" / ""
    suggestion: str = ""  # "include" / "exclude" / "none" / ""
    theme: str = ""
    year_from: int | None = None
    sort: str = "group"  # group / rating / year
    q: str = ""
    page: int = 1

    def query_string(self, **override) -> str:
        d = {**self.__dict__, **override}
        cleaned = {}
        for k, v in d.items():
            if v in (None, ""):
                continue
            if k == "sort" and v == "group":
                continue
            cleaned[k] = v
        return urlencode(cleaned)


@dataclass
class ReviewGroup:
    brand: Brand | None
    channel: Channel | None
    items: list[Title]
    total: int
    n_include: int
    n_exclude: int
    ratings: dict[int, tuple[float | None, int | None, str]] = field(default_factory=dict)
    is_filtered: bool = False

    @property
    def n_manual(self) -> int:
        return self.total - self.n_include - self.n_exclude

    @property
    def group_label(self) -> str:
        if self.brand:
            return f"{self.brand.code} {self.brand.name}"
        if self.channel:
            return f"YouTube · {self.channel.name}"
        return "其他"


@dataclass
class ReviewPage:
    groups: list[ReviewGroup]
    total: int
    all_pending: int
    page: int
    pages: int
    page_size: int = PAGE_SIZE
    source_options: list[tuple[str, str, int]] = field(default_factory=list)
    suggestion_counts: dict[str, int] = field(default_factory=dict)


def _review_base_query(
    *,
    source: str = "",
    suggestion: str = "",
    theme: str = "",
    year_from: int | None = None,
    q_text: str = "",
):
    base = (
        select(Title)
        .outerjoin(Brand, Title.brand_id == Brand.id)
        .outerjoin(Channel, Title.channel_id == Channel.id)
        .where(Title.tracking_status == PENDING)
    )
    if source.startswith("brand:"):
        base = base.where(Brand.code == source.removeprefix("brand:"))
    elif source.startswith("channel:"):
        base = base.where(Channel.key == source.removeprefix("channel:"))
    elif source == "other":
        base = base.where(Title.brand_id.is_(None), Title.channel_id.is_(None))

    if suggestion == INCLUDE:
        base = base.where(Title.screen_suggestion == INCLUDE)
    elif suggestion == EXCLUDE:
        base = base.where(Title.screen_suggestion == EXCLUDE)
    elif suggestion == "none":
        base = base.where(Title.screen_suggestion.is_(None))

    if theme:
        sub = (
            select(TitleTheme.title_id)
            .join(Theme, TitleTheme.theme_id == Theme.id)
            .where(or_(Theme.key == theme, Theme.key.like(theme + ".%")))
        )
        base = base.where(Title.id.in_(sub))

    if year_from:
        base = base.where(Title.year >= year_from)

    if q_text.strip():
        like = f"%{q_text.strip()}%"
        base = base.where(
            or_(
                Title.title_en.ilike(like),
                Title.title_zh.like(like),
                Title.overview_en.ilike(like),
                Title.overview_zh.like(like),
            )
        )
    return base


def review_page(
    s: Session,
    page: int = 1,
    page_size: int = PAGE_SIZE,
    *,
    source: str = "",
    suggestion: str = "",
    theme: str = "",
    year_from: int | None = None,
    sort: str = "group",
    q_text: str = "",
) -> ReviewPage:
    """待审核条目分页，支持按品牌/频道、初筛建议、主题、年份、评分/年份排序与关键词过滤。"""
    all_stat_rows = s.execute(
        select(
            Title.brand_id,
            Title.channel_id,
            func.count(Title.id),
            func.sum(case((Title.screen_suggestion == INCLUDE, 1), else_=0)),
            func.sum(case((Title.screen_suggestion == EXCLUDE, 1), else_=0)),
        )
        .where(Title.tracking_status == PENDING)
        .group_by(Title.brand_id, Title.channel_id)
    ).all()
    brands_by_id = {b.id: b for b in s.scalars(select(Brand))}
    channels_by_id = {c.id: c for c in s.scalars(select(Channel))}

    stats_by_group: dict[tuple[int | None, int | None], tuple[int, int, int]] = {}
    all_pending = 0
    total_inc = total_exc = 0
    source_options: list[tuple[str, str, int]] = []
    for bid, cid, cnt, n_inc, n_exc in all_stat_rows:
        cnt, n_inc, n_exc = int(cnt), int(n_inc or 0), int(n_exc or 0)
        stats_by_group[(bid, cid)] = (cnt, n_inc, n_exc)
        all_pending += cnt
        total_inc += n_inc
        total_exc += n_exc
        if bid and bid in brands_by_id:
            b = brands_by_id[bid]
            source_options.append((f"brand:{b.code}", f"{b.code} {b.name}", cnt))
        elif cid and cid in channels_by_id:
            ch = channels_by_id[cid]
            source_options.append((f"channel:{ch.key}", f"YT · {ch.name}", cnt))
        else:
            source_options.append(("other", "其他", cnt))
    source_options.sort(key=lambda x: x[0])
    sugg_counts = {
        "include": total_inc,
        "none": all_pending - total_inc - total_exc,
        "exclude": total_exc,
    }

    base = _review_base_query(
        source=source, suggestion=suggestion, theme=theme, year_from=year_from, q_text=q_text
    )
    has_sub_filter = bool(suggestion or theme or year_from or q_text.strip())
    if has_sub_filter:
        filt_sub = base.subquery()
        filt_stat_rows = s.execute(
            select(
                filt_sub.c.brand_id,
                filt_sub.c.channel_id,
                func.count(filt_sub.c.id),
                func.sum(case((filt_sub.c.screen_suggestion == INCLUDE, 1), else_=0)),
                func.sum(case((filt_sub.c.screen_suggestion == EXCLUDE, 1), else_=0)),
            ).group_by(filt_sub.c.brand_id, filt_sub.c.channel_id)
        ).all()
        active_group_stats = {
            (bid, cid): (int(cnt), int(n_inc or 0), int(n_exc or 0))
            for bid, cid, cnt, n_inc, n_exc in filt_stat_rows
        }
    else:
        active_group_stats = stats_by_group

    total = int(s.scalar(select(func.count()).select_from(base.subquery())) or 0)
    page_size = max(1, page_size)
    pages = max(1, -(-total // page_size))
    page = min(max(1, page), pages)
    if total == 0:
        return ReviewPage([], 0, all_pending, 1, 1, page_size, source_options, sugg_counts)

    opts = [
        selectinload(Title.brand),
        selectinload(Title.channel),
        selectinload(Title.youtube_video),
        selectinload(Title.seasons),
        selectinload(Title.themes).selectinload(TitleTheme.theme),
    ]
    if sort == "rating":
        all_titles = list(s.scalars(base.options(*opts)))
        r_map = best_ratings(s, [t.id for t in all_titles])
        all_titles.sort(
            key=lambda t: (
                bayesian_score(r_map[t.id][0], r_map[t.id][1]) if t.id in r_map else 0.0,
                (r_map[t.id][1] or 0) if t.id in r_map else 0,
                t.year or 0,
                t.id,
            ),
            reverse=True,
        )
        titles = all_titles[(page - 1) * page_size : page * page_size]
    elif sort == "year":
        titles = s.scalars(
            base.options(*opts)
            .order_by(Title.year.desc(), Title.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        r_map = best_ratings(s, [t.id for t in titles])
    else:
        titles = s.scalars(
            base.options(*opts)
            .order_by(
                Brand.code.is_(None),
                Brand.code,
                Channel.key.is_(None),
                Channel.key,
                Title.year.desc(),
                Title.id,
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        r_map = best_ratings(s, [t.id for t in titles])

    grouped: dict[
        tuple[int | None, int | None], tuple[Brand | None, Channel | None, list[Title]]
    ] = {}
    for t in titles:
        gkey = (t.brand_id, t.channel_id)
        if gkey not in grouped:
            grouped[gkey] = (t.brand, t.channel, [])
        grouped[gkey][2].append(t)

    groups = [
        ReviewGroup(
            brand=brand,
            channel=channel,
            items=items,
            total=active_group_stats.get(gkey, (len(items), 0, 0))[0],
            n_include=active_group_stats.get(gkey, (0, 0, 0))[1],
            n_exclude=active_group_stats.get(gkey, (0, 0, 0))[2],
            ratings=r_map,
            is_filtered=has_sub_filter,
        )
        for gkey, (brand, channel, items) in grouped.items()
    ]
    return ReviewPage(
        groups=groups,
        total=total,
        all_pending=all_pending,
        page=page,
        pages=pages,
        page_size=page_size,
        source_options=source_options,
        suggestion_counts=sugg_counts,
    )


def review_group_title_ids(
    s: Session,
    *,
    brand_id: int | None = None,
    channel_id: int | None = None,
    suggestion: str = "",
    theme: str = "",
    year_from: int | None = None,
    q_text: str = "",
) -> list[int]:
    """按审核页当前筛选条件，精确查出该组内受批量操作影响的待审作品 ID。"""
    base = _review_base_query(
        suggestion=suggestion, theme=theme, year_from=year_from, q_text=q_text
    )
    if channel_id is not None:
        base = base.where(Title.channel_id == channel_id)
    elif brand_id is not None:
        base = base.where(Title.brand_id == brand_id)
    else:
        base = base.where(Title.brand_id.is_(None), Title.channel_id.is_(None))
    return [int(x) for x in s.scalars(base.with_only_columns(Title.id))]


def review_groups(s: Session) -> list[tuple[Brand | None, list[Title]]]:
    """待审核条目按品牌分组（兼容旧调用）。"""
    rp = review_page(s, page=1, page_size=10_000)
    return [(g.brand, g.items) for g in rp.groups]


def next_pending_id(
    s: Session,
    current: Title,
    *,
    source: str = "",
    suggestion: str = "",
    theme: str = "",
    year_from: int | None = None,
    q_text: str = "",
) -> int | None:
    """详情页连审辅助：找出同筛选队列（或同品牌/频道）中的下一部待审核作品 ID。"""
    eff_source = source
    if not eff_source and not theme and not suggestion and not year_from and not q_text:
        if current.brand:
            eff_source = f"brand:{current.brand.code}"
        elif current.channel:
            eff_source = f"channel:{current.channel.key}"

    base = _review_base_query(
        source=eff_source,
        suggestion=suggestion,
        theme=theme,
        year_from=year_from,
        q_text=q_text,
    )
    ids = list(
        s.scalars(
            base.order_by(
                Brand.code.is_(None),
                Brand.code,
                Channel.key.is_(None),
                Channel.key,
                Title.year.desc(),
                Title.id,
            )
            .with_only_columns(Title.id)
            .limit(400)
        )
    )
    if not ids:
        # 当前来源已审空时，回退找全库剩余第一条待审核
        if eff_source:
            fallback = s.scalar(
                select(Title.id)
                .where(Title.tracking_status == PENDING, Title.id != current.id)
                .order_by(Title.year.desc(), Title.id)
                .limit(1)
            )
            return int(fallback) if fallback is not None else None
        return None
    if current.id in ids:
        idx = ids.index(current.id)
        if idx + 1 < len(ids):
            return int(ids[idx + 1])
        return int(ids[0]) if len(ids) > 1 else None
    return int(ids[0])


# ---------- 长青栏目单集按内容主题去重流 + 单季视图 ----------


@dataclass
class EpisodeItem:
    episode: Episode
    season: Season
    themes: list[Theme]
    confirmed: bool


@dataclass
class EpisodeThemeGroup:
    key: str  # theme.key 或 "unclassified"
    name: str
    items: list[EpisodeItem]
    have: int
    planned: int

    @property
    def total(self) -> int:
        return len(self.items)


def episode_theme_context(
    title: Title,
    *,
    ep_status: str = "",
    ep_theme: str = "",
    ep_year: int | None = None,
    ep_lib: str = "",
    ep_q: str = "",
    ep_page: int = 1,
    page_size: int = EP_PAGE_SIZE,
    all_themes_list: list[Theme] | None = None,
) -> dict:
    """构建按集管理系列单集状态筛选（已收录/待审核/全部/已排除）、二级主题筛选与去重分页流。"""
    all_items: list[EpisodeItem] = []
    years: set[int] = set()
    status_counts = {INCLUDED: 0, PENDING: 0, EXCLUDED: 0, ALL_STATUS: 0}
    for se in title.seasons:
        for ep in se.episodes:
            if ep.air_date:
                years.add(ep.air_date.year)
            elif se.air_date:
                years.add(se.air_date.year)
            ep_st = ep.tracking_status or PENDING
            if ep_st in status_counts:
                status_counts[ep_st] += 1
            else:
                status_counts[PENDING] += 1
            status_counts[ALL_STATUS] += 1
            ep_themes = sorted((et.theme for et in ep.themes), key=lambda th: th.sort)
            confirmed = any(et.confirmed for et in ep.themes)
            all_items.append(EpisodeItem(ep, se, ep_themes, confirmed))

    if ep_status in EP_STATUS_ZH:
        eff_ep_status = ep_status
    else:
        eff_ep_status = INCLUDED if status_counts[INCLUDED] > 0 else PENDING

    # 最新播出在前
    all_items.sort(
        key=lambda x: (
            x.episode.air_date.toordinal() if x.episode.air_date else 0,
            x.season.season_number,
            x.episode.episode_number,
        ),
        reverse=True,
    )

    # 先应用单集收录状态、年份、片源状态、关键词筛选，再统计各主题计数
    q_low = ep_q.strip().lower()
    base_items: list[EpisodeItem] = []
    for item in all_items:
        ep_st = item.episode.tracking_status or PENDING
        if eff_ep_status != ALL_STATUS and ep_st != eff_ep_status:
            continue
        yr = (
            item.episode.air_date.year
            if item.episode.air_date
            else (item.season.air_date.year if item.season.air_date else None)
        )
        if ep_year and (yr is None or yr < ep_year):
            continue
        if ep_lib and (item.episode.library_status or MISSING) != ep_lib:
            continue
        if q_low:
            hay = " ".join(
                filter(
                    None,
                    [
                        item.episode.name_en,
                        item.episode.name_zh,
                        item.episode.overview,
                        item.episode.overview_zh,
                    ],
                )
            ).lower()
            if q_low not in hay:
                continue
        base_items.append(item)

    buckets: dict[str, tuple[str, int, list[EpisodeItem]]] = {}
    parent_buckets: dict[str, list[EpisodeItem]] = {}
    parent_seen: dict[str, set[int]] = {}
    unclassified: list[EpisodeItem] = []

    parent_meta: dict[str, tuple[str, int]] = {}
    if all_themes_list:
        for th in all_themes_list:
            if th.parent_key is None:
                parent_meta[th.key] = (th.name, th.sort)

    for item in base_items:
        if not item.themes:
            unclassified.append(item)
            continue
        for th in item.themes:
            if th.key not in buckets:
                buckets[th.key] = (th.name, th.sort, [])
            buckets[th.key][2].append(item)
            pkey = th.parent_key or th.key
            if pkey not in parent_meta:
                parent_meta[pkey] = (th.name if th.parent_key is None else pkey, th.sort)
            seen_ids = parent_seen.setdefault(pkey, set())
            if item.episode.id not in seen_ids:
                seen_ids.add(item.episode.id)
                parent_buckets.setdefault(pkey, []).append(item)

    groups: list[EpisodeThemeGroup] = []
    for key, (name, _sort, items) in sorted(
        buckets.items(), key=lambda kv: (-len(kv[1][2]), kv[1][1])
    ):
        have = sum(1 for x in items if x.episode.library_status == HAVE)
        planned = sum(1 for x in items if x.episode.library_status == PLANNED)
        groups.append(EpisodeThemeGroup(key, name, items, have, planned))
    if unclassified:
        have = sum(1 for x in unclassified if x.episode.library_status == HAVE)
        planned = sum(1 for x in unclassified if x.episode.library_status == PLANNED)
        groups.append(EpisodeThemeGroup("unclassified", "未分类", unclassified, have, planned))

    parent_groups: dict[str, EpisodeThemeGroup] = {}
    ep_top_chips: list[tuple[str, str, int]] = []
    for pkey, items in sorted(
        parent_buckets.items(),
        key=lambda kv: (-len(kv[1]), parent_meta.get(kv[0], (kv[0], 999))[1]),
    ):
        pname = parent_meta.get(pkey, (pkey, 999))[0]
        have = sum(1 for x in items if x.episode.library_status == HAVE)
        planned = sum(1 for x in items if x.episode.library_status == PLANNED)
        parent_groups[pkey] = EpisodeThemeGroup(pkey, pname, items, have, planned)
        ep_top_chips.append((pkey, pname, len(items)))
    if unclassified:
        ep_top_chips.append(("unclassified", "未分类", len(unclassified)))

    ep_active_parent = (
        ep_theme.split(".", 1)[0] if (ep_theme and ep_theme != "unclassified") else ""
    )
    ep_sub_chips: list[tuple[str, str, int]] = []
    if ep_active_parent:
        ep_sub_chips = [
            (g.key, g.name, g.total) for g in groups if g.key.startswith(ep_active_parent + ".")
        ]

    theme_chips = [(g.key, g.name, g.total) for g in groups]

    if not ep_theme:
        active_group = None
        flat_items = base_items
        visible_groups = groups
    elif ep_theme in parent_groups and "." not in ep_theme:
        active_group = parent_groups[ep_theme]
        flat_items = active_group.items
        visible_groups = [active_group]
    else:
        active_group = next((g for g in groups if g.key == ep_theme), None)
        flat_items = active_group.items if active_group else []
        visible_groups = [active_group] if active_group else []

    total_items = len(flat_items)
    ep_pages = max(1, -(-total_items // max(1, page_size)))
    eff_page = min(max(1, ep_page), ep_pages)
    page_items = flat_items[(eff_page - 1) * page_size : eff_page * page_size]

    return {
        "ep_groups": visible_groups,
        "ep_active_group": active_group,
        "ep_items": page_items,
        "ep_items_total": total_items,
        "ep_page": eff_page,
        "ep_pages": ep_pages,
        "ep_theme_chips": theme_chips,
        "ep_top_chips": ep_top_chips,
        "ep_active_parent": ep_active_parent,
        "ep_sub_chips": ep_sub_chips,
        "ep_total_filtered": len(base_items),
        "ep_total_all": len(all_items),
        "ep_years": sorted(years, reverse=True),
        "ep_status": eff_ep_status,
        "ep_status_counts": status_counts,
        "ep_theme": ep_theme,
        "ep_year": ep_year,
        "ep_lib": ep_lib,
        "ep_q": ep_q,
    }


def theme_matched_episodes(
    s: Session,
    f: Filters,
    eff_tab: str,
    *,
    to_download: bool = False,
    limit: int = 30,
) -> tuple[list[Episode], int]:
    """在 /titles 或 /to-download 按主题浏览电视纪录片时，顺带聚合匹配该主题的按集精选单集。"""
    if not f.theme or eff_tab == "youtube" or f.kind == "film":
        return [], 0
    sub_ep = (
        select(EpisodeTheme.episode_id)
        .join(Theme, EpisodeTheme.theme_id == Theme.id)
        .where(or_(Theme.key == f.theme, Theme.key.like(f.theme + ".%")))
    )
    q = (
        select(Episode)
        .join(Season, Episode.season_id == Season.id)
        .join(Title, Season.title_id == Title.id)
        .join(SeriesWatch, Title.series_watch_id == SeriesWatch.id)
        .options(
            selectinload(Episode.themes).selectinload(EpisodeTheme.theme),
            selectinload(Episode.season)
            .selectinload(Season.title)
            .options(selectinload(Title.brand), selectinload(Title.series_watch)),
        )
        .where(
            SeriesWatch.per_episode.is_(True),
            Title.tracking_status == INCLUDED,
            Episode.id.in_(sub_ep),
        )
    )
    if f.brand == "none":
        q = q.where(Title.brand_id.is_(None))
    elif f.brand:
        q = q.join(Brand, Title.brand_id == Brand.id).where(Brand.code == f.brand)

    if to_download:
        q = q.where(Episode.tracking_status == INCLUDED, Episode.library_status != HAVE)
        if f.library == "planned":
            q = q.where(Episode.library_status == PLANNED)
        elif f.library == "missing":
            q = q.where(or_(Episode.library_status == MISSING, Episode.library_status.is_(None)))
    else:
        if f.status == INCLUDED:
            q = q.where(Episode.tracking_status == INCLUDED)
        elif f.status == PENDING:
            q = q.where(or_(Episode.tracking_status == PENDING, Episode.tracking_status.is_(None)))
        elif f.status == EXCLUDED:
            q = q.where(Episode.tracking_status == EXCLUDED)
        if f.library == "have":
            q = q.where(Episode.library_status == HAVE)
        elif f.library == "planned":
            q = q.where(Episode.library_status == PLANNED)
        elif f.library == "missing":
            q = q.where(or_(Episode.library_status == MISSING, Episode.library_status.is_(None)))

    if f.q:
        like = f"%{f.q.strip()}%"
        q = q.where(
            or_(
                Episode.name_en.ilike(like),
                Episode.name_zh.like(like),
                Episode.overview.ilike(like),
                Episode.overview_zh.like(like),
            )
        )

    eps = list(s.scalars(q.order_by(Episode.air_date.desc().nullslast(), Episode.id.desc())))
    if f.year_from or f.year_to:
        filtered: list[Episode] = []
        for ep in eps:
            yr = (
                ep.air_date.year
                if ep.air_date
                else (ep.season.air_date.year if ep.season and ep.season.air_date else None)
            )
            if yr is None:
                continue
            if f.year_from and yr < f.year_from:
                continue
            if f.year_to and yr > f.year_to:
                continue
            filtered.append(ep)
        eps = filtered
    return eps[:limit], len(eps)


def per_episode_pending_overview(s: Session) -> list[dict]:
    """审核页辅助：汇总各按集精选系列的待挑选单集数（不混入作品待审主队列）。"""
    out: list[dict] = []
    watches = list(
        s.scalars(
            select(SeriesWatch)
            .where(SeriesWatch.enabled.is_(True), SeriesWatch.per_episode.is_(True))
            .order_by(SeriesWatch.id)
        )
    )
    for sw in watches:
        title = s.scalar(
            select(Title)
            .options(selectinload(Title.brand), selectinload(Title.series_watch))
            .where(Title.series_watch_id == sw.id)
        )
        if title is None:
            continue
        row = s.execute(
            select(
                func.sum(
                    case(
                        (
                            (Episode.tracking_status == PENDING)
                            | Episode.tracking_status.is_(None),
                            1,
                        ),
                        else_=0,
                    )
                ),
                func.sum(case((Episode.tracking_status == INCLUDED, 1), else_=0)),
            )
            .select_from(Episode)
            .join(Season, Episode.season_id == Season.id)
            .where(Season.title_id == title.id)
        ).first()
        n_pend = int((row[0] if row else 0) or 0)
        n_inc = int((row[1] if row else 0) or 0)
        if n_pend > 0:
            out.append({"title": title, "pending": n_pend, "included": n_inc})
    return out


# ---------- 首页概览与辅助 ----------


def counts(s: Session) -> dict[str, int]:
    by_status = dict(
        s.execute(select(Title.tracking_status, func.count()).group_by(Title.tracking_status)).all()
    )
    included = list(
        s.scalars(
            select(Title)
            .options(selectinload(Title.series_watch))
            .where(Title.tracking_status == INCLUDED)
        )
    )
    lib = library_summaries(s, included)
    return {
        **by_status,
        "total_titles": sum(by_status.values()),
        "to_download_titles": sum(1 for v in lib.values() if v.status not in (HAVE, "none")),
        "planned_titles": sum(1 for v in lib.values() if v.planned),
        "partial_titles": sum(1 for v in lib.values() if v.status == "partial"),
        "have_titles": sum(1 for v in lib.values() if v.status == HAVE),
    }


def source_overview(s: Session) -> dict:
    """首页快捷浏览入口：各启用品牌（含同品牌按集系列）、长片/跨品牌与 YouTube 频道的实时计数。"""
    brands_out = []
    for b in all_brands(s):
        n_inc = int(
            s.scalar(
                select(func.count(Title.id)).where(
                    Title.brand_id == b.id,
                    Title.tracking_status == INCLUDED,
                )
            )
            or 0
        )
        n_pend = int(
            s.scalar(
                select(func.count(Title.id)).where(
                    Title.brand_id == b.id,
                    Title.tracking_status == PENDING,
                )
            )
            or 0
        )
        brands_out.append({"brand": b, "included": n_inc, "pending": n_pend})

    films_included = int(
        s.scalar(
            select(func.count(Title.id)).where(
                Title.kind == "film",
                Title.tracking_status == INCLUDED,
            )
        )
        or 0
    )
    cross_brand_included = int(
        s.scalar(
            select(func.count(Title.id)).where(
                Title.kind == "series",
                Title.brand_id.is_(None),
                Title.tracking_status == INCLUDED,
            )
        )
        or 0
    )

    channels_out = []
    for ch in all_channels(s):
        n_inc = int(
            s.scalar(
                select(func.count(Title.id)).where(
                    Title.channel_id == ch.id, Title.tracking_status == INCLUDED
                )
            )
            or 0
        )
        n_pend = int(
            s.scalar(
                select(func.count(Title.id)).where(
                    Title.channel_id == ch.id, Title.tracking_status == PENDING
                )
            )
            or 0
        )
        channels_out.append({"channel": ch, "included": n_inc, "pending": n_pend})

    return {
        "brands": brands_out,
        "other_tv": {"films": films_included, "cross_brand": cross_brand_included},
        "channels": channels_out,
    }


def history(s: Session, title: Title) -> list[StatusEvent]:
    return list(
        s.scalars(
            select(StatusEvent)
            .where(
                StatusEvent.entity_type == "title",
                StatusEvent.entity_id == title.id,
                StatusEvent.field == "tracking",
            )
            .order_by(StatusEvent.id.desc())
        )
    )


def all_themes(s: Session) -> list[Theme]:
    return list(s.scalars(select(Theme).order_by(Theme.sort)))


def all_brands(s: Session, *, include_disabled: bool = False) -> list[Brand]:
    q = select(Brand)
    if not include_disabled:
        q = q.where(Brand.enabled.is_(True))
    return list(s.scalars(q.order_by(Brand.code)))


def all_channels(s: Session, *, include_disabled: bool = False) -> list[Channel]:
    q = select(Channel)
    if not include_disabled:
        q = q.where(Channel.enabled.is_(True))
    return list(s.scalars(q.order_by(Channel.name)))


# ---------- Jellyfin 未匹配页与匹配状态查询 ----------


def _classify_jellyfin_rows(rows: list[JellyfinItem]) -> dict:
    """将当前 present=True 的 JellyfinItem 归类为未匹配（按父剧聚合）、已忽略与已匹配。"""
    by_jf_id = {r.jellyfin_id: r for r in rows}

    matched: list[JellyfinItem] = []
    ignored: list[JellyfinItem] = []
    raw_unmatched: list[JellyfinItem] = []

    for r in rows:
        if r.entity_id is not None and r.entity_type is not None:
            matched.append(r)
            continue
        parent = by_jf_id.get(r.parent_jellyfin_id) if r.parent_jellyfin_id else None
        if r.ignored or (parent is not None and parent.ignored):
            if r.ignored:
                ignored.append(r)
            continue
        # 有外部编号（TMDB/IMDb/YouTube）或父剧在库外的属于无关影片，不进未匹配页
        if r.match_method == "outside" or r.tmdb_id or r.imdb_id:
            continue
        if parent is not None and (
            parent.match_method == "outside"
            or parent.tmdb_id
            or parent.imdb_id
            or parent.entity_id is not None
        ):
            continue
        raw_unmatched.append(r)

    # 顶层未匹配项：Movie/Series/Video 单独列卡，其下属未匹配 Season/Episode 折叠在 children 内
    unmatched_ids = {r.jellyfin_id for r in raw_unmatched}
    children_by_parent: dict[str, list[JellyfinItem]] = {}
    top_unmatched: list[JellyfinItem] = []
    for r in raw_unmatched:
        if r.parent_jellyfin_id and r.parent_jellyfin_id in unmatched_ids:
            children_by_parent.setdefault(r.parent_jellyfin_id, []).append(r)
        else:
            top_unmatched.append(r)

    for chs in children_by_parent.values():
        chs.sort(
            key=lambda x: (
                0 if x.item_type == "Season" else 1,
                x.season_number or 0,
                x.episode_number or 0,
                x.name,
            )
        )
    top_unmatched.sort(key=lambda x: (x.item_type != "Series", x.item_type != "Movie", x.name))
    ignored.sort(key=lambda x: (x.item_type, x.name))
    matched.sort(key=lambda x: (x.item_type != "Series", x.item_type != "Movie", x.name))

    return {
        "top_unmatched": top_unmatched,
        "children_by_parent": children_by_parent,
        "ignored": ignored,
        "matched": matched,
        "total_present": len(rows),
    }


def unmatched_jellyfin_count(s: Session) -> int:
    rows = list(s.scalars(select(JellyfinItem).where(JellyfinItem.present.is_(True))))
    if not rows:
        return 0
    return len(_classify_jellyfin_rows(rows)["top_unmatched"])


def jellyfin_unmatched_page(
    s: Session,
    *,
    show: str = "unmatched",
    q: str = "",
    page: int = 1,
    page_size: int = JF_MATCHED_PAGE_SIZE,
) -> dict:
    eff_show = show if show in ("unmatched", "ignored", "matched") else "unmatched"
    rows = list(s.scalars(select(JellyfinItem).where(JellyfinItem.present.is_(True))))
    classified = _classify_jellyfin_rows(rows)
    last_sync = s.scalar(select(Run).where(Run.task == "sync-jellyfin").order_by(Run.id.desc()))

    active_items: list[JellyfinItem] = (
        classified["top_unmatched"]
        if eff_show == "unmatched"
        else classified["ignored"]
        if eff_show == "ignored"
        else classified["matched"]
    )

    # 批量加载已匹配目标实体，避免 N+1 查询
    title_ids = {r.entity_id for r in active_items if r.entity_type == "title" and r.entity_id}
    season_ids = {r.entity_id for r in active_items if r.entity_type == "season" and r.entity_id}
    episode_ids = {r.entity_id for r in active_items if r.entity_type == "episode" and r.entity_id}

    seasons_map = (
        {
            se.id: se
            for se in s.scalars(
                select(Season)
                .options(
                    selectinload(Season.title).options(
                        selectinload(Title.brand),
                        selectinload(Title.channel),
                        selectinload(Title.youtube_video),
                    )
                )
                .where(Season.id.in_(season_ids))
            )
        }
        if season_ids
        else {}
    )
    episodes_map = (
        {
            ep.id: ep
            for ep in s.scalars(
                select(Episode)
                .options(
                    selectinload(Episode.season)
                    .selectinload(Season.title)
                    .options(
                        selectinload(Title.brand),
                        selectinload(Title.channel),
                        selectinload(Title.youtube_video),
                    )
                )
                .where(Episode.id.in_(episode_ids))
            )
        }
        if episode_ids
        else {}
    )
    titles_map = (
        {
            t.id: t
            for t in s.scalars(
                select(Title)
                .options(
                    selectinload(Title.brand),
                    selectinload(Title.channel),
                    selectinload(Title.youtube_video),
                )
                .where(Title.id.in_(title_ids))
            )
        }
        if title_ids
        else {}
    )

    entries = []
    for item in active_items:
        target_title = None
        target_season = None
        target_episode = None
        if item.entity_type == "title" and item.entity_id in titles_map:
            target_title = titles_map[item.entity_id]
        elif item.entity_type == "season" and item.entity_id in seasons_map:
            target_season = seasons_map[item.entity_id]
            target_title = target_season.title
        elif item.entity_type == "episode" and item.entity_id in episodes_map:
            target_episode = episodes_map[item.entity_id]
            target_season = target_episode.season
            target_title = target_season.title
        entries.append(
            {
                "item": item,
                "children": classified["children_by_parent"].get(item.jellyfin_id, []),
                "target_title": target_title,
                "target_season": target_season,
                "target_episode": target_episode,
            }
        )

    matched_groups: list[dict] = []
    eff_page, pages, total_groups = 1, 1, 0
    if eff_show == "matched":
        by_tid: dict[int | None, dict] = {}
        for entry in entries:
            tt = entry["target_title"]
            key = tt.id if tt is not None else None
            grp = by_tid.get(key)
            if grp is None:
                grp = {
                    "title": tt,
                    "title_item": None,
                    "seasons": [],
                    "episodes": [],
                    "manual_items": [],
                }
                by_tid[key] = grp
            it = entry["item"]
            if it.match_method == "manual":
                grp["manual_items"].append(it)
            if it.entity_type == "title":
                grp["title_item"] = it
            elif it.entity_type == "season":
                grp["seasons"].append(entry)
            else:
                grp["episodes"].append(entry)

        all_groups = list(by_tid.values())
        for g in all_groups:
            g["seasons"].sort(
                key=lambda x: x["target_season"].season_number if x["target_season"] else 0
            )
            g["episodes"].sort(
                key=lambda x: (
                    x["target_season"].season_number if x["target_season"] else 0,
                    x["target_episode"].episode_number if x["target_episode"] else 0,
                )
            )
        all_groups.sort(
            key=lambda g: (
                g["title"] is None,
                g["title"].kind == "video" if g["title"] else True,
                (g["title"].display_title.lower() if g["title"] else ""),
            )
        )
        q_low = q.strip().lower()
        if q_low:
            all_groups = [
                g
                for g in all_groups
                if (
                    g["title"]
                    and (
                        q_low in (g["title"].display_title or "").lower()
                        or q_low in (g["title"].title_en or "").lower()
                    )
                )
                or (g["title_item"] and q_low in (g["title_item"].name or "").lower())
            ]
        total_groups = len(all_groups)
        pages = max(1, -(-total_groups // max(1, page_size)))
        eff_page = min(max(1, page), pages)
        matched_groups = all_groups[(eff_page - 1) * page_size : eff_page * page_size]

    return {
        "show": eff_show,
        "entries": entries,
        "matched_groups": matched_groups,
        "q": q.strip(),
        "page": eff_page,
        "pages": pages,
        "total_groups": total_groups,
        "last_sync": last_sync,
        "counts": {
            "unmatched": len(classified["top_unmatched"]),
            "ignored": len(classified["ignored"]),
            "matched": len(classified["matched"]),
            "total_present": classified["total_present"],
        },
    }


def jellyfin_for_title(s: Session, title: Title) -> dict:
    """作品详情页辅助：汇总匹配到该作品/季/集的 Jellyfin 条目计数与最新条目。"""
    season_ids = [se.id for se in title.seasons]
    episode_ids = [ep.id for se in title.seasons for ep in se.episodes]
    conds = [(JellyfinItem.entity_type == "title") & (JellyfinItem.entity_id == title.id)]
    if season_ids:
        conds.append(
            (JellyfinItem.entity_type == "season") & JellyfinItem.entity_id.in_(season_ids)
        )
    if episode_ids:
        conds.append(
            (JellyfinItem.entity_type == "episode") & JellyfinItem.entity_id.in_(episode_ids)
        )
    expr = conds[0]
    for c in conds[1:]:
        expr = expr | c
    rows = list(s.scalars(select(JellyfinItem).where(expr, JellyfinItem.present.is_(True))))
    return {
        "items": rows,
        "season_hits": {r.entity_id for r in rows if r.entity_type == "season"},
        "episode_hits": {r.entity_id for r in rows if r.entity_type == "episode"},
        "episode_count_by_season": _count_jf_episodes_by_season(title, rows),
    }


def _count_jf_episodes_by_season(title: Title, rows: list[JellyfinItem]) -> dict[int, int]:
    ep_to_se = {ep.id: se.id for se in title.seasons for ep in se.episodes}
    counts_map: dict[int, int] = {}
    for r in rows:
        if r.item_type != "Episode":
            continue
        if r.entity_type == "episode" and r.entity_id in ep_to_se:
            sid = ep_to_se[r.entity_id]
            counts_map[sid] = counts_map.get(sid, 0) + 1
        elif r.entity_type == "season" and r.entity_id is not None:
            counts_map[r.entity_id] = counts_map.get(r.entity_id, 0) + 1
    return counts_map


# ---------- 单集详情与相邻集查询 ----------


def episode_detail(s: Session, episode_id: int) -> dict | None:
    """加载单集完整详情、所属作品/季、上一集/下一集、外部直链、Jellyfin 匹配与状态历史。"""
    ep = s.scalar(
        select(Episode)
        .options(
            selectinload(Episode.themes).selectinload(EpisodeTheme.theme),
            selectinload(Episode.season)
            .selectinload(Season.title)
            .options(
                selectinload(Title.brand),
                selectinload(Title.series_watch),
                selectinload(Title.seasons).selectinload(Season.episodes),
            ),
        )
        .where(Episode.id == episode_id)
    )
    if ep is None:
        return None

    se = ep.season
    title = se.title

    ordered_eps = [
        e
        for season in sorted(title.seasons, key=lambda x: x.season_number)
        for e in sorted(season.episodes, key=lambda x: x.episode_number)
    ]
    idx = next((i for i, e in enumerate(ordered_eps) if e.id == ep.id), -1)
    prev_ep = ordered_eps[idx - 1] if idx > 0 else None
    next_ep = ordered_eps[idx + 1] if (0 <= idx < len(ordered_eps) - 1) else None

    # 构造外部直链（TMDB 单集页 + IMDb 单集页）
    links: dict[str, str] = {}
    title_tmdb = s.scalar(
        select(ExternalRef.external_id).where(
            ExternalRef.entity_type == "title",
            ExternalRef.entity_id == title.id,
            ExternalRef.source == "tmdb",
        )
    )
    if title_tmdb and title_tmdb.startswith("tv/"):
        tv_id = title_tmdb.removeprefix("tv/")
        links["TMDB 本集"] = (
            f"https://www.themoviedb.org/tv/{tv_id}"
            f"/season/{se.season_number}/episode/{ep.episode_number}"
        )
        links["TMDB 所属剧集"] = f"https://www.themoviedb.org/tv/{tv_id}"

    ep_imdb = s.scalar(
        select(ExternalRef.external_id).where(
            ExternalRef.entity_type == "episode",
            ExternalRef.entity_id == ep.id,
            ExternalRef.source == "imdb",
        )
    )
    if ep_imdb:
        links["IMDb 本集"] = f"https://www.imdb.com/title/{ep_imdb}/"

    # Jellyfin 匹配信息（本集精确匹配 + 所属季/作品匹配兜底）
    ep_jf = list(
        s.scalars(
            select(JellyfinItem)
            .where(JellyfinItem.entity_type == "episode", JellyfinItem.entity_id == ep.id)
            .order_by(JellyfinItem.present.desc(), JellyfinItem.id.desc())
        )
    )
    se_jf = list(
        s.scalars(
            select(JellyfinItem)
            .where(
                JellyfinItem.entity_type == "season",
                JellyfinItem.entity_id == se.id,
                JellyfinItem.present.is_(True),
            )
            .order_by(JellyfinItem.id.desc())
        )
    )
    title_jf = list(
        s.scalars(
            select(JellyfinItem)
            .where(
                JellyfinItem.entity_type == "title",
                JellyfinItem.entity_id == title.id,
                JellyfinItem.present.is_(True),
            )
            .order_by(JellyfinItem.id.desc())
        )
    )

    # 状态变更历史（长青栏目看 episode 事件，普通剧同时展示所属 season 的片源事件）
    ev_cond = (StatusEvent.entity_type == "episode") & (StatusEvent.entity_id == ep.id)
    if not title.per_episode:
        ev_cond = ev_cond | (
            (StatusEvent.entity_type == "season") & (StatusEvent.entity_id == se.id)
        )
    events = list(s.scalars(select(StatusEvent).where(ev_cond).order_by(StatusEvent.id.desc())))

    ep_themes = sorted((et.theme for et in ep.themes), key=lambda th: th.sort)
    confirmed = any(et.confirmed for et in ep.themes)

    return {
        "ep": ep,
        "se": se,
        "t": title,
        "prev_ep": prev_ep,
        "next_ep": next_ep,
        "links": links,
        "ep_themes": ep_themes,
        "ep_confirmed": confirmed,
        "jf_ep": ep_jf,
        "jf_se": se_jf,
        "jf_title": title_jf,
        "events": events,
    }
