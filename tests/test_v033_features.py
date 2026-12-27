"""v0.3.3 专项测试：IMDb 离线评分与加权排序、半残季识别、includes 回补、抽屉同步与搜索升级。"""

from __future__ import annotations

import gzip
from datetime import date

import httpx
from fastapi.testclient import TestClient
from jellyfin_mock import JF_KEY, JF_URL, FakeJellyfin
from sqlalchemy import select
from sqlalchemy.orm import Session
from tmdb_mock import FakeTmdb
from typer.testing import CliRunner

from documentary.cli import app as cli_app
from documentary.core.config import load_catalog
from documentary.core.db import make_engine, upgrade
from documentary.core.models import (
    Brand,
    Episode,
    ExternalRef,
    Rating,
    Season,
    SourceCheckpoint,
    Title,
)
from documentary.pipeline.discover import discover_tmdb, sync_includes
from documentary.pipeline.imdb import sync_imdb_ratings
from documentary.pipeline.jellyfin import sync_jellyfin
from documentary.pipeline.states import (
    HAVE,
    INCLUDED,
    MISSING,
    PENDING,
    library_summaries,
    set_library,
)
from documentary.web.app import create_app

HX = {"HX-Request": "true"}


def test_imdb_sync_gzip_stream_and_bayesian_sort(settings, tmp_path, monkeypatch):
    """验证 IMDb 流式解析（gzip/纯文本/HTTP）、幂等更新，以及贝叶斯加权排序抑制 1 票 10 分。"""
    upgrade(settings)
    engine = make_engine(settings)
    try:
        with Session(engine) as s:
            t_classic = Title(
                kind="series",
                title_en="Classic Masterpiece",
                title_zh="高口碑神作",
                year=2017,
                discovered_via="brand",
                tracking_status=PENDING,
            )
            t_one_vote = Title(
                kind="series",
                title_en="Obscure One Vote",
                title_zh="冷门一票满分片",
                year=2025,
                discovered_via="brand",
                tracking_status=PENDING,
            )
            s.add_all([t_classic, t_one_vote])
            s.flush()
            s.add_all(
                [
                    ExternalRef(
                        entity_type="title",
                        entity_id=t_classic.id,
                        source="imdb",
                        external_id="tt7770001",
                    ),
                    ExternalRef(
                        entity_type="title",
                        entity_id=t_one_vote.id,
                        source="imdb",
                        external_id="tt7770002",
                    ),
                    Rating(
                        entity_type="title",
                        entity_id=t_one_vote.id,
                        source="tmdb",
                        score=10.0,
                        votes=1,
                    ),
                    Rating(
                        entity_type="title",
                        entity_id=t_classic.id,
                        source="tmdb",
                        score=8.5,
                        votes=400,
                    ),
                ]
            )
            s.commit()
            cid, oid = t_classic.id, t_one_vote.id

        tsv = (
            b"tconst\taverageRating\tnumVotes\n"
            b"tt7770001\t9.1\t42000\n"
            b"tt9999999\t8.8\t1000\n"
            b"badline\n"
        )
        gz_path = tmp_path / "title.ratings.tsv.gz"
        gz_path.write_bytes(gzip.compress(tsv))

        # 1. dry-run 不落库
        r_dry = sync_imdb_ratings(engine, settings, dry_run=True, from_file=gz_path)
        assert r_dry.matched == 1 and r_dry.created == 1 and r_dry.unmatched == 1
        with Session(engine) as s:
            assert s.scalar(select(Rating).where(Rating.source == "imdb")) is None

        # 2. HTTP 流式下载（MockTransport 返回 gzip）
        transport = httpx.MockTransport(
            lambda _req: httpx.Response(200, content=gzip.compress(tsv))
        )
        r_http = sync_imdb_ratings(engine, settings, transport=transport)
        assert r_http.matched == 1 and r_http.created == 1

        # 3. 二次幂等复跑不重复插行
        r_again = sync_imdb_ratings(engine, settings, from_file=gz_path)
        assert r_again.unchanged == 1 and r_again.created == 0 and r_again.updated == 0

        # 4. CLI 命令测试
        monkeypatch.setattr("documentary.cli.load_settings", lambda: settings)
        cli_res = CliRunner().invoke(cli_app, ["sync-imdb", "--from-file", str(gz_path)])
        assert cli_res.exit_code == 0 and "IMDb 评分同步完成" in cli_res.stdout

        # 5. 网页高分排序：4.2 万票 IMDb 9.1 排在 1 票 TMDB 10.0 前面，且外链含豆瓣
        client = TestClient(create_app(settings))
        r_list = client.get("/titles", params={"tab": "tv", "status": "pending", "sort": "rating"})
        assert r_list.status_code == 200
        assert r_list.text.index("高口碑神作") < r_list.text.index("冷门一票满分片")
        assert "IMDb 9.1" in r_list.text and "4.2万" in r_list.text

        r_det = client.get(f"/title/{cid}")
        assert r_det.status_code == 200
        assert "search.douban.com/movie/subject_search" in r_det.text
        assert "IMDb 9.1" in r_det.text
        # 冷门片未命中 IMDb，依然展示 TMDB 兜底
        assert client.get(f"/title/{oid}").status_code == 200
    finally:
        engine.dispose()


def test_partial_season_not_marked_have_and_reverts_jellyfin_owned(settings):
    """验证普通剧某季仅入库 3/6 集时不标整季已入库，保留在待下载并显示部分入库提示。"""
    jf_s = settings.model_copy(update={"jellyfin_url": JF_URL, "jellyfin_api_key": JF_KEY})
    upgrade(jf_s)
    engine = make_engine(jf_s)
    try:
        with Session(engine) as s:
            t = Title(
                kind="series",
                title_en="Secret Genius",
                title_zh="现代生活的秘密天才",
                year=2022,
                discovered_via="brand",
                tracking_status=INCLUDED,
            )
            se1 = Season(
                season_number=1,
                episode_count=6,
                air_date=date(2022, 11, 10),
                library_status=MISSING,
            )
            se2 = Season(
                season_number=2,
                episode_count=2,
                air_date=date(2023, 11, 10),
                library_status=MISSING,
            )
            for i in range(1, 7):
                se1.episodes.append(Episode(episode_number=i, name_en=f"Ep {i}"))
            for i in range(1, 3):
                se2.episodes.append(Episode(episode_number=i, name_en=f"S2 Ep {i}"))
            t.seasons.extend([se1, se2])
            s.add(t)
            s.flush()
            s.add(
                ExternalRef(
                    entity_type="title", entity_id=t.id, source="tmdb", external_id="tv/55555"
                )
            )
            # 模拟 v0.3.2 曾由 jellyfin 误把 S01 标成了 have
            set_library(s, se1, HAVE, actor="jellyfin", reason="旧版同步")
            s.commit()
            tid, se1_id, se2_id = t.id, se1.id, se2.id

        # Jellyfin 实际 S01 只有 3 集（缺 3 集），S02 满 2 集
        jf_items = [
            {
                "Id": "jf-sg",
                "Type": "Series",
                "Name": "现代生活的秘密天才",
                "ProviderIds": {"Tmdb": "55555"},
            },
            {
                "Id": "jf-sg-s1",
                "Type": "Season",
                "Name": "第 1 季",
                "SeriesId": "jf-sg",
                "IndexNumber": 1,
            },
            {
                "Id": "jf-sg-s2",
                "Type": "Season",
                "Name": "第 2 季",
                "SeriesId": "jf-sg",
                "IndexNumber": 2,
            },
            {
                "Id": "jf-sg-1-1",
                "Type": "Episode",
                "Name": "银行卡 (Bank Card)",
                "SeriesId": "jf-sg",
                "ParentIndexNumber": 1,
                "IndexNumber": 1,
            },
            {
                "Id": "jf-sg-1-2",
                "Type": "Episode",
                "Name": "护照 (Passport)",
                "SeriesId": "jf-sg",
                "ParentIndexNumber": 1,
                "IndexNumber": 2,
            },
            {
                "Id": "jf-sg-1-3",
                "Type": "Episode",
                "Name": "手机",
                "SeriesId": "jf-sg",
                "ParentIndexNumber": 1,
                "IndexNumber": 3,
            },
            {
                "Id": "jf-sg-2-1",
                "Type": "Episode",
                "Name": "S2第一集",
                "SeriesId": "jf-sg",
                "ParentIndexNumber": 2,
                "IndexNumber": 1,
            },
            {
                "Id": "jf-sg-2-2",
                "Type": "Episode",
                "Name": "S2第二集",
                "SeriesId": "jf-sg",
                "ParentIndexNumber": 2,
                "IndexNumber": 2,
            },
        ]

        res = sync_jellyfin(engine, jf_s, transport=FakeJellyfin(items=jf_items))
        assert res.partial_seasons == 1
        assert res.library_reverted_missing == 1  # 旧版 jellyfin 误标自动回退

        with Session(engine) as s:
            assert s.get(Season, se1_id).library_status == MISSING
            assert s.get(Season, se2_id).library_status == HAVE
            t_obj = s.get(Title, tid)
            lib = library_summaries(s, [t_obj])[tid]
            assert lib.status == "partial"
            assert "S01 仅 3/6 集" in lib.text

        # 验证待下载页包含该剧且详情页显示“部分入库 3/6 集”，同时测试中英不叠写
        with Session(engine) as s:
            s.scalar(
                select(Episode).where(Episode.season_id == se1_id, Episode.episode_number == 1)
            ).name_en = "Bank Card"
            s.commit()

        client = TestClient(create_app(jf_s))
        r_dl = client.get("/to-download")
        assert "现代生活的秘密天才" in r_dl.text and "S01 仅 3/6 集" in r_dl.text

        r_det = client.get(f"/title/{tid}")
        assert "Jellyfin 部分入库 3/6 集" in r_det.text
        assert (
            '<span class="en-sub">Bank Card</span>' not in r_det.text
        )  # 避免 银行卡 (Bank Card) Bank Card

        # 若人工手动将 S01 标为已入库，再次同步 Jellyfin 绝不回退
        with Session(engine) as s:
            set_library(s, s.get(Season, se1_id), HAVE, actor="manual", reason="人工确认")
            s.commit()
        res2 = sync_jellyfin(engine, jf_s, transport=FakeJellyfin(items=jf_items))
        assert res2.library_reverted_missing == 0
        with Session(engine) as s:
            assert s.get(Season, se1_id).library_status == HAVE
    finally:
        engine.dispose()


def test_sync_includes_and_full_brand_discover(tmdb_settings):
    """验证 includes.yaml 经典导入（剧集+长片）幂等性与 --full 忽略检查点回扫。"""
    upgrade(tmdb_settings)
    engine = make_engine(tmdb_settings)
    fake = FakeTmdb()
    try:
        catalog = load_catalog(tmdb_settings.config_dir)
        # 仅保留有本地 fixture 的两条 classic（tv/1044 + movie/10946）
        catalog.includes = [inc for inc in catalog.includes if inc.tmdb_id in (1044, 10946)]
        assert len(catalog.includes) == 2

        r_dry = sync_includes(
            engine,
            tmdb_settings,
            catalog,
            dry_run=True,
            transport=fake.transport(),
            sleep=lambda _s: None,
        )
        assert len(r_dry.targets[0].new) == 2
        with Session(engine) as s:
            assert s.scalar(select(Title)) is None

        r_real = sync_includes(
            engine,
            tmdb_settings,
            catalog,
            dry_run=False,
            transport=fake.transport(),
            sleep=lambda _s: None,
        )
        assert len(r_real.targets[0].new) == 2
        with Session(engine) as s:
            titles = list(s.scalars(select(Title)))
            assert len(titles) == 2
            assert all(t.tracking_status == INCLUDED for t in titles)
            assert {t.kind for t in titles} == {"series", "film"}
            assert all(t.discovered_via == "manual_include" for t in titles)

        # 二次运行幂等跳过
        r_again = sync_includes(
            engine,
            tmdb_settings,
            catalog,
            dry_run=False,
            transport=fake.transport(),
            sleep=lambda _s: None,
        )
        assert len(r_again.targets[0].new) == 0 and r_again.targets[0].known == 2

        # --full 强制忽略检查点，从 2010-01-01 重新扫 UK-1
        r1 = discover_tmdb(
            engine,
            tmdb_settings,
            catalog,
            brand="UK-1",
            transport=fake.transport(),
            sleep=lambda _s: None,
            today=date(2026, 12, 26),
        )
        assert r1.targets[0].since == date(2010, 1, 1)
        r_inc = discover_tmdb(
            engine,
            tmdb_settings,
            catalog,
            brand="UK-1",
            transport=fake.transport(),
            sleep=lambda _s: None,
            today=date(2026, 12, 26),
        )
        assert r_inc.targets[0].since > date(2020, 1, 1)
        r_full = discover_tmdb(
            engine,
            tmdb_settings,
            catalog,
            brand="UK-1",
            full=True,
            transport=fake.transport(),
            sleep=lambda _s: None,
            today=date(2026, 12, 26),
        )
        assert r_full.targets[0].since == date(2010, 1, 1)
        with Session(engine) as s:
            assert (
                s.scalar(select(SourceCheckpoint).where(SourceCheckpoint.scope_key == "brand:UK-1"))
                is not None
            )
    finally:
        engine.dispose()


def test_ux_polish_scoped_review_search_episodes_drawer_trigger_and_matched_groups(tmdb_settings):
    """验证审核筛选作用域、单集全局搜索、抽屉刷新事件、长青专页过滤、长片/跨品牌入口与已匹配分组。"""
    jf_s = tmdb_settings.model_copy(update={"jellyfin_url": JF_URL, "jellyfin_api_key": JF_KEY})
    upgrade(jf_s)
    engine = make_engine(jf_s)
    try:
        catalog = load_catalog(jf_s.config_dir)
        discover_tmdb(
            engine,
            jf_s,
            catalog,
            transport=FakeTmdb().transport(),
            sleep=lambda _s: None,
            today=date(2026, 12, 26),
        )
        with Session(engine) as s:
            # 加一部跨品牌长片与跨品牌剧集
            film = Title(
                kind="film",
                title_en="Apollo 11",
                title_zh="阿波罗11号",
                year=2019,
                discovered_via="jellyfin",
                tracking_status=INCLUDED,
                library_status=HAVE,
            )
            cross = Title(
                kind="series",
                title_en="Life on Our Planet",
                title_zh="我们星球上的生命",
                year=2023,
                discovered_via="jellyfin",
                tracking_status=INCLUDED,
            )
            cross.seasons.append(Season(season_number=1, episode_count=8, library_status=HAVE))
            s.add_all([film, cross])
            s.commit()

        client = TestClient(create_app(jf_s))

        # 1. /evergreen 重定向至统一电视纪录片列表（v0.3.4 取消独立长青分类）
        r_eg = client.get("/evergreen", follow_redirects=False)
        assert r_eg.status_code == 302 and r_eg.headers["location"] == "/titles?tab=tv"

        # 2. 长片与跨品牌入口、标题及首页已收录跳转
        r_idx = client.get("/")
        assert 'href="/titles?tab=all"' in r_idx.text
        assert "纪录长片" in r_idx.text and "跨品牌剧集" in r_idx.text

        r_film = client.get("/titles", params={"tab": "tv", "kind": "film"})
        assert "纪录长片" in r_film.text and "阿波罗11号" in r_film.text
        r_cross = client.get("/titles", params={"tab": "tv", "brand": "none"})
        assert (
            "跨品牌纪录剧集" in r_cross.text
            and "我们星球上的生命" in r_cross.text
            and "新星" in r_cross.text
        )

        # 3. 待下载天然排除未收录单集的按集系列（无需排除长青补丁），且保留复制搜片词按钮
        r_dl = client.get("/to-download")
        assert r_dl.status_code == 200
        assert "新星" not in r_dl.text and "复制搜片词" in r_dl.text

        # 4. 年份筛选对多季系列匹配其活跃季年份（NOVA 1974 年开播但有 2025 季）
        r_yr = client.get("/titles", params={"tab": "tv", "year_from": "2024", "year_to": "2026"})
        assert "新星" in r_yr.text

        # 5. 审核页按当前筛选作用域批量操作（不误伤未命中筛选的同品牌作品）
        with Session(engine) as s:
            us5 = s.scalar(select(Brand).where(Brand.code == "US-5"))
            us5_id = us5.id
            before_pending = len(
                list(
                    s.scalars(
                        select(Title).where(
                            Title.brand_id == us5_id, Title.tracking_status == PENDING
                        )
                    )
                )
            )
            assert before_pending == 5
        r_scoped = client.post(
            "/review-group",
            data={"brand_id": str(us5_id), "mode": "all", "q": "Our Planet"},
            follow_redirects=False,
        )
        assert r_scoped.status_code == 303
        with Session(engine) as s:
            after_pending = len(
                list(
                    s.scalars(
                        select(Title).where(
                            Title.brand_id == us5_id, Title.tracking_status == PENDING
                        )
                    )
                )
            )
            # 仅收录了匹配 "Our Planet" 的 1 部，其余 4 部原封不动
            assert after_pending == 4

        # 6. 全局搜索同时搜单集，并可弹出单集抽屉
        r_search = client.get("/search", params={"q": "Darwin"})
        assert r_search.status_code == 200
        assert "匹配单集" in r_search.text and "Darwin&#39;s Darkest Hour" in r_search.text

        # 7. 抽屉内操作返回 HX-Trigger: doc-drawer-mutated，且单集独立页编辑表单默认折叠
        with Session(engine) as s:
            ep = s.scalar(select(Episode).limit(1))
            t_first = s.scalar(select(Title).where(Title.tracking_status == PENDING).limit(1))
            ep_id, t_id = ep.id, t_first.id

        r_dr_t = client.get(f"/title/{t_id}/drawer", headers=HX)
        assert 'data-drawer-title="作品快速预览"' in r_dr_t.text
        r_dr_act = client.post(
            f"/title/{t_id}/quick-review",
            data={"action": "include", "scope": "drawer"},
            headers=HX,
        )
        assert r_dr_act.headers.get("HX-Trigger") == "doc-drawer-mutated"

        r_dr_ep = client.get(f"/episode/{ep_id}/drawer", headers=HX)
        assert 'data-drawer-title="单集详情"' in r_dr_ep.text
        r_ep_pg = client.get(f"/episode/{ep_id}")
        assert '<details class="inline-tool" open>' not in r_ep_pg.text

        # 8. Jellyfin 已匹配分组与搜索分页
        sync_jellyfin(engine, jf_s, transport=FakeJellyfin())
        r_matched = client.get("/jellyfin/unmatched", params={"show": "matched"})
        assert r_matched.status_code == 200
        assert "jf-group-card" in r_matched.text and "查看已对齐明细" in r_matched.text
        r_matched_q = client.get("/jellyfin/unmatched", params={"show": "matched", "q": "NOVA"})
        assert r_matched_q.status_code == 200 and "新星" in r_matched_q.text
    finally:
        engine.dispose()
