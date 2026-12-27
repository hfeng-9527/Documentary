"""v0.2.5 专项测试：0004 迁移保 FTS5、raw.db 媒体回填、方案 A 分集、频道分流与顺手审核。"""

from __future__ import annotations

import json
import sqlite3
from datetime import date

import httpx
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from tmdb_mock import FakeTmdb
from youtube_mock import FakeYoutube

from documentary import __version__
from documentary.core.config import load_catalog
from documentary.core.db import _alembic_config, make_engine, upgrade
from documentary.core.models import Episode, ExternalRef, Season, Title
from documentary.core.raw import RawStore
from documentary.pipeline.actions import set_episode_themes
from documentary.pipeline.discover import (
    discover_tmdb,
    discover_youtube,
    sync_included_episodes,
)
from documentary.pipeline.maintenance import backfill_media_from_raw
from documentary.sources.tmdb import parse_series
from documentary.web.app import create_app

HX = {"HX-Request": "true"}


def test_alembic_0003_to_0004_preserves_fts5_and_downgrades(settings):
    """确认 0004 原地加列保住 title_fts 触发器，且支持回退到 0003。"""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    cfg = _alembic_config(settings)
    command.upgrade(cfg, "0003")

    engine = make_engine(settings)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO title (kind, title_en, title_zh, producers, discovered_via, "
                    "tracking_status, screen_reasons, created_at, updated_at) "
                    "VALUES ('series', 'Blue Planet', '蓝色星球', '[]', 'brand', 'included', "
                    "'[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                )
            )
        command.upgrade(cfg, "0004")

        con = sqlite3.connect(settings.db_path)
        t_cols = {r[1] for r in con.execute("PRAGMA table_info(title)")}
        s_cols = {r[1] for r in con.execute("PRAGMA table_info(season)")}
        e_cols = {r[1] for r in con.execute("PRAGMA table_info(episode)")}
        con.close()
        assert {"backdrop_path", "zh_origin"} <= t_cols
        assert {"poster_path", "name_zh", "overview_en", "overview_zh"} <= s_cols
        assert {"still_path", "overview_zh", "zh_origin"} <= e_cols

        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO title (kind, title_en, title_zh, producers, discovered_via, "
                    "tracking_status, screen_reasons, created_at, updated_at) "
                    "VALUES ('series', 'Frozen Planet', '冰冻星球', '[]', 'brand', 'included', "
                    "'[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                )
            )
            hits = (
                conn.execute(text("SELECT rowid FROM title_fts WHERE title_fts MATCH '\"Frozen\"'"))
                .scalars()
                .all()
            )
            assert len(hits) == 1

        # 可干净降级回 0003
        command.downgrade(cfg, "0003")
        command.upgrade(cfg, "head")
    finally:
        engine.dispose()


def test_zh_translation_rescues_overview_without_name():
    """修复 TMDB 有中文简介但缺少中文译名时整条被丢弃的 Bug。"""
    payload = {
        "id": 999999,
        "name": "Engineering Marvels",
        "original_name": "Engineering Marvels",
        "original_language": "en",
        "first_air_date": "2024-01-10",
        "overview": "English overview.",
        "backdrop_path": "/bd999.jpg",
        "translations": {
            "translations": [
                {
                    "iso_3166_1": "CN",
                    "iso_639_1": "zh",
                    "data": {"name": "", "overview": "一段仅翻译了简介的中文描述。"},
                }
            ]
        },
        "seasons": [
            {
                "id": 12345,
                "season_number": 1,
                "name": "Season 1",
                "air_date": "2024-01-10",
                "episode_count": 4,
                "poster_path": "/s1.jpg",
                "overview": "Season 1 overview.",
            }
        ],
    }
    tv = parse_series(payload)
    assert tv.name_zh is None
    assert tv.overview_zh == "一段仅翻译了简介的中文描述。"
    assert tv.backdrop_path == "/bd999.jpg"
    assert tv.seasons[0].poster_path == "/s1.jpg"
    assert tv.seasons[0].overview == "Season 1 overview."


def test_backfill_media_from_raw_dry_run_apply_and_preserves_manual_zh(tmdb_settings):
    """验证从 raw.db 零请求回填横幅、季海报/简介、分集剧照与中文简介，且不覆盖人工中文编辑。"""
    upgrade(tmdb_settings)
    engine = make_engine(tmdb_settings)
    try:
        catalog = load_catalog(tmdb_settings.config_dir)
        discover_tmdb(
            engine,
            tmdb_settings,
            catalog,
            transport=FakeTmdb().transport(),
            sleep=lambda _s: None,
            today=date(2026, 12, 25),
        )
        # 在 raw.db 中补入 backdrop_path、季海报/简介、单集 still_path 与仅简介中文译文
        with RawStore(tmdb_settings.raw_db_path) as raw:
            raw_nova = raw.get("tmdb", "tv", "3562")
            raw_nova["backdrop_path"] = "/nova_bd.jpg"
            for s in raw_nova["seasons"]:
                if s["season_number"] == 37:
                    s["poster_path"] = "/nova_s37.jpg"
                    s["overview"] = "NOVA season 37 summary."
            raw.put("tmdb", "tv", "3562", raw_nova)

            raw_s37 = raw.get("tmdb", "season", "3562/37")
            raw_s37["episodes"][0]["still_path"] = "/nova_s37e01.jpg"
            raw.put("tmdb", "season", "3562/37", raw_s37)

            raw_pe2 = raw.get("tmdb", "tv", "68595")
            raw_pe2["backdrop_path"] = "/pe2_bd.jpg"
            raw_pe2["translations"]["translations"][0]["data"] = {
                "name": "",
                "overview": "救回的中文简介",
            }
            raw.put("tmdb", "tv", "68595", raw_pe2)

        with Session(engine) as s:
            pe2_id = s.scalar(
                select(ExternalRef.entity_id).where(ExternalRef.external_id == "tv/68595")
            )
            pe2 = s.get(Title, pe2_id)
            pe2.title_zh = None
            pe2.overview_zh = None
            pe2.zh_origin = None
            pe2.backdrop_path = None
            # 另一部手工锁定 zh_origin=manual，确认不被覆盖
            nova_id = s.scalar(
                select(ExternalRef.entity_id).where(ExternalRef.external_id == "tv/3562")
            )
            nova = s.get(Title, nova_id)
            nova.title_zh = "手工锁定译名"
            nova.zh_origin = "manual"
            s.commit()

        rep_dry = backfill_media_from_raw(engine, tmdb_settings.raw_db_path, dry_run=True)
        assert rep_dry.raw_exists and rep_dry.dry_run
        assert rep_dry.titles_backdrop >= 2
        assert rep_dry.titles_zh_rescued >= 1
        assert rep_dry.seasons_poster >= 1
        assert rep_dry.seasons_overview >= 1
        assert rep_dry.episodes_still >= 1

        # dry-run 未写库
        with Session(engine) as s:
            assert s.get(Title, pe2_id).backdrop_path is None

        rep_real = backfill_media_from_raw(engine, tmdb_settings.raw_db_path, dry_run=False)
        assert not rep_real.dry_run and rep_real.episodes_still >= 1
        with Session(engine) as s:
            pe2 = s.get(Title, pe2_id)
            assert pe2.backdrop_path == "/pe2_bd.jpg"
            assert pe2.overview_zh == "救回的中文简介"
            assert pe2.zh_origin == "tmdb"
            nova = s.get(Title, nova_id)
            assert nova.title_zh == "手工锁定译名" and nova.zh_origin == "manual"
            s37 = s.scalar(
                select(Season).where(Season.title_id == nova_id, Season.season_number == 37)
            )
            assert s37.poster_path == "/nova_s37.jpg"
            assert s37.overview_en == "NOVA season 37 summary."
            ep1 = s.scalar(
                select(Episode).where(Episode.season_id == s37.id, Episode.episode_number == 1)
            )
            assert ep1.still_path == "/nova_s37e01.jpg"
    finally:
        engine.dispose()


def test_scheme_a_on_demand_and_included_episode_sync(tmdb_settings):
    """方案 A：普通系列按需点击加载单季分集与剧照，且 CLI 批量命令仅拉取已收录普通系列。"""
    upgrade(tmdb_settings)
    engine = make_engine(tmdb_settings)

    def _season_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tv/68595/season/1"):
            return httpx.Response(
                200,
                json={
                    "id": 81002,
                    "season_number": 1,
                    "episodes": [
                        {
                            "id": 6859501,
                            "episode_number": 1,
                            "name": "Islands",
                            "air_date": "2016-11-06",
                            "runtime": 58,
                            "overview": "Remote islands offer sanctuary to rare wildlife.",
                            "still_path": "/pe2_e01_still.jpg",
                        },
                        {
                            "id": 6859502,
                            "episode_number": 2,
                            "name": "Mountains",
                            "air_date": "2016-11-13",
                            "runtime": 58,
                            "overview": "Life on the highest peaks on Earth.",
                            "still_path": "/pe2_e02_still.jpg",
                        },
                    ],
                },
            )
        return httpx.Response(404, json={"status_code": 34})

    try:
        discover_tmdb(
            engine,
            tmdb_settings,
            load_catalog(tmdb_settings.config_dir),
            transport=FakeTmdb().transport(),
            sleep=lambda _s: None,
            today=date(2026, 12, 25),
        )
        with Session(engine) as s:
            pe2_id = s.scalar(
                select(ExternalRef.entity_id).where(ExternalRef.external_id == "tv/68595")
            )
            pe2_s1 = s.scalar(select(Season).where(Season.title_id == pe2_id))
            assert pe2_s1.episodes == []
            pe2_s1_id = pe2_s1.id

        # 1. 待审核作品详情页不再隐藏分季，且提供按需加载按钮
        client = TestClient(
            create_app(tmdb_settings, tmdb_transport=httpx.MockTransport(_season_handler))
        )
        r_before = client.get(f"/title/{pe2_id}")
        assert r_before.status_code == 200
        assert "从 TMDB 加载分集与剧照" in r_before.text

        # 2. 点击按需加载，拉取并渲染 16:9 剧照分集卡片
        r_sync = client.post(f"/season/{pe2_s1_id}/sync-episodes", headers=HX)
        assert r_sync.status_code == 200
        assert "Islands" in r_sync.text and "/pe2_e01_still.jpg" in r_sync.text
        assert "已加载第 1 季共 2 集与剧照" in r_sync.text

        with Session(engine) as s:
            eps = list(s.scalars(select(Episode).where(Episode.season_id == pe2_s1_id)))
            assert len(eps) == 2 and eps[0].still_path == "/pe2_e01_still.jpg"

        # 3. 验证 CLI 批量命令只扫已收录普通系列（dry-run 不落库）
        with Session(engine) as s:
            t = s.get(Title, pe2_id)
            t.tracking_status = "included"
            for ep in list(s.scalars(select(Episode).where(Episode.season_id == pe2_s1_id))):
                s.delete(ep)
            s.commit()

        st_dry = sync_included_episodes(
            engine,
            tmdb_settings,
            dry_run=True,
            transport=httpx.MockTransport(_season_handler),
            sleep=lambda _s: None,
        )
        assert st_dry["titles"] == 1 and st_dry["episodes"] == 2
        with Session(engine) as s:
            assert list(s.scalars(select(Episode).where(Episode.season_id == pe2_s1_id))) == []

        st_real = sync_included_episodes(
            engine,
            tmdb_settings,
            dry_run=False,
            transport=httpx.MockTransport(_season_handler),
            sleep=lambda _s: None,
        )
        assert st_real["titles"] == 1 and st_real["episodes"] == 2
        with Session(engine) as s:
            assert len(list(s.scalars(select(Episode).where(Episode.season_id == pe2_s1_id)))) == 2
    finally:
        engine.dispose()


def test_v025_channels_evergreen_hub_dedup_drawer_and_in_context_review(tmdb_settings):
    """全面验证 v0.2.5：频道分流、长青专页、去重分页、单季切换、侧滑抽屉、首屏连审与中文编辑。"""
    upgrade(tmdb_settings)
    engine = make_engine(tmdb_settings)
    try:
        catalog = load_catalog(tmdb_settings.config_dir)
        discover_tmdb(
            engine,
            tmdb_settings,
            catalog,
            transport=FakeTmdb().transport(),
            sleep=lambda _s: None,
            today=date(2026, 12, 25),
        )
        discover_youtube(
            engine,
            tmdb_settings,
            catalog,
            transport=FakeYoutube().transport(),
            sleep=lambda _s: None,
            today=date(2026, 12, 25),
        )
        client = TestClient(create_app(tmdb_settings))

        # 1. 频道分流：默认 /titles 聚焦电视纪录片；/titles?tab=youtube 专看 YouTube
        r_tv = client.get("/titles")
        assert r_tv.status_code == 200
        assert "新星" in r_tv.text and "Why Quantum Mechanics" not in r_tv.text

        r_yt = client.get("/titles", params={"tab": "youtube"})
        assert r_yt.status_code == 200
        assert "Why Quantum Mechanics" in r_yt.text and "新星" not in r_yt.text

        # 2. 历史 /evergreen 入口重定向至统一纪录片列表（v0.3.4 取消独立长青分类）
        r_eg = client.get("/evergreen", follow_redirects=False)
        assert r_eg.status_code == 302 and r_eg.headers["location"] == "/titles?tab=tv"

        # 3. 排序修正：status=all 时 upcoming 待播空壳不霸占首屏
        r_all = client.get("/titles", params={"status": "all"})
        assert r_all.status_code == 200
        assert r_all.text.index("Why Quantum Mechanics") < r_all.text.index("Frozen Frontier")

        # 4. 侧滑预览抽屉与列表页卡片内联快审
        with Session(engine) as s:
            pe2_id = s.scalar(
                select(ExternalRef.entity_id).where(ExternalRef.external_id == "tv/68595")
            )
            crime_id = s.scalar(
                select(ExternalRef.entity_id).where(ExternalRef.external_id == "tv/900202")
            )
            nova_id = s.scalar(
                select(ExternalRef.entity_id).where(ExternalRef.external_id == "tv/3562")
            )
            # 给 NOVA 第 37 季第 1 集打 2 个主题，验证默认按主题流去重不重复显示
            nova_ep1 = s.scalar(
                select(Episode)
                .join(Season)
                .where(
                    Season.title_id == nova_id,
                    Season.season_number == 37,
                    Episode.episode_number == 1,
                )
            )
            set_episode_themes(s, nova_ep1, ["science.life", "history.world"])
            s.commit()

        r_drawer = client.get(f"/title/{pe2_id}/drawer")
        assert r_drawer.status_code == 200
        assert "顺手审核" in r_drawer.text and "打开完整详情页" in r_drawer.text

        # 确保 [hidden] 强制隐藏抽屉且 style.css 带版本号防缓存
        r_css = client.get("/static/style.css")
        assert r_css.status_code == 200 and "[hidden] { display: none !important; }" in r_css.text
        assert f"style.css?v={__version__}" in r_tv.text

        # 5. 详情页首屏顺手审核 + 原地解锁片源 + 连审下一部
        r_detail = client.get(f"/title/{pe2_id}", params={"r_source": "brand:UK-2"})
        assert r_detail.status_code == 200
        assert "顺手审核" in r_detail.text and "收录并看下一部" in r_detail.text

        # 原地收录：返回 _detail_workspace.html 且立即出现片源标记按钮
        r_inc = client.post(
            f"/title/{pe2_id}/quick-review",
            data={"action": "include"},
            headers=HX,
        )
        assert r_inc.status_code == 200
        assert "已收录" in r_inc.text and "整部片源" in r_inc.text

        # 连审排除并跳下一部
        r_next = client.post(
            f"/title/{crime_id}/quick-review",
            data={
                "action": "exclude",
                "reason": "真人秀/杂片",
                "go_next": "1",
                "r_source": "brand:US-5",
            },
            headers=HX,
        )
        assert r_next.status_code == 200
        assert "HX-Redirect" in r_next.headers
        assert r_next.headers["HX-Redirect"].startswith("/title/")

        # 6. 详情页人工编辑中文并锁定 zh_origin=manual
        r_zh = client.post(
            f"/title/{pe2_id}/zh",
            data={"title_zh": "地球脉动 2（人工）", "overview_zh": "手工精炼中文简介。"},
            follow_redirects=False,
        )
        assert r_zh.status_code == 303
        with Session(engine) as s:
            pe2 = s.get(Title, pe2_id)
            assert pe2.title_zh == "地球脉动 2（人工）"
            assert pe2.overview_zh == "手工精炼中文简介。"
            assert pe2.zh_origin == "manual"

        # 7. 长青栏目默认全部主题流去重（双标签单集只渲染 1 次），按季视图支持单季切换面板
        r_nova = client.get(f"/title/{nova_id}")
        assert r_nova.text.count("Darwin&#39;s Darkest Hour") == 1
        r_nova_s37 = client.get(
            f"/title/{nova_id}/library-panel", params={"view": "season", "season": 37}
        )
        assert r_nova_s37.status_code == 200
        assert "Darwin&#39;s Darkest Hour" in r_nova_s37.text
        assert "整季标记" in r_nova_s37.text

        # 8. 审核页新增：主题/年份/评分排序 + 只排建议排除
        r_rev = client.get("/review", params={"sort": "rating", "theme": "nature"})
        assert r_rev.status_code == 200
        with Session(engine) as s:
            us5_id = s.get(Title, crime_id).brand_id
        r_excl_only = client.post(
            "/review-group",
            data={"brand_id": str(us5_id), "mode": "exclude_suggested"},
            follow_redirects=False,
        )
        assert r_excl_only.status_code == 303
        with Session(engine) as s:
            # 900201（建议收录）仍保持 pending，900203（非中英原产建议排除）被排除
            t_inc = s.get(
                Title,
                s.scalar(
                    select(ExternalRef.entity_id).where(ExternalRef.external_id == "tv/900201")
                ),
            )
            t_exc = s.get(
                Title,
                s.scalar(
                    select(ExternalRef.entity_id).where(ExternalRef.external_id == "tv/900203")
                ),
            )
            assert t_inc.tracking_status == "pending"
            assert t_exc.tracking_status == "excluded"

        # 9. 卡片内联快审接口（scope=card）
        r_card = client.post(
            f"/review/{t_inc.id}",
            data={"action": "include", "scope": "card"},
            headers=HX,
        )
        assert r_card.status_code == 200 and 'id="card-act-' in r_card.text
        assert json.dumps(t_inc.id) in r_card.text
    finally:
        engine.dispose()
