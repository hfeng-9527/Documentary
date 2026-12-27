"""网页（FastAPI + Jinja2 + htmx）：纪录片、长青栏目、YouTube、待下载、审核、详情与抽屉。

网页默认只读写数据库；仅在用户主动点击普通系列的“加载本季分集与剧照”时按需调 TMDB 并缓存入库。
"""

# 不用 from __future__ import annotations：FastAPI 要在运行时解析函数里定义的 DB 类型
import html
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import quote_plus, urlencode

import httpx
from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from documentary import __version__
from documentary.core.config import Settings, check_config, load_settings
from documentary.core.db import db_status, make_engine, recent_runs
from documentary.core.http import SourceError
from documentary.core.models import (
    Episode,
    EpisodeTheme,
    ExternalRef,
    JellyfinItem,
    Run,
    Season,
    Title,
    TitleTheme,
)
from documentary.pipeline import actions
from documentary.pipeline.discover import sync_season_episodes_from_tmdb
from documentary.pipeline.prescreen import EXCLUDE, INCLUDE, ORIGIN_ZH
from documentary.pipeline.states import (
    ACTOR_ZH,
    EXCLUDED,
    INCLUDED,
    LIBRARY_ZH,
    PENDING,
    TRACKING_ZH,
    library_summaries,
)
from documentary.web import queries
from documentary.web.queries import ALL_STATUS, Filters, ReviewFilters

HERE = Path(__file__).parent

STATUS_ZH = {"running": "运行中", "success": "成功", "partial": "部分失败", "failed": "失败"}
TRIGGER_ZH = {"cli": "命令行", "cron": "定时", "web": "网页按钮"}
SUGGESTION_ZH = {INCLUDE: "建议收录", EXCLUDE: "建议排除", None: "需人工判断"}
POSTER_BASE = "https://image.tmdb.org/t/p/w185"
POSTER_LARGE_BASE = "https://image.tmdb.org/t/p/w342"
STILL_BASE = "https://image.tmdb.org/t/p/w300"
STILL_LARGE_BASE = "https://image.tmdb.org/t/p/w780"
BACKDROP_BASE = "https://image.tmdb.org/t/p/w780"
TRACKING_FILTER_ZH = {
    INCLUDED: "已收录",
    PENDING: "待审核",
    ALL_STATUS: "全部",
    EXCLUDED: "已排除",
    "upcoming": "待播",
}
QUICK_EXCLUDE_REASONS = ["真人秀/杂片", "题材不感兴趣", "非英语/暂不看"]
ZH_ORIGIN_ZH = {"tmdb": "TMDB", "jellyfin": "Jellyfin", "llm": "AI 翻译", "manual": "人工编辑"}
MATCH_METHOD_ZH = {
    "tmdb": "TMDB 编号",
    "imdb": "IMDb 编号",
    "youtube": "YouTube 编号",
    "parent": "父剧季/集号",
    "manual": "人工绑定",
}


def _localtime(dt: datetime | None, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    if dt is None:
        return ""
    if dt.tzinfo is None:  # SQLite 不存时区，存进去的都是 UTC
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone().strftime(fmt)


def _views_zh(n: int | None) -> str:
    if n is None:
        return ""
    if n >= 100_000_000:
        return f"{n / 100_000_000:.1f} 亿播放"
    if n >= 10_000:
        return f"{n / 10_000:.1f} 万播放"
    return f"{n:,} 播放"


def _votes_zh(n: int | None) -> str:
    if n is None:
        return ""
    if n >= 10_000:
        return f"{n / 10_000:.1f}万"
    return f"{n:,}"


def _has_en_in_zh(zh: str | None, en: str | None) -> bool:
    """若中文标题已内嵌英文原名（如 `银行卡 (Bank Card)`），不再重复显示英文副标题。"""
    if not zh or not en:
        return False
    return en.strip().lower() in zh.lower()


def _download_query(t: Title) -> str:
    """生成适合下载搜片的英文关键词（如 `Planet Earth II 2016 1080p`）。"""
    base = (t.title_en or t.display_title or "").strip()
    parts = [p for p in (base, str(t.year) if t.year else "", "1080p") if p]
    return " ".join(parts)


def _duration_zh(sec: int | None) -> str:
    if not sec:
        return ""
    mins = round(sec / 60)
    if mins >= 60:
        h, m = divmod(mins, 60)
        return f"{h}h {m}m" if m else f"{h}h"
    return f"{mins} 分钟"


def create_app(
    settings: Settings | None = None,
    *,
    tmdb_transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    settings = settings or load_settings()
    app = FastAPI(title="纪录片跟踪", version=__version__, docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["localtime"] = _localtime
    templates.env.filters["views_zh"] = _views_zh
    templates.env.filters["votes_zh"] = _votes_zh
    templates.env.filters["duration_zh"] = _duration_zh
    templates.env.globals.update(
        version=__version__,
        has_en_in_zh=_has_en_in_zh,
        download_query=_download_query,
        STATUS_ZH=STATUS_ZH,
        TRIGGER_ZH=TRIGGER_ZH,
        TRACKING_ZH=TRACKING_ZH,
        TRACKING_FILTER_ZH=TRACKING_FILTER_ZH,
        EP_STATUS_ZH=queries.EP_STATUS_ZH,
        LIBRARY_ZH=LIBRARY_ZH,
        SUGGESTION_ZH=SUGGESTION_ZH,
        REVIEW_SUGGESTIONS=queries.REVIEW_SUGGESTIONS,
        REVIEW_SORTS=queries.REVIEW_SORTS,
        ORIGIN_ZH=ORIGIN_ZH,
        ACTOR_ZH=ACTOR_ZH,
        ZH_ORIGIN_ZH=ZH_ORIGIN_ZH,
        MATCH_METHOD_ZH=MATCH_METHOD_ZH,
        KINDS=queries.KINDS,
        TABS=queries.TABS,
        YEAR_PRESETS=queries.YEAR_PRESETS,
        QUICK_EXCLUDE_REASONS=QUICK_EXCLUDE_REASONS,
        POSTER_BASE=POSTER_BASE,
        POSTER_LARGE_BASE=POSTER_LARGE_BASE,
        STILL_BASE=STILL_BASE,
        STILL_LARGE_BASE=STILL_LARGE_BASE,
        BACKDROP_BASE=BACKDROP_BASE,
    )
    engine = make_engine(settings)

    ready = False

    def db() -> Iterator[Session]:
        nonlocal ready
        if not ready:
            if not db_status(settings).up_to_date:
                raise HTTPException(503, "数据库未初始化或需要升级，先运行 uv run doc db upgrade")
            ready = True
        with Session(engine) as s:
            yield s

    DB = Annotated[Session, Depends(db)]

    def render(request: Request, name: str, *, s: Session | None = None, **ctx) -> HTMLResponse:
        pending_badge = ctx.pop("pending_badge", None)
        jf_unmatched_badge = ctx.pop("jf_unmatched_badge", None)
        if s is not None:
            if pending_badge is None:
                pending_badge = int(
                    s.scalar(select(func.count(Title.id)).where(Title.tracking_status == PENDING))
                    or 0
                )
            if jf_unmatched_badge is None:
                jf_unmatched_badge = queries.unmatched_jellyfin_count(s)
        ctx["pending_badge"] = pending_badge or 0
        ctx["jf_unmatched_badge"] = jf_unmatched_badge or 0
        ctx["nav_path"] = request.url.path
        ctx.setdefault("nav_tab", "")
        return templates.TemplateResponse(request, name, ctx)

    def back(request: Request, default: str = "/") -> RedirectResponse:
        return RedirectResponse(request.headers.get("referer") or default, status_code=303)

    def is_htmx(request: Request) -> bool:
        return request.headers.get("HX-Request") == "true"

    # ---------- 首页 / 概览 ----------

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        check = check_config(settings.config_dir)
        dbs = db_status(settings)
        runs, counts, last_discover, last_jellyfin, last_imdb, jf_unmatched, sources = (
            [],
            {},
            None,
            None,
            None,
            0,
            {
                "brands": [],
                "other_tv": {"films": 0, "cross_brand": 0},
                "channels": [],
            },
        )
        if dbs.up_to_date:
            runs = recent_runs(engine)
            with Session(engine) as s:
                counts = queries.counts(s)
                sources = queries.source_overview(s)
                jf_unmatched = queries.unmatched_jellyfin_count(s)
                last_discover = s.scalar(
                    select(Run).where(Run.task == "discover").order_by(Run.id.desc()).limit(1)
                )
                last_jellyfin = s.scalar(
                    select(Run).where(Run.task == "sync-jellyfin").order_by(Run.id.desc()).limit(1)
                )
                last_imdb = s.scalar(
                    select(Run).where(Run.task == "sync-imdb").order_by(Run.id.desc()).limit(1)
                )
        return render(
            request,
            "index.html",
            pending_badge=counts.get("pending", 0),
            jf_unmatched_badge=jf_unmatched,
            check=check,
            db=dbs,
            runs=runs,
            settings=settings,
            counts=counts,
            sources=sources,
            last_discover=last_discover,
            last_jellyfin=last_jellyfin,
            last_imdb=last_imdb,
            jf_unmatched=jf_unmatched,
        )

    @app.get("/health", response_class=PlainTextResponse)
    def health():
        return "ok"

    # ---------- 历史 /evergreen 入口重定向至统一纪录片列表 ----------

    @app.get("/evergreen")
    def evergreen():
        return RedirectResponse("/titles?tab=tv", status_code=302)

    # ---------- 审核工作台 ----------

    @app.get("/review", response_class=HTMLResponse)
    def review(
        request: Request,
        s: DB,
        source: str = "",
        suggestion: str = "",
        theme: str = "",
        year_from: Annotated[str, Query()] = "",
        sort: str = "group",
        q: str = "",
        page: int = 1,
    ):
        yf = int(year_from) if year_from.isdigit() else None
        eff_sort = sort if sort in queries.REVIEW_SORTS else "group"
        rf = ReviewFilters(
            source=source,
            suggestion=suggestion,
            theme=theme,
            year_from=yf,
            sort=eff_sort,
            q=q,
            page=page,
        )
        rp = queries.review_page(
            s,
            page=page,
            source=source,
            suggestion=suggestion,
            theme=theme,
            year_from=yf,
            sort=eff_sort,
            q_text=q,
        )
        all_th = queries.all_themes(s)
        return render(
            request,
            "review.html",
            s=s,
            pending_badge=rp.all_pending,
            rf=rf,
            review_page=rp,
            groups=rp.groups,
            total=rp.total,
            themes=all_th,
            top_themes=[t for t in all_th if t.parent_key is None],
            ep_series_pending=queries.per_episode_pending_overview(s),
        )

    @app.post("/review/{title_id}")
    def review_one(
        request: Request,
        s: DB,
        title_id: int,
        action: Annotated[str, Form()],
        reason: Annotated[str, Form()] = "",
        themes: Annotated[list[str] | None, Form()] = None,
        edit_themes: Annotated[str, Form()] = "",
        scope: Annotated[str, Form()] = "review",
    ):
        title = _get_title(s, title_id)
        if action == "include":
            actions.include(s, title, themes=(themes or []) if edit_themes else None)
            done = "已收录"
        elif action == "exclude":
            actions.exclude(s, title, reason=reason)
            done = "已排除"
        elif action == "pending":
            actions.change_tracking(s, title, PENDING, reason="撤回待审核")
            done = "待审核"
        else:
            raise HTTPException(400, "action 只能是 include、exclude 或 pending")
        s.commit()
        if is_htmx(request):
            if scope == "card":
                s.expire_all()
                title = _get_title(s, title_id)
                lib = library_summaries(s, [title])[title.id]
                return render(request, "_card_actions.html", s=s, t=title, lib=lib)
            return HTMLResponse(
                f'<p class="done muted">{html.escape(title.display_title)}：{done}'
                f' · <a href="/title/{title.id}">详情</a></p>'
            )
        return back(request, "/review")

    @app.post("/review-group")
    def review_group(
        request: Request,
        s: DB,
        mode: Annotated[str, Form()],
        brand_id: Annotated[str, Form()] = "",
        channel_id: Annotated[str, Form()] = "",
        suggestion: Annotated[str, Form()] = "",
        theme: Annotated[str, Form()] = "",
        year_from: Annotated[str, Form()] = "",
        q: Annotated[str, Form()] = "",
    ):
        if mode not in ("all", "suggested", "exclude_suggested"):
            raise HTTPException(400, "mode 只能是 all、suggested 或 exclude_suggested")
        bid = int(brand_id) if brand_id else None
        cid = int(channel_id) if channel_id else None
        yf = int(year_from) if year_from.isdigit() else None
        has_sub_filter = bool(suggestion or theme or yf or q.strip())
        title_ids = (
            queries.review_group_title_ids(
                s,
                brand_id=bid,
                channel_id=cid,
                suggestion=suggestion,
                theme=theme,
                year_from=yf,
                q_text=q,
            )
            if has_sub_filter
            else None
        )
        actions.apply_group(s, bid, mode, channel_id=cid, title_ids=title_ids)
        s.commit()
        return back(request, "/review")

    # ---------- 作品 / 纪录片 / YouTube / 待下载列表 ----------

    def _filters(
        tab: str = "",
        brand: str = "",
        channel: str = "",
        theme: str = "",
        kind: str = "",
        per_episode: str = "",
        year_from: Annotated[str, Query()] = "",
        year_to: Annotated[str, Query()] = "",
        library: str = "",
        status: str = INCLUDED,
        sort: str = "year",
        q: str = "",
        page: int = 1,
    ) -> Filters:
        valid_status = status if status in TRACKING_FILTER_ZH else INCLUDED
        return Filters(
            tab=tab if tab in queries.TABS else "",
            brand=brand,
            channel=channel,
            theme=theme,
            kind=kind if kind in queries.KINDS else "",
            per_episode=per_episode in ("1", "true", "on"),
            year_from=int(year_from) if year_from.isdigit() else None,
            year_to=int(year_to) if year_to.isdigit() else None,
            library=library if library in queries.LIBRARY_FILTERS else "",
            status=valid_status,
            sort=sort if sort in queries.SORTS else "year",
            q=q.strip(),
            page=page,
        )

    def _list(request: Request, s: Session, f: Filters, *, to_download: bool):
        all_th = queries.all_themes(s)
        top_themes = [t for t in all_th if t.parent_key is None]
        active_parent = f.theme.split(".", 1)[0] if f.theme else ""
        sub_themes = [t for t in all_th if t.parent_key == active_parent] if active_parent else []
        eff_tab = (
            f.effective_tab if not to_download else (f.tab if f.tab in queries.TABS else "all")
        )
        matched_eps, matched_eps_total = queries.theme_matched_episodes(
            s, f, eff_tab, to_download=to_download
        )
        return render(
            request,
            "titles.html",
            s=s,
            nav_tab=eff_tab,
            page=queries.list_titles(s, f, to_download=to_download),
            f=f,
            eff_tab=eff_tab,
            to_download=to_download,
            path="/to-download" if to_download else "/titles",
            brands=queries.all_brands(s),
            channels=queries.all_channels(s),
            themes=top_themes,
            sub_themes=sub_themes,
            active_parent=active_parent,
            sorts=queries.SORTS,
            library_filters=queries.LIBRARY_FILTERS,
            matched_episodes=matched_eps,
            matched_episodes_total=matched_eps_total,
        )

    @app.get("/titles", response_class=HTMLResponse)
    def titles(request: Request, s: DB, f: Annotated[Filters, Depends(_filters)]):
        return _list(request, s, f, to_download=False)

    @app.get("/to-download", response_class=HTMLResponse)
    def to_download(
        request: Request,
        s: DB,
        tab: str = "",
        brand: str = "",
        channel: str = "",
        theme: str = "",
        kind: str = "",
        per_episode: str = "",
        year_from: Annotated[str, Query()] = "",
        year_to: Annotated[str, Query()] = "",
        library: str = "",
        sort: str = "rating",
        q: str = "",
        page: int = 1,
    ):
        f = _filters(
            tab=tab,
            brand=brand,
            channel=channel,
            theme=theme,
            kind=kind,
            per_episode=per_episode,
            year_from=year_from,
            year_to=year_to,
            library=library,
            status=INCLUDED,
            sort=sort,
            q=q,
            page=page,
        )
        return _list(request, s, f, to_download=True)

    @app.get("/search", response_class=HTMLResponse)
    def search(request: Request, s: DB, q: str = ""):
        results = queries.search(s, q)
        ep_results = queries.search_episodes(s, q) if q.strip() else []
        libs = library_summaries(s, results) if results else {}
        ratings = queries.best_ratings(s, [t.id for t in results]) if results else {}
        missing_cover = [
            t.id for t in results if t.kind != "video" and not t.poster_path and not t.backdrop_path
        ]
        stills = queries._first_episode_stills(s, missing_cover) if missing_cover else {}
        return render(
            request,
            "search.html",
            s=s,
            q=q,
            results=results,
            ep_results=ep_results,
            libs=libs,
            ratings=ratings,
            stills=stills,
        )

    # ---------- Jellyfin 未匹配与绑定管理 ----------

    @app.get("/jellyfin/unmatched", response_class=HTMLResponse)
    def jellyfin_unmatched(
        request: Request, s: DB, show: str = "unmatched", q: str = "", page: int = 1
    ):
        data = queries.jellyfin_unmatched_page(s, show=show, q=q, page=page)
        return render(
            request,
            "jellyfin_unmatched.html",
            s=s,
            jf_unmatched_badge=data["counts"]["unmatched"],
            show=data["show"],
            entries=data["entries"],
            matched_groups=data["matched_groups"],
            jf_q=data["q"],
            jf_page=data["page"],
            jf_pages=data["pages"],
            jf_total_groups=data["total_groups"],
            last_sync=data["last_sync"],
            jf_counts=data["counts"],
        )

    @app.get("/jellyfin/search-targets", response_class=HTMLResponse)
    def jellyfin_search_targets(request: Request, s: DB, item_id: int, q: str = ""):
        item = s.get(JellyfinItem, item_id) or _404()
        results = queries.search(s, q, limit=15) if q.strip() else []
        return render(
            request,
            "_jellyfin_targets.html",
            s=s,
            item=item,
            q=q,
            results=results,
        )

    @app.post("/jellyfin/item/{item_id}/bind")
    def jellyfin_bind(
        request: Request,
        s: DB,
        item_id: int,
        title_id: Annotated[int, Form()],
        season_number: Annotated[str, Form()] = "",
        episode_number: Annotated[str, Form()] = "",
    ):
        item = s.get(JellyfinItem, item_id) or _404()
        title = _get_title(s, title_id)
        se_num = int(season_number) if season_number.strip().isdigit() else None
        ep_num = int(episode_number) if episode_number.strip().isdigit() else None
        actions.bind_jellyfin_item(s, item, title, season_number=se_num, episode_number=ep_num)
        s.commit()
        if is_htmx(request):
            return HTMLResponse(
                f'<p class="done muted">✓ 已将「{html.escape(item.name)}」绑定到 '
                f'<a href="/title/{title.id}">{html.escape(title.display_title)}</a>'
                f"（已收录并标为已入库）</p>"
            )
        return RedirectResponse("/jellyfin/unmatched", status_code=303)

    @app.post("/jellyfin/item/{item_id}/ignore")
    def jellyfin_ignore(request: Request, s: DB, item_id: int):
        item = s.get(JellyfinItem, item_id) or _404()
        actions.ignore_jellyfin_item(s, item, ignored=True)
        s.commit()
        if is_htmx(request):
            return HTMLResponse(
                f'<p class="done muted">已忽略「{html.escape(item.name)}」（后续同步不再提示）</p>'
            )
        return RedirectResponse("/jellyfin/unmatched", status_code=303)

    @app.post("/jellyfin/item/{item_id}/unignore")
    def jellyfin_unignore(request: Request, s: DB, item_id: int):
        item = s.get(JellyfinItem, item_id) or _404()
        actions.ignore_jellyfin_item(s, item, ignored=False)
        s.commit()
        if is_htmx(request):
            return HTMLResponse(
                f'<p class="done muted">已恢复「{html.escape(item.name)}」至待处理列表</p>'
            )
        return RedirectResponse("/jellyfin/unmatched?show=ignored", status_code=303)

    @app.post("/jellyfin/item/{item_id}/unbind")
    def jellyfin_unbind(request: Request, s: DB, item_id: int):
        item = s.get(JellyfinItem, item_id) or _404()
        actions.unbind_jellyfin_item(s, item)
        s.commit()
        if is_htmx(request):
            return HTMLResponse(
                f'<p class="done muted">已解除「{html.escape(item.name)}」的手工绑定</p>'
            )
        return RedirectResponse("/jellyfin/unmatched?show=matched", status_code=303)

    # ---------- 单集详情抽屉、独立详情页与单集中文编辑 ----------

    def _render_episode_drawer(
        request: Request, s: Session, episode_id: int, *, mutated: bool = False
    ) -> HTMLResponse:
        detail = queries.episode_detail(s, episode_id)
        if detail is None:
            _404()
        resp = render(
            request,
            "_episode_drawer.html",
            s=s,
            themes=queries.all_themes(s),
            **detail,
        )
        if mutated:
            resp.headers["HX-Trigger"] = "doc-drawer-mutated"
        return resp

    @app.get("/episode/{episode_id}/drawer", response_class=HTMLResponse)
    def episode_drawer(request: Request, s: DB, episode_id: int):
        return _render_episode_drawer(request, s, episode_id)

    @app.get("/episode/{episode_id}", response_class=HTMLResponse)
    def episode_page(request: Request, s: DB, episode_id: int):
        detail = queries.episode_detail(s, episode_id)
        if detail is None:
            _404()
        return render(
            request,
            "episode.html",
            s=s,
            themes=queries.all_themes(s),
            **detail,
        )

    @app.post("/episode/{episode_id}/zh")
    def update_episode_zh(
        request: Request,
        s: DB,
        episode_id: int,
        name_zh: Annotated[str, Form()] = "",
        overview_zh: Annotated[str, Form()] = "",
        scope: Annotated[str, Form()] = "episode_page",
    ):
        ep = s.get(Episode, episode_id) or _404()
        actions.update_episode_zh(s, ep, name_zh=name_zh, overview_zh=overview_zh)
        s.commit()
        if is_htmx(request) and scope == "drawer":
            s.expire_all()
            return _render_episode_drawer(request, s, episode_id, mutated=True)
        return RedirectResponse(f"/episode/{episode_id}", status_code=303)

    @app.post("/episode/{episode_id}/tracking")
    def update_episode_tracking(
        request: Request,
        s: DB,
        episode_id: int,
        action: Annotated[str, Form()],
        reason: Annotated[str, Form()] = "",
        scope: Annotated[str, Form()] = "library",
        view: Annotated[str, Form()] = "theme",
        ep_status: Annotated[str, Form()] = "",
        ep_theme: Annotated[str, Form()] = "",
        ep_year: Annotated[str, Form()] = "",
        ep_lib: Annotated[str, Form()] = "",
        ep_q: Annotated[str, Form()] = "",
        ep_page: Annotated[str, Form()] = "1",
    ):
        ep = s.scalar(
            select(Episode)
            .options(selectinload(Episode.season).selectinload(Season.title))
            .where(Episode.id == episode_id)
        )
        if ep is None:
            _404()
        target_map = {"include": INCLUDED, "exclude": EXCLUDED, "pending": PENDING}
        if action not in target_map:
            raise HTTPException(400, "action 只能是 include、exclude 或 pending")
        new_st = target_map[action]
        actions.change_episode_tracking(s, ep, new_st, reason=reason)
        if scope == "drawer":
            s.commit()
            if is_htmx(request):
                s.expire_all()
                return _render_episode_drawer(request, s, episode_id, mutated=True)
            return RedirectResponse(f"/episode/{episode_id}", status_code=303)
        if scope == "episode_page":
            s.commit()
            if is_htmx(request):
                return Response(status_code=200, headers={"HX-Redirect": f"/episode/{episode_id}"})
            return RedirectResponse(f"/episode/{episode_id}", status_code=303)
        if scope == "theme_card" and is_htmx(request):
            s.commit()
            done = TRACKING_ZH.get(new_st, new_st)
            return HTMLResponse(
                f'<p class="done muted">{html.escape(ep.display_name)}：{done}'
                f' · <a href="/episode/{ep.id}">详情</a></p>'
            )
        if is_htmx(request):
            return _library_fragment(
                request,
                s,
                ep.season.title,
                ep.season_id if view == "season" else None,
                selected_season=ep.season.season_number if view == "season" else None,
                view=view,
                ep_status=ep_status,
                ep_theme=ep_theme,
                ep_year=int(ep_year) if ep_year.isdigit() else None,
                ep_lib=ep_lib,
                ep_q=ep_q,
                ep_page=int(ep_page) if ep_page.isdigit() else 1,
            )
        s.commit()
        return back(request, f"/title/{ep.season.title_id}")

    @app.post("/title/{title_id}/episode-tracking-batch")
    def batch_episode_tracking_route(
        request: Request,
        s: DB,
        title_id: int,
        group_key: Annotated[str, Form()],
        action: Annotated[str, Form()],
        ep_status: Annotated[str, Form()] = "",
        ep_theme: Annotated[str, Form()] = "",
        ep_year: Annotated[str, Form()] = "",
        ep_lib: Annotated[str, Form()] = "",
        ep_q: Annotated[str, Form()] = "",
        ep_page: Annotated[str, Form()] = "1",
    ):
        title = _get_title(s, title_id)
        target_map = {"include": INCLUDED, "exclude": EXCLUDED, "pending": PENDING}
        if action not in target_map:
            raise HTTPException(400, "action 只能是 include、exclude 或 pending")
        ep_year_int = int(ep_year) if ep_year.isdigit() else None
        all_th = queries.all_themes(s)
        ctx = queries.episode_theme_context(
            title,
            ep_status=ep_status,
            ep_theme=group_key,
            ep_year=ep_year_int,
            ep_lib=ep_lib,
            ep_q=ep_q,
            all_themes_list=all_th,
        )
        eps = [item.episode for g in ctx["ep_groups"] for item in g.items]
        actions.batch_episode_tracking(
            s, eps, target_map[action], reason=f"按主题组批量操作（{group_key}）"
        )
        if is_htmx(request):
            return _library_fragment(
                request,
                s,
                title,
                None,
                view="theme",
                ep_status=ep_status,
                ep_theme=ep_theme,
                ep_year=ep_year_int,
                ep_lib=ep_lib,
                ep_q=ep_q,
                ep_page=int(ep_page) if ep_page.isdigit() else 1,
            )
        s.commit()
        return back(request, f"/title/{title_id}")

    # ---------- 侧滑快速预览抽屉 ----------

    @app.get("/title/{title_id}/drawer", response_class=HTMLResponse)
    def title_drawer(request: Request, s: DB, title_id: int):
        title = _get_title(s, title_id)
        lib = library_summaries(s, [title])[title.id]
        return render(
            request,
            "_drawer.html",
            s=s,
            t=title,
            lib=lib,
            refs=_refs(s, title),
            ratings=queries.ratings_for(s, title),
            themes=queries.all_themes(s),
            seasons_desc=list(reversed(title.seasons)),
        )

    # ---------- 详情页、首屏顺手审核、中文编辑与按需加载分集 ----------

    def _review_ctx_from(
        r_source: str = "",
        r_sugg: str = "",
        r_theme: str = "",
        r_year: str = "",
        r_q: str = "",
    ) -> dict[str, str]:
        return {
            "r_source": r_source,
            "r_sugg": r_sugg,
            "r_theme": r_theme,
            "r_year": r_year,
            "r_q": r_q,
        }

    def _review_ctx_qs(rctx: dict[str, str]) -> str:
        return urlencode({k: v for k, v in rctx.items() if v})

    @app.get("/title/{title_id}", response_class=HTMLResponse)
    def detail(
        request: Request,
        s: DB,
        title_id: int,
        view: str = "theme",
        season: int | None = None,
        ep_status: str = "",
        ep_theme: str = "",
        ep_year: Annotated[str, Query()] = "",
        ep_lib: str = "",
        ep_q: str = "",
        ep_page: int = 1,
        open_season: int | None = None,
        r_source: str = "",
        r_sugg: str = "",
        r_theme: str = "",
        r_year: str = "",
        r_q: str = "",
    ):
        title = _get_title(s, title_id)
        eff_view = "season" if view == "season" else "theme"
        ep_year_int = int(ep_year) if ep_year.isdigit() else None
        all_th = queries.all_themes(s)
        rctx = _review_ctx_from(r_source, r_sugg, r_theme, r_year, r_q)
        next_id = queries.next_pending_id(
            s,
            title,
            source=r_source,
            suggestion=r_sugg,
            theme=r_theme,
            year_from=int(r_year) if r_year.isdigit() else None,
            q_text=r_q,
        )
        fallback_still = None
        if not title.poster_path and not title.backdrop_path and title.kind != "video":
            fallback_still = next(
                (ep.still_path for se in title.seasons for ep in se.episodes if ep.still_path),
                None,
            )
        return render(
            request,
            "detail.html",
            s=s,
            t=title,
            fallback_still=fallback_still,
            refs=_refs(s, title),
            ratings=queries.ratings_for(s, title),
            history=queries.history(s, title),
            themes=all_th,
            rctx=rctx,
            rctx_qs=_review_ctx_qs(rctx),
            next_pending_id=next_id,
            **_library_ctx(
                s,
                title,
                selected_season=season,
                open_season=open_season,
                view=eff_view,
                ep_status=ep_status,
                ep_theme=ep_theme,
                ep_year=ep_year_int,
                ep_lib=ep_lib,
                ep_q=ep_q,
                ep_page=ep_page,
                all_th=all_th,
            ),
        )

    @app.get("/title/{title_id}/library-panel", response_class=HTMLResponse)
    def detail_library_panel(
        request: Request,
        s: DB,
        title_id: int,
        view: str = "theme",
        season: int | None = None,
        ep_status: str = "",
        ep_theme: str = "",
        ep_year: Annotated[str, Query()] = "",
        ep_lib: str = "",
        ep_q: str = "",
        ep_page: int = 1,
    ):
        """局部刷新季/分集面板（切季、切状态、切主题、翻页时不重置整页滚动位置）。"""
        title = _get_title(s, title_id)
        all_th = queries.all_themes(s)
        return render(
            request,
            "_library.html",
            s=s,
            t=title,
            themes=all_th,
            **_library_ctx(
                s,
                title,
                selected_season=season,
                view="season" if view == "season" else "theme",
                ep_status=ep_status,
                ep_theme=ep_theme,
                ep_year=int(ep_year) if ep_year.isdigit() else None,
                ep_lib=ep_lib,
                ep_q=ep_q,
                ep_page=ep_page,
                all_th=all_th,
            ),
        )

    @app.post("/title/{title_id}/quick-review")
    def detail_quick_review(
        request: Request,
        s: DB,
        title_id: int,
        action: Annotated[str, Form()],
        reason: Annotated[str, Form()] = "",
        themes: Annotated[list[str] | None, Form()] = None,
        edit_themes: Annotated[str, Form()] = "",
        go_next: Annotated[str, Form()] = "",
        r_source: Annotated[str, Form()] = "",
        r_sugg: Annotated[str, Form()] = "",
        r_theme: Annotated[str, Form()] = "",
        r_year: Annotated[str, Form()] = "",
        r_q: Annotated[str, Form()] = "",
        scope: Annotated[str, Form()] = "detail",
    ):
        """详情页或侧滑抽屉首屏顺手审核：支持原地解锁片源区、以及“保存并看下一部”。"""
        title = _get_title(s, title_id)
        rctx = _review_ctx_from(r_source, r_sugg, r_theme, r_year, r_q)
        next_id = (
            queries.next_pending_id(
                s,
                title,
                source=r_source,
                suggestion=r_sugg,
                theme=r_theme,
                year_from=int(r_year) if r_year.isdigit() else None,
                q_text=r_q,
            )
            if go_next
            else None
        )
        if action == "include":
            actions.include(s, title, themes=(themes or []) if edit_themes else None)
        elif action == "exclude":
            actions.exclude(s, title, reason=reason)
        elif action == "pending":
            actions.change_tracking(s, title, PENDING, reason="退回待审核")
        else:
            raise HTTPException(400, "action 只能是 include、exclude 或 pending")
        s.commit()

        if go_next:
            qs = _review_ctx_qs(rctx)
            target = f"/title/{next_id}" + (f"?{qs}" if qs else "") if next_id else "/review"
            if is_htmx(request):
                return Response(status_code=200, headers={"HX-Redirect": target})
            return RedirectResponse(target, status_code=303)

        if is_htmx(request):
            s.expire_all()
            title = _get_title(s, title_id)
            if scope == "drawer":
                lib = library_summaries(s, [title])[title.id]
                resp = render(
                    request,
                    "_drawer.html",
                    s=s,
                    t=title,
                    lib=lib,
                    refs=_refs(s, title),
                    ratings=queries.ratings_for(s, title),
                    themes=queries.all_themes(s),
                    seasons_desc=list(reversed(title.seasons)),
                )
                resp.headers["HX-Trigger"] = "doc-drawer-mutated"
                return resp
            all_th = queries.all_themes(s)
            nxt = queries.next_pending_id(
                s,
                title,
                source=r_source,
                suggestion=r_sugg,
                theme=r_theme,
                year_from=int(r_year) if r_year.isdigit() else None,
                q_text=r_q,
            )
            return render(
                request,
                "_detail_workspace.html",
                s=s,
                t=title,
                themes=all_th,
                rctx=rctx,
                rctx_qs=_review_ctx_qs(rctx),
                next_pending_id=nxt,
                **_library_ctx(s, title, all_th=all_th),
            )
        return RedirectResponse(f"/title/{title_id}", status_code=303)

    @app.post("/title/{title_id}/zh")
    def update_title_zh(
        s: DB,
        title_id: int,
        title_zh: Annotated[str, Form()] = "",
        overview_zh: Annotated[str, Form()] = "",
    ):
        actions.update_zh(s, _get_title(s, title_id), title_zh=title_zh, overview_zh=overview_zh)
        s.commit()
        return RedirectResponse(f"/title/{title_id}", status_code=303)

    @app.post("/season/{season_id}/sync-episodes")
    def sync_season_episodes(
        request: Request,
        s: DB,
        season_id: int,
    ):
        """方案 A 按需拉取普通系列某一季的分集与剧照，写入数据库与 raw.db。"""
        se = s.scalar(
            select(Season)
            .options(
                selectinload(Season.title).selectinload(Title.series_watch),
                selectinload(Season.episodes),
            )
            .where(Season.id == season_id)
        )
        if se is None:
            _404()
        sync_error: str | None = None
        synced_count = 0
        try:
            synced_count = sync_season_episodes_from_tmdb(
                s, settings, se, transport=tmdb_transport, sleep=lambda _sec: None
            )
            s.commit()
        except SourceError as e:
            s.rollback()
            sync_error = str(e)

        if is_htmx(request):
            s.expire_all()
            title = _get_title(s, se.title_id)
            all_th = queries.all_themes(s)
            return render(
                request,
                "_library.html",
                s=s,
                t=title,
                themes=all_th,
                sync_error=sync_error,
                sync_notice=f"已加载第 {se.season_number} 季共 {synced_count} 集与剧照"
                if (not sync_error and synced_count)
                else ("TMDB 暂未收录该季分集信息" if not sync_error else None),
                **_library_ctx(
                    s,
                    title,
                    selected_season=se.season_number,
                    open_season=se.id,
                    view="season" if title.per_episode else "theme",
                    all_th=all_th,
                ),
            )
        return RedirectResponse(f"/title/{se.title_id}?season={se.season_number}", status_code=303)

    @app.post("/title/{title_id}/tracking")
    def tracking(
        request: Request,
        s: DB,
        title_id: int,
        status: Annotated[str, Form()],
        reason: Annotated[str, Form()] = "",
    ):
        if status not in TRACKING_ZH:
            raise HTTPException(400, "未知的跟踪状态")
        actions.change_tracking(s, _get_title(s, title_id), status, reason=reason)
        s.commit()
        return RedirectResponse(f"/title/{title_id}", status_code=303)

    @app.post("/title/{title_id}/themes")
    def themes(
        s: DB,
        title_id: int,
        themes: Annotated[list[str] | None, Form()] = None,
    ):
        actions.set_themes(s, _get_title(s, title_id), themes or [])
        s.commit()
        return RedirectResponse(f"/title/{title_id}", status_code=303)

    @app.post("/episode/{episode_id}/themes")
    def episode_themes(
        request: Request,
        s: DB,
        episode_id: int,
        themes: Annotated[list[str] | None, Form()] = None,
        scope: Annotated[str, Form()] = "library",
        view: Annotated[str, Form()] = "theme",
        ep_status: Annotated[str, Form()] = "",
        ep_theme: Annotated[str, Form()] = "",
        ep_year: Annotated[str, Form()] = "",
        ep_lib: Annotated[str, Form()] = "",
        ep_q: Annotated[str, Form()] = "",
        ep_page: Annotated[str, Form()] = "1",
    ):
        ep = s.scalar(
            select(Episode)
            .options(
                selectinload(Episode.season).selectinload(Season.title),
                selectinload(Episode.themes).selectinload(EpisodeTheme.theme),
            )
            .where(Episode.id == episode_id)
        )
        if ep is None:
            _404()
        actions.set_episode_themes(s, ep, themes or [])
        if scope == "drawer":
            s.commit()
            if is_htmx(request):
                s.expire_all()
                return _render_episode_drawer(request, s, episode_id, mutated=True)
            return RedirectResponse(f"/episode/{episode_id}", status_code=303)
        if scope == "episode_page":
            s.commit()
            return RedirectResponse(f"/episode/{episode_id}", status_code=303)
        if is_htmx(request):
            return _library_fragment(
                request,
                s,
                ep.season.title,
                selected_season=ep.season.season_number if view == "season" else None,
                open_season=ep.season_id if view == "season" else None,
                view=view,
                ep_status=ep_status,
                ep_theme=ep_theme,
                ep_year=int(ep_year) if ep_year.isdigit() else None,
                ep_lib=ep_lib,
                ep_q=ep_q,
                ep_page=int(ep_page) if ep_page.isdigit() else 1,
            )
        s.commit()
        return back(request, f"/title/{ep.season.title_id}")

    # ---------- 片源状态 ----------

    def _status(status: str) -> str:
        if status not in LIBRARY_ZH:
            raise HTTPException(400, "片源状态只能是 missing / planned / have")
        return status

    def _library_fragment(
        request: Request,
        s: Session,
        title: Title,
        open_season: int | None,
        *,
        selected_season: int | None = None,
        view: str = "theme",
        ep_status: str = "",
        ep_theme: str = "",
        ep_year: int | None = None,
        ep_lib: str = "",
        ep_q: str = "",
        ep_page: int = 1,
    ):
        s.commit()
        s.expire_all()
        title = _get_title(s, title.id)
        all_th = queries.all_themes(s)
        return render(
            request,
            "_library.html",
            s=s,
            t=title,
            themes=all_th,
            **_library_ctx(
                s,
                title,
                selected_season=selected_season,
                open_season=open_season,
                view="season" if view == "season" else "theme",
                ep_status=ep_status,
                ep_theme=ep_theme,
                ep_year=ep_year,
                ep_lib=ep_lib,
                ep_q=ep_q,
                ep_page=ep_page,
                all_th=all_th,
            ),
        )

    @app.post("/library/season/{season_id}")
    def library_season(
        request: Request,
        s: DB,
        season_id: int,
        status: Annotated[str, Form()],
        scope: Annotated[str, Form()] = "library",
        episode_id: Annotated[str, Form()] = "",
    ):
        se = s.get(Season, season_id) or _404()
        actions.mark(s, se, _status(status))
        if scope == "drawer" and episode_id.isdigit():
            s.commit()
            if is_htmx(request):
                s.expire_all()
                return _render_episode_drawer(request, s, int(episode_id), mutated=True)
            return RedirectResponse(f"/episode/{int(episode_id)}", status_code=303)
        if scope == "episode_page" and episode_id.isdigit():
            s.commit()
            if is_htmx(request):
                return Response(
                    status_code=200, headers={"HX-Redirect": f"/episode/{int(episode_id)}"}
                )
            return RedirectResponse(f"/episode/{int(episode_id)}", status_code=303)
        if is_htmx(request):
            return _library_fragment(
                request,
                s,
                se.title,
                se.id,
                selected_season=se.season_number,
                view="season",
            )
        s.commit()
        return back(request)

    @app.post("/library/season/{season_id}/episodes")
    def library_season_episodes(
        request: Request, s: DB, season_id: int, status: Annotated[str, Form()]
    ):
        se = s.get(Season, season_id) or _404()
        actions.mark_season_episodes(s, se, _status(status))
        if is_htmx(request):
            return _library_fragment(
                request,
                s,
                se.title,
                se.id,
                selected_season=se.season_number,
                view="season",
            )
        s.commit()
        return back(request)

    @app.post("/library/title/{title_id}/theme-episodes")
    def library_theme_episodes(
        request: Request,
        s: DB,
        title_id: int,
        group_key: Annotated[str, Form()],
        status: Annotated[str, Form()],
        ep_status: Annotated[str, Form()] = "",
        ep_theme: Annotated[str, Form()] = "",
        ep_year: Annotated[str, Form()] = "",
        ep_lib: Annotated[str, Form()] = "",
        ep_q: Annotated[str, Form()] = "",
        ep_page: Annotated[str, Form()] = "1",
    ):
        title = _get_title(s, title_id)
        eff_status = _status(status)
        ep_year_int = int(ep_year) if ep_year.isdigit() else None
        all_th = queries.all_themes(s)
        ctx = queries.episode_theme_context(
            title,
            ep_status=ep_status,
            ep_theme=group_key,
            ep_year=ep_year_int,
            ep_lib=ep_lib,
            ep_q=ep_q,
            all_themes_list=all_th,
        )
        eps = [item.episode for g in ctx["ep_groups"] for item in g.items]
        actions.mark_episodes_batch(s, eps, eff_status, reason=f"按主题组标记（{group_key}）")
        if is_htmx(request):
            return _library_fragment(
                request,
                s,
                title,
                None,
                view="theme",
                ep_status=ep_status,
                ep_theme=ep_theme,
                ep_year=ep_year_int,
                ep_lib=ep_lib,
                ep_q=ep_q,
                ep_page=int(ep_page) if ep_page.isdigit() else 1,
            )
        s.commit()
        return back(request, f"/title/{title_id}")

    @app.post("/library/episode/{episode_id}")
    def library_episode(
        request: Request,
        s: DB,
        episode_id: int,
        status: Annotated[str, Form()],
        scope: Annotated[str, Form()] = "library",
        view: Annotated[str, Form()] = "season",
        ep_status: Annotated[str, Form()] = "",
        ep_theme: Annotated[str, Form()] = "",
        ep_year: Annotated[str, Form()] = "",
        ep_lib: Annotated[str, Form()] = "",
        ep_q: Annotated[str, Form()] = "",
        ep_page: Annotated[str, Form()] = "1",
    ):
        ep = s.get(Episode, episode_id) or _404()
        actions.mark(s, ep, _status(status))
        if scope == "drawer":
            s.commit()
            if is_htmx(request):
                s.expire_all()
                return _render_episode_drawer(request, s, episode_id, mutated=True)
            return RedirectResponse(f"/episode/{episode_id}", status_code=303)
        if scope == "episode_page":
            s.commit()
            if is_htmx(request):
                return Response(status_code=200, headers={"HX-Redirect": f"/episode/{episode_id}"})
            return RedirectResponse(f"/episode/{episode_id}", status_code=303)
        if is_htmx(request):
            return _library_fragment(
                request,
                s,
                ep.season.title,
                ep.season_id,
                selected_season=ep.season.season_number,
                view=view,
                ep_status=ep_status,
                ep_theme=ep_theme,
                ep_year=int(ep_year) if ep_year.isdigit() else None,
                ep_lib=ep_lib,
                ep_q=ep_q,
                ep_page=int(ep_page) if ep_page.isdigit() else 1,
            )
        s.commit()
        return back(request)

    @app.post("/library/title/{title_id}")
    def library_title(
        request: Request,
        s: DB,
        title_id: int,
        status: Annotated[str, Form()],
        scope: Annotated[str, Form()] = "row",
    ):
        """整部标记（列表页、抽屉或详情页用）。"""
        title = _get_title(s, title_id)
        actions.mark_title(s, title, _status(status))
        s.commit()
        if is_htmx(request):
            s.expire_all()
            title = _get_title(s, title_id)
            if scope == "detail":
                return _library_fragment(request, s, title, None)
            if scope == "drawer":
                lib = library_summaries(s, [title])[title.id]
                resp = render(
                    request,
                    "_drawer.html",
                    s=s,
                    t=title,
                    lib=lib,
                    refs=_refs(s, title),
                    ratings=queries.ratings_for(s, title),
                    themes=queries.all_themes(s),
                    seasons_desc=list(reversed(title.seasons)),
                )
                resp.headers["HX-Trigger"] = "doc-drawer-mutated"
                return resp
            lib = library_summaries(s, [title])[title.id]
            return render(request, "_row_library.html", s=s, t=title, lib=lib)
        return back(request)

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return Response(status_code=204)

    return app


def _404():
    raise HTTPException(404, "找不到")


def _get_title(s: Session, title_id: int) -> Title:
    title = s.scalar(
        select(Title)
        .options(
            selectinload(Title.brand),
            selectinload(Title.channel),
            selectinload(Title.series_watch),
            selectinload(Title.youtube_video),
            selectinload(Title.themes).selectinload(TitleTheme.theme),
            selectinload(Title.seasons)
            .selectinload(Season.episodes)
            .selectinload(Episode.themes)
            .selectinload(EpisodeTheme.theme),
        )
        .where(Title.id == title_id)
    )
    if title is None:
        _404()
    return title


def _refs(s: Session, title: Title) -> dict[str, str]:
    rows = s.scalars(
        select(ExternalRef).where(
            ExternalRef.entity_type == "title", ExternalRef.entity_id == title.id
        )
    )
    links = {}
    for r in rows:
        if r.source == "tmdb":
            links["TMDB"] = f"https://www.themoviedb.org/{r.external_id}"
        elif r.source == "imdb":
            links["IMDb"] = f"https://www.imdb.com/title/{r.external_id}/"
        elif r.source == "youtube":
            links["YouTube 观看"] = f"https://www.youtube.com/watch?v={r.external_id}"
    if title.kind != "video":
        q_text = (title.title_zh or title.title_en or title.title_original or "").strip()
        if q_text:
            links["豆瓣"] = (
                f"https://search.douban.com/movie/subject_search?search_text={quote_plus(q_text)}"
            )
    return links


def _library_ctx(
    s: Session,
    title: Title,
    *,
    selected_season: int | None = None,
    open_season: int | None = None,
    view: str = "theme",
    ep_status: str = "",
    ep_theme: str = "",
    ep_year: int | None = None,
    ep_lib: str = "",
    ep_q: str = "",
    ep_page: int = 1,
    all_th: list | None = None,
) -> dict:
    lib = library_summaries(s, [title])[title.id]
    seasons = []
    for se in title.seasons:
        eps = se.episodes
        if title.per_episode:
            inc_eps = [e for e in eps if e.tracking_status == INCLUDED]
            have = sum(1 for e in inc_eps if e.library_status == "have")
            planned = sum(1 for e in inc_eps if e.library_status == "planned")
            seasons.append(
                {
                    "season": se,
                    "included": len(inc_eps),
                    "have": have,
                    "planned": planned,
                    "total": len(eps),
                }
            )
        else:
            have = sum(1 for e in eps if e.library_status == "have")
            planned = sum(1 for e in eps if e.library_status == "planned")
            seasons.append({"season": se, "have": have, "planned": planned, "total": len(eps)})

    # 选定当前激活季：优先 season 号 → open_season ID → 按集/超5季取最新季，其余取第1季
    active_season_info = None
    if seasons:
        if selected_season is not None:
            active_season_info = next(
                (x for x in seasons if x["season"].season_number == selected_season), None
            )
        if active_season_info is None and open_season is not None:
            active_season_info = next((x for x in seasons if x["season"].id == open_season), None)
        if active_season_info is None:
            active_season_info = (
                seasons[-1] if (title.per_episode or len(seasons) > 5) else seasons[0]
            )

    jf_info = queries.jellyfin_for_title(s, title)
    ctx: dict = {
        "lib": lib,
        "jf_info": jf_info,
        "seasons": seasons,
        "seasons_ordered": list(reversed(seasons))
        if (title.per_episode or len(seasons) > 5)
        else seasons,
        "active_season": active_season_info,
        "open_season": open_season,
        "view": view,
    }
    if title.per_episode:
        resolved_themes = all_th if all_th is not None else queries.all_themes(s)
        ctx.update(
            queries.episode_theme_context(
                title,
                ep_status=ep_status,
                ep_theme=ep_theme,
                ep_year=ep_year,
                ep_lib=ep_lib,
                ep_q=ep_q,
                ep_page=ep_page,
                all_themes_list=resolved_themes,
            )
        )
        ctx["ep_all_themes"] = resolved_themes
    return ctx
