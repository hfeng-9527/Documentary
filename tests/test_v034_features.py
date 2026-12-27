"""v0.3.4 专项测试：0006 迁移与存量回填、去长青独立分类、单集精选收录、主题聚合与 UI 修复。"""

from __future__ import annotations

import sqlite3
from datetime import date

from alembic import command
from fastapi.testclient import TestClient
from jellyfin_mock import JF_KEY, JF_URL, FakeJellyfin
from sqlalchemy import select
from sqlalchemy.orm import Session
from tmdb_mock import FakeTmdb

from documentary.core.config import load_catalog
from documentary.core.db import _alembic_config, make_engine, upgrade
from documentary.core.models import (
    Episode,
    ExternalRef,
    Season,
    SeriesWatch,
    StatusEvent,
    Title,
)
from documentary.pipeline.discover import discover_tmdb
from documentary.pipeline.jellyfin import sync_jellyfin
from documentary.pipeline.states import EXCLUDED, HAVE, INCLUDED, MISSING, PENDING, PLANNED
from documentary.web.app import create_app

HX = {"HX-Request": "true"}


def test_migration_0006_roundtrip_backfill_and_fts_triggers(settings):
    """验证 0006 迁移往返、存量 per_episode 单集回填及 title_fts 触发器存活。"""
    cfg = _alembic_config(settings)
    command.upgrade(cfg, "0005")

    con = sqlite3.connect(settings.db_path)
    try:
        con.execute(
            "INSERT INTO series_watch "
            "(id, key, name, tmdb_tv_id, themes, per_episode, since_year, enabled) "
            "VALUES (1, 'nova', 'NOVA', 3562, '[\"science\"]', 1, 2010, 1)"
        )
        con.execute(
            "INSERT INTO title "
            "(id, kind, title_en, title_zh, discovered_via, tracking_status, producers, "
            "screen_reasons, series_watch_id, created_at, updated_at) "
            "VALUES (1, 'series', 'NOVA', '新星', 'series_watch', 'included', '[]', '[]', "
            "1, '2026-01-01', '2026-01-01')"
        )
        con.execute(
            "INSERT INTO title "
            "(id, kind, title_en, title_zh, discovered_via, tracking_status, producers, "
            "screen_reasons, series_watch_id, created_at, updated_at) "
            "VALUES (2, 'series', 'Planet Earth', '地球脉动', 'brand', 'included', '[]', '[]', "
            "NULL, '2026-01-01', '2026-01-01')"
        )
        con.execute("INSERT INTO season (id, title_id, season_number) VALUES (1, 1, 52)")
        con.execute(
            "INSERT INTO season (id, title_id, season_number, library_status) "
            "VALUES (2, 2, 1, 'missing')"
        )
        con.execute(
            "INSERT INTO episode (id, season_id, episode_number, name_en, library_status) "
            "VALUES (1, 1, 1, 'Ep Have', 'have'), (2, 1, 2, 'Ep Planned', 'planned'), "
            "(3, 1, 3, 'Ep Missing', 'missing'), (4, 2, 1, 'Regular Ep', NULL)"
        )
        con.commit()
    finally:
        con.close()

    # 升级到 0006
    status, _backup = upgrade(settings)
    assert status.up_to_date and status.current == "0006"

    con = sqlite3.connect(settings.db_path)
    try:
        rows = dict(con.execute("SELECT id, tracking_status FROM episode").fetchall())
        assert rows == {1: "included", 2: "included", 3: "pending", 4: None}

        # 确认 title_fts 触发器完好无损
        triggers = {
            r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
        }
        assert {"title_fts_ai", "title_fts_ad", "title_fts_au"} <= triggers
        con.execute("UPDATE title SET title_zh = '新星科普' WHERE id = 1")
        con.commit()
        fts_hits = [
            r[0]
            for r in con.execute("SELECT rowid FROM title_fts WHERE title_fts MATCH '\"新星科普\"'")
        ]
        assert 1 in fts_hits
    finally:
        con.close()

    # 降级再升级往返
    command.downgrade(cfg, "0005")
    con = sqlite3.connect(settings.db_path)
    cols_0005 = {r[1] for r in con.execute("PRAGMA table_info(episode)")}
    con.close()
    assert "tracking_status" not in cols_0005

    command.upgrade(cfg, "0006")
    con = sqlite3.connect(settings.db_path)
    cols_0006 = {r[1] for r in con.execute("PRAGMA table_info(episode)")}
    con.close()
    assert "tracking_status" in cols_0006


def test_per_episode_tracking_lifecycle_and_to_download_semantics(tmdb_settings):
    """验证按集系列单集待审→收录→排除完整流转、标片源自动收录、批量操作与待下载精准过滤。"""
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
            today=date(2026, 12, 26),
        )
        with Session(engine) as s:
            nova_id = s.scalar(
                select(ExternalRef.entity_id).where(ExternalRef.external_id == "tv/3562")
            )
            eps = list(
                s.scalars(
                    select(Episode)
                    .join(Season)
                    .where(Season.title_id == nova_id)
                    .order_by(Season.season_number, Episode.episode_number)
                )
            )
            assert len(eps) >= 3
            assert all(e.tracking_status == PENDING for e in eps)
            ep1_id, ep2_id, ep3_id = eps[0].id, eps[1].id, eps[2].id

        client = TestClient(create_app(tmdb_settings))

        # 1. 未收录任何单集时，NOVA 不污染 /to-download；按集剧卡片显示「去挑单集」而非「整部标记」
        r_dl0 = client.get("/to-download")
        assert r_dl0.status_code == 200
        assert "新星" not in r_dl0.text
        assert "排除长青" not in r_dl0.text

        r_cross = client.get("/titles", params={"tab": "tv", "brand": "none"})
        assert (
            "新星" in r_cross.text and "去挑单集" in r_cross.text and "整部标记" not in r_cross.text
        )

        # 2. 详情页默认落在「待审核」单集标签（0 已选时）
        r_det0 = client.get(f"/title/{nova_id}")
        assert r_det0.status_code == 200
        assert "已收录" in r_det0.text and "待审核" in r_det0.text and "✓ 收录" in r_det0.text

        # 3. 收录第 1 集 → NOVA 立即进入 /to-download
        r_inc1 = client.post(
            f"/episode/{ep1_id}/tracking",
            data={"action": "include", "view": "theme", "ep_status": "pending"},
            headers=HX,
        )
        assert r_inc1.status_code == 200
        assert "已选 1 集未入库" in r_inc1.text

        r_dl1 = client.get("/to-download")
        assert "新星" in r_dl1.text and "查看待下精选集" in r_dl1.text

        # 4. 第 1 集标已入库 → 已选单集全入库，NOVA 自动退出 /to-download
        r_have1 = client.post(
            f"/library/episode/{ep1_id}",
            data={"status": "have", "view": "theme", "ep_status": "included"},
            headers=HX,
        )
        assert r_have1.status_code == 200 and "已选 1 集均已入库" in r_have1.text
        assert "新星" not in client.get("/to-download").text

        # 5. 对待审第 2 集直接标 planned → 自动升为 included；再排除 → 清 planned 回 missing
        client.post(f"/library/episode/{ep2_id}", data={"status": "planned"}, headers=HX)
        with Session(engine) as s:
            ep2 = s.get(Episode, ep2_id)
            assert ep2.tracking_status == INCLUDED and ep2.library_status == PLANNED

        client.post(
            f"/episode/{ep2_id}/tracking",
            data={"action": "exclude", "reason": "不感兴趣"},
            headers=HX,
        )
        with Session(engine) as s:
            ep2 = s.get(Episode, ep2_id)
            assert ep2.tracking_status == EXCLUDED and ep2.library_status == MISSING

        # 6. 单集抽屉操作返回 HX-Trigger: doc-drawer-mutated，独立页历史表同时记录收录与片源
        r_dr = client.post(
            f"/episode/{ep3_id}/tracking",
            data={"action": "include", "scope": "drawer"},
            headers=HX,
        )
        assert r_dr.status_code == 200
        assert r_dr.headers.get("HX-Trigger") == "doc-drawer-mutated"
        assert "已收录" in r_dr.text

        r_ep_pg = client.get(f"/episode/{ep2_id}")
        assert r_ep_pg.status_code == 200
        assert "状态变更历史" in r_ep_pg.text and "收录" in r_ep_pg.text and "片源" in r_ep_pg.text

        # 7. 按主题批量收录剩余待审单集
        r_batch = client.post(
            f"/title/{nova_id}/episode-tracking-batch",
            data={"group_key": "science", "action": "include", "ep_status": "pending"},
            headers=HX,
        )
        assert r_batch.status_code == 200
        with Session(engine) as s:
            evs = list(
                s.scalars(
                    select(StatusEvent).where(
                        StatusEvent.entity_type == "episode", StatusEvent.field == "tracking"
                    )
                )
            )
            assert len(evs) >= 3
    finally:
        engine.dispose()


def test_jellyfin_sync_auto_includes_matched_episodes(settings):
    """验证 Jellyfin 同步命中的按集系列单集自动转 included，且幂等复跑不重复写事件。"""
    jf_s = settings.model_copy(update={"jellyfin_url": JF_URL, "jellyfin_api_key": JF_KEY})
    upgrade(jf_s)
    engine = make_engine(jf_s)
    try:
        with Session(engine) as s:
            sw = SeriesWatch(
                key="nova", name="NOVA", tmdb_tv_id=3562, per_episode=True, since_year=2010
            )
            s.add(sw)
            s.flush()
            t = Title(
                kind="series",
                title_en="NOVA",
                title_zh="新星",
                year=1974,
                series_watch_id=sw.id,
                discovered_via="series_watch",
                tracking_status=INCLUDED,
            )
            se = Season(season_number=52, air_date=date(2025, 1, 15))
            ep1 = Episode(
                episode_number=1,
                name_en="Europa Clipper",
                tracking_status=PENDING,
                library_status=MISSING,
            )
            ep2 = Episode(
                episode_number=2,
                name_en="Quantum World",
                tracking_status=PENDING,
                library_status=MISSING,
            )
            ep3 = Episode(
                episode_number=3,
                name_en="Unwatched Episode",
                tracking_status=PENDING,
                library_status=MISSING,
            )
            se.episodes.extend([ep1, ep2, ep3])
            t.seasons.append(se)
            s.add(t)
            s.flush()
            s.add(
                ExternalRef(
                    entity_type="title", entity_id=t.id, source="tmdb", external_id="tv/3562"
                )
            )
            s.commit()
            ep1_id, ep2_id, ep3_id = ep1.id, ep2.id, ep3.id

        res1 = sync_jellyfin(engine, jf_s, transport=FakeJellyfin())
        assert res1.promoted_episodes == 2
        with Session(engine) as s:
            assert s.get(Episode, ep1_id).tracking_status == INCLUDED
            assert s.get(Episode, ep1_id).library_status == HAVE
            assert s.get(Episode, ep2_id).tracking_status == INCLUDED
            assert s.get(Episode, ep2_id).library_status == HAVE
            assert s.get(Episode, ep3_id).tracking_status == PENDING
            assert s.get(Episode, ep3_id).library_status == MISSING

        # 全部已选集均已入库，不进 /to-download
        client = TestClient(create_app(jf_s))
        assert "新星" not in client.get("/to-download").text

        # 二次复跑完全幂等
        res2 = sync_jellyfin(engine, jf_s, transport=FakeJellyfin())
        assert res2.promoted_episodes == 0 and res2.library_marked_have == 0
    finally:
        engine.dispose()


def test_unified_nav_sources_theme_episodes_review_strip_and_css_fixes(tmdb_settings):
    """验证顶栏无长青入口、首页 2 列 8 卡、真实品牌、主题单集聚合、审核条与 CSS 修复。"""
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
            today=date(2026, 12, 26),
        )
        client = TestClient(create_app(tmdb_settings))

        # 1. 顶栏无长青栏目，/evergreen 302 重定向
        r_idx = client.get("/")
        assert r_idx.status_code == 200
        assert 'href="/evergreen"' not in r_idx.text
        assert "长青栏目" not in r_idx.text
        assert "重点长青栏目" not in r_idx.text
        assert "Jellyfin 对齐 →" in r_idx.text

        r_eg = client.get("/evergreen", follow_redirects=False)
        assert r_eg.status_code == 302 and r_eg.headers["location"] == "/titles?tab=tv"

        # 2. 来源筛选条无「长青栏目」，含「按集精选」且无重复频道行/重复搜索框
        r_tv = client.get("/titles")
        assert "长青栏目" not in r_tv.text and "重点栏目" not in r_tv.text
        assert "按集精选" in r_tv.text and "chip-all" in r_tv.text
        assert "页内搜片名或简介" not in r_tv.text and "电视/长片" not in r_tv.text
        r_bbc = client.get("/titles", params={"tab": "tv", "brand": "UK-1"})
        assert "地平线" in r_bbc.text and "工厂大揭秘" in r_bbc.text
        assert "筛选 · 1 ▼" in r_bbc.text
        r_cross = client.get("/titles", params={"tab": "tv", "brand": "none"})
        assert "新星" in r_cross.text and "制造的原理" in r_cross.text
        r_pe = client.get("/titles", params={"tab": "tv", "per_episode": "1"})
        assert r_pe.status_code == 200
        assert "按集精选系列" in r_pe.text and "新星" in r_pe.text and "地平线" in r_pe.text
        assert "伟大工程巡礼" not in r_pe.text

        # 3. /titles 按主题筛选时顺带聚合匹配的按集系列单集，并支持卡片内快捷收录
        from documentary.pipeline.actions import set_episode_themes

        with Session(engine) as s:
            ep_darwin = s.scalar(select(Episode).where(Episode.name_en.like("%Darwin%")).limit(1))
            set_episode_themes(s, ep_darwin, ["science.life"])
            s.commit()
            ep_darwin_id = ep_darwin.id

        r_th_pend = client.get(
            "/titles", params={"tab": "tv", "theme": "science", "status": "pending"}
        )
        assert r_th_pend.status_code == 200
        assert "匹配单集" in r_th_pend.text and "Darwin&#39;s Darkest Hour" in r_th_pend.text

        r_card = client.post(
            f"/episode/{ep_darwin_id}/tracking",
            data={"action": "include", "scope": "theme_card"},
            headers=HX,
        )
        assert r_card.status_code == 200 and "已收录" in r_card.text

        # 切到「已收录」+ science 主题后，刚刚收录的单集立即出现在「匹配单集」中
        r_th_inc = client.get(
            "/titles", params={"tab": "tv", "theme": "science", "status": "included"}
        )
        assert "匹配单集" in r_th_inc.text and "Darwin&#39;s Darkest Hour" in r_th_inc.text

        # 4. /review 顶部出现按集精选待挑选快捷条
        r_rev = client.get("/review")
        assert r_rev.status_code == 200
        assert "按集精选待挑选" in r_rev.text and "ep_status=pending" in r_rev.text

        # 5. CSS 修复验证：.chip.rail-mobile-toggle 优先级、中性全选样式与 4 列 Bento / 2 列来源区
        r_css = client.get("/static/style.css")
        assert ".chip.rail-mobile-toggle { display: none;" in r_css.text
        assert ".chip.chip-all.on {" in r_css.text
        assert "grid-template-columns: minmax(0, 1fr);" in r_css.text
        assert (
            ".stats { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));"
            in r_css.text
        )
        assert (
            ".source-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));"
            in r_css.text
        )
    finally:
        engine.dispose()
