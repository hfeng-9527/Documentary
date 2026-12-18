"""网页（FastAPI + Jinja2 + htmx）：作品、待下载、审核、详情、搜索、概览。

网页只读写数据库，不调外部接口。改状态的按钮用 htmx 局部刷新，不支持 htmx 时退回整页跳转。
"""

# 不用 from __future__ import annotations：FastAPI 要在运行时解析函数里定义的 DB 类型
import html
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from documentary import __version__
from documentary.core.config import Settings, check_config, load_settings
from documentary.core.db import db_status, make_engine, recent_runs
from documentary.core.models import (
    Episode,
    EpisodeTheme,
    ExternalRef,
    Run,
    Season,
    Title,
    TitleTheme,
)
from documentary.pipeline import actions
from documentary.pipeline.prescreen import EXCLUDE, INCLUDE, ORIGIN_ZH
from documentary.pipeline.states import (
    ACTOR_ZH,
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
TRACKING_FILTER_ZH = {ALL_STATUS: "全部", **TRACKING_ZH}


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


def _duration_zh(sec: int | None) -> str:
    if not sec:
        return ""
    mins = round(sec / 60)
    if mins >= 60:
        h, m = divmod(mins, 60)
        return f"{h}h {m}m" if m else f"{h}h"
    return f"{mins} 分钟"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    app = FastAPI(title="纪录片跟踪", version=__version__, docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["localtime"] = _localtime
    templates.env.filters["views_zh"] = _views_zh
    templates.env.filters["duration_zh"] = _duration_zh
    templates.env.globals.update(
        version=__version__,
        STATUS_ZH=STATUS_ZH,
        TRIGGER_ZH=TRIGGER_ZH,
        TRACKING_ZH=TRACKING_ZH,
        TRACKING_FILTER_ZH=TRACKING_FILTER_ZH,
        LIBRARY_ZH=LIBRARY_ZH,
        SUGGESTION_ZH=SUGGESTION_ZH,
        REVIEW_SUGGESTIONS=queries.REVIEW_SUGGESTIONS,
        ORIGIN_ZH=ORIGIN_ZH,
        ACTOR_ZH=ACTOR_ZH,
        KINDS=queries.KINDS,
        YEAR_PRESETS=queries.YEAR_PRESETS,
        POSTER_BASE=POSTER_BASE,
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
        if pending_badge is None and s is not None:
            pending_badge = int(
                s.scalar(select(func.count(Title.id)).where(Title.tracking_status == PENDING)) or 0
            )
        ctx["pending_badge"] = pending_badge or 0
        ctx["nav_path"] = request.url.path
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
        runs, counts, last_discover, sources = (
            [],
            {},
            None,
            {"brands": [], "series": [], "channels": []},
        )
        if dbs.up_to_date:
            runs = recent_runs(engine)
            with Session(engine) as s:
                counts = queries.counts(s)
                sources = queries.source_overview(s)
                last_discover = s.scalar(
                    select(Run).where(Run.task == "discover").order_by(Run.id.desc()).limit(1)
                )
        return render(
            request,
            "index.html",
            pending_badge=counts.get("pending", 0),
            check=check,
            db=dbs,
            runs=runs,
            settings=settings,
            counts=counts,
            sources=sources,
            last_discover=last_discover,
        )

    @app.get("/health", response_class=PlainTextResponse)
    def health():
        return "ok"

    # ---------- 审核 ----------

    @app.get("/review", response_class=HTMLResponse)
    def review(
        request: Request,
        s: DB,
        source: str = "",
        suggestion: str = "",
        q: str = "",
        page: int = 1,
    ):
        rf = ReviewFilters(source=source, suggestion=suggestion, q=q, page=page)
        rp = queries.review_page(s, page=page, source=source, suggestion=suggestion, q_text=q)
        return render(
            request,
            "review.html",
            s=s,
            pending_badge=rp.all_pending,
            rf=rf,
            review_page=rp,
            groups=rp.groups,
            total=rp.total,
            themes=queries.all_themes(s),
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
    ):
        title = _get_title(s, title_id)
        if action == "include":
            actions.include(s, title, themes=(themes or []) if edit_themes else None)
            done = "已收录"
        elif action == "exclude":
            actions.exclude(s, title, reason=reason)
            done = "已排除"
        else:
            raise HTTPException(400, "action 只能是 include 或 exclude")
        s.commit()
        if is_htmx(request):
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
    ):
        if mode not in ("all", "suggested"):
            raise HTTPException(400, "mode 只能是 all 或 suggested")
        actions.apply_group(
            s,
            int(brand_id) if brand_id else None,
            mode,
            channel_id=int(channel_id) if channel_id else None,
        )
        s.commit()
        return back(request, "/review")

    # ---------- 作品 / 待下载列表 ----------

    def _filters(
        brand: str = "",
        channel: str = "",
        theme: str = "",
        kind: str = "",
        series_only: str = "",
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
            brand=brand,
            channel=channel,
            theme=theme,
            kind=kind if kind in queries.KINDS else "",
            series_only=series_only in ("1", "true", "on"),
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
        return render(
            request,
            "titles.html",
            s=s,
            page=queries.list_titles(s, f, to_download=to_download),
            f=f,
            to_download=to_download,
            path="/to-download" if to_download else "/titles",
            brands=queries.all_brands(s),
            channels=queries.all_channels(s),
            themes=top_themes,
            sub_themes=sub_themes,
            active_parent=active_parent,
            sorts=queries.SORTS,
            library_filters=queries.LIBRARY_FILTERS,
        )

    @app.get("/titles", response_class=HTMLResponse)
    def titles(request: Request, s: DB, f: Annotated[Filters, Depends(_filters)]):
        return _list(request, s, f, to_download=False)

    @app.get("/to-download", response_class=HTMLResponse)
    def to_download(
        request: Request,
        s: DB,
        brand: str = "",
        channel: str = "",
        theme: str = "",
        kind: str = "",
        series_only: str = "",
        year_from: Annotated[str, Query()] = "",
        year_to: Annotated[str, Query()] = "",
        library: str = "",
        sort: str = "rating",
        q: str = "",
        page: int = 1,
    ):
        f = _filters(
            brand=brand,
            channel=channel,
            theme=theme,
            kind=kind,
            series_only=series_only,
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
        return render(request, "search.html", s=s, q=q, results=queries.search(s, q))

    # ---------- 详情与长青栏目主题浏览 ----------

    @app.get("/title/{title_id}", response_class=HTMLResponse)
    def detail(
        request: Request,
        s: DB,
        title_id: int,
        view: str = "theme",
        ep_theme: str = "",
        ep_year: Annotated[str, Query()] = "",
        ep_lib: str = "",
        ep_q: str = "",
        open_season: int | None = None,
    ):
        title = _get_title(s, title_id)
        eff_view = "season" if view == "season" else "theme"
        ep_year_int = int(ep_year) if ep_year.isdigit() else None
        all_th = queries.all_themes(s)
        return render(
            request,
            "detail.html",
            s=s,
            t=title,
            refs=_refs(s, title),
            ratings=queries.ratings_for(s, title),
            history=queries.history(s, title),
            themes=all_th,
            **_library_ctx(
                s,
                title,
                open_season=open_season,
                view=eff_view,
                ep_theme=ep_theme,
                ep_year=ep_year_int,
                ep_lib=ep_lib,
                ep_q=ep_q,
                all_th=all_th,
            ),
        )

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
        view: Annotated[str, Form()] = "theme",
        ep_theme: Annotated[str, Form()] = "",
        ep_year: Annotated[str, Form()] = "",
        ep_lib: Annotated[str, Form()] = "",
        ep_q: Annotated[str, Form()] = "",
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
        if is_htmx(request):
            return _library_fragment(
                request,
                s,
                ep.season.title,
                open_season=ep.season_id if view == "season" else None,
                view=view,
                ep_theme=ep_theme,
                ep_year=int(ep_year) if ep_year.isdigit() else None,
                ep_lib=ep_lib,
                ep_q=ep_q,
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
        view: str = "theme",
        ep_theme: str = "",
        ep_year: int | None = None,
        ep_lib: str = "",
        ep_q: str = "",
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
                open_season=open_season,
                view="season" if view == "season" else "theme",
                ep_theme=ep_theme,
                ep_year=ep_year,
                ep_lib=ep_lib,
                ep_q=ep_q,
                all_th=all_th,
            ),
        )

    @app.post("/library/season/{season_id}")
    def library_season(request: Request, s: DB, season_id: int, status: Annotated[str, Form()]):
        se = s.get(Season, season_id) or _404()
        actions.mark(s, se, _status(status))
        if is_htmx(request):
            return _library_fragment(request, s, se.title, None, view="season")
        s.commit()
        return back(request)

    @app.post("/library/season/{season_id}/episodes")
    def library_season_episodes(
        request: Request, s: DB, season_id: int, status: Annotated[str, Form()]
    ):
        se = s.get(Season, season_id) or _404()
        actions.mark_season_episodes(s, se, _status(status))
        if is_htmx(request):
            return _library_fragment(request, s, se.title, se.id, view="season")
        s.commit()
        return back(request)

    @app.post("/library/title/{title_id}/theme-episodes")
    def library_theme_episodes(
        request: Request,
        s: DB,
        title_id: int,
        group_key: Annotated[str, Form()],
        status: Annotated[str, Form()],
        ep_theme: Annotated[str, Form()] = "",
        ep_year: Annotated[str, Form()] = "",
        ep_lib: Annotated[str, Form()] = "",
        ep_q: Annotated[str, Form()] = "",
    ):
        title = _get_title(s, title_id)
        eff_status = _status(status)
        ep_year_int = int(ep_year) if ep_year.isdigit() else None
        ctx = queries.episode_theme_context(
            title, ep_theme=group_key, ep_year=ep_year_int, ep_lib=ep_lib, ep_q=ep_q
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
                ep_theme=ep_theme,
                ep_year=ep_year_int,
                ep_lib=ep_lib,
                ep_q=ep_q,
            )
        s.commit()
        return back(request, f"/title/{title_id}")

    @app.post("/library/episode/{episode_id}")
    def library_episode(
        request: Request,
        s: DB,
        episode_id: int,
        status: Annotated[str, Form()],
        view: Annotated[str, Form()] = "season",
        ep_theme: Annotated[str, Form()] = "",
        ep_year: Annotated[str, Form()] = "",
        ep_lib: Annotated[str, Form()] = "",
        ep_q: Annotated[str, Form()] = "",
    ):
        ep = s.get(Episode, episode_id) or _404()
        actions.mark(s, ep, _status(status))
        if is_htmx(request):
            return _library_fragment(
                request,
                s,
                ep.season.title,
                ep.season_id,
                view=view,
                ep_theme=ep_theme,
                ep_year=int(ep_year) if ep_year.isdigit() else None,
                ep_lib=ep_lib,
                ep_q=ep_q,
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
        """整部标记（列表页或视频详情页用）。"""
        title = _get_title(s, title_id)
        actions.mark_title(s, title, _status(status))
        s.commit()
        if is_htmx(request):
            s.expire_all()
            title = _get_title(s, title_id)
            if scope == "detail":
                return _library_fragment(request, s, title, None)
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
    return links


def _library_ctx(
    s: Session,
    title: Title,
    *,
    open_season: int | None = None,
    view: str = "theme",
    ep_theme: str = "",
    ep_year: int | None = None,
    ep_lib: str = "",
    ep_q: str = "",
    all_th: list | None = None,
) -> dict:
    lib = library_summaries(s, [title])[title.id]
    seasons = []
    for se in title.seasons:
        eps = se.episodes
        have = sum(1 for e in eps if e.library_status == "have")
        planned = sum(1 for e in eps if e.library_status == "planned")
        seasons.append({"season": se, "have": have, "planned": planned, "total": len(eps)})
    ctx: dict = {
        "lib": lib,
        "seasons": seasons,
        "open_season": open_season,
        "view": view,
    }
    if title.per_episode:
        ctx.update(
            queries.episode_theme_context(
                title, ep_theme=ep_theme, ep_year=ep_year, ep_lib=ep_lib, ep_q=ep_q
            )
        )
        ctx["ep_all_themes"] = all_th if all_th is not None else queries.all_themes(s)
    return ctx
