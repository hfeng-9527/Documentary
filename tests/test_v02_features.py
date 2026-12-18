"""v0.2 专项测试：0002→0003 迁移保 FTS5 触发器、prune-brand 清理、单集主题分类与 Web 新特性。"""

from __future__ import annotations

from datetime import date

from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from tmdb_mock import FakeTmdb
from youtube_mock import FakeYoutube

from documentary.core.config import load_catalog
from documentary.core.db import _alembic_config, make_engine, upgrade
from documentary.core.models import (
    Brand,
    Episode,
    EpisodeTheme,
    ExternalRef,
    Season,
    SourceCheckpoint,
    Title,
)
from documentary.pipeline.actions import set_episode_themes
from documentary.pipeline.discover import discover_tmdb, discover_youtube, reclassify_episodes
from documentary.pipeline.maintenance import prune_brand
from documentary.web.app import create_app

HX = {"HX-Request": "true"}


def test_alembic_0002_to_0003_preserves_title_fts_triggers(settings):
    """确认 0003 迁移原地加 channel_id，不会破坏 SQLite title_fts 触发器。"""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    cfg = _alembic_config(settings)
    command.upgrade(cfg, "0002")

    engine = make_engine(settings)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO title (kind, title_en, title_zh, producers, discovered_via, "
                    "tracking_status, screen_reasons, created_at, updated_at) "
                    "VALUES ('series', 'Planet Earth', '地球脉动', '[]', 'brand', 'included', "
                    "'[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                )
            )
        command.upgrade(cfg, "head")

        with engine.begin() as conn:
            # 升级后插入新行仍应自动同步到 title_fts
            conn.execute(
                text(
                    "INSERT INTO title (kind, title_en, title_zh, producers, discovered_via, "
                    "tracking_status, screen_reasons, created_at, updated_at) "
                    "VALUES ('video', 'Quantum Mechanics', '量子力学', '[]', 'channel', "
                    "'included', '[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                )
            )
            hits = (
                conn.execute(
                    text("SELECT rowid FROM title_fts WHERE title_fts MATCH '\"Quantum\"'")
                )
                .scalars()
                .all()
            )
            assert len(hits) == 1
    finally:
        engine.dispose()


def test_prune_brand_dry_run_and_apply(tmdb_settings):
    """定向清理 ST-1 噪音品牌，同时保留其他品牌与重点栏目。"""
    upgrade(tmdb_settings)
    engine = make_engine(tmdb_settings)
    try:
        discover_tmdb(
            engine,
            tmdb_settings,
            load_catalog(tmdb_settings.config_dir),
            transport=FakeTmdb().transport(),
            sleep=lambda _s: None,
            today=date(2026, 12, 18),
        )
        # 模拟旧库里挂着一个 ST-1 品牌及其 2 条噪音作品 + 检查点
        with Session(engine) as s:
            st1 = Brand(code="ST-1", name="Netflix", start_year=2015, enabled=False)
            s.add(st1)
            s.flush()
            for i in range(2):
                t = Title(
                    kind="series",
                    title_en=f"Netflix Noise {i}",
                    year=2022,
                    brand_id=st1.id,
                    discovered_via="brand",
                    tracking_status="pending",
                    producers=[],
                    screen_reasons=[],
                )
                t.seasons.append(Season(season_number=1, episode_count=3))
                s.add(t)
                s.flush()
                s.add(
                    ExternalRef(
                        entity_type="title",
                        entity_id=t.id,
                        source="tmdb",
                        external_id=f"tv/88800{i}",
                    )
                )
            s.add(SourceCheckpoint(source="tmdb", scope_key="brand:ST-1", consecutive_failures=0))
            s.commit()
            before_total = s.scalar(select(func.count()).select_from(Title))

        rep_dry = prune_brand(engine, "ST-1", dry_run=True)
        assert rep_dry.found and rep_dry.titles == 2 and rep_dry.checkpoints == 1
        with Session(engine) as s:
            assert s.scalar(select(func.count()).select_from(Title)) == before_total

        rep_real = prune_brand(engine, "ST-1", dry_run=False)
        assert rep_real.found and not rep_real.dry_run and rep_real.titles == 2
        with Session(engine) as s:
            assert s.scalar(select(func.count()).select_from(Title)) == before_total - 2
            assert s.scalar(select(Brand).where(Brand.code == "ST-1")) is None
            assert (
                s.scalar(select(SourceCheckpoint).where(SourceCheckpoint.scope_key == "brand:ST-1"))
                is None
            )
            # UK-2 与重点栏目完好无损
            assert s.scalar(select(Brand).where(Brand.code == "UK-2")) is not None
            assert s.scalar(select(Title).where(Title.title_en == "NOVA")) is not None
    finally:
        engine.dispose()


def test_episode_theme_reclassify_preserves_manual(tmdb_settings):
    upgrade(tmdb_settings)
    engine = make_engine(tmdb_settings)
    try:
        catalog = load_catalog(tmdb_settings.config_dir)
        discover_tmdb(
            engine,
            tmdb_settings,
            catalog,
            series="how-its-made",
            transport=FakeTmdb().transport(),
            sleep=lambda _s: None,
            today=date(2026, 12, 18),
        )
        with Session(engine) as s:
            eps = list(s.scalars(select(Episode).order_by(Episode.episode_number)))
            assert len(eps) == 2
            # 第 1 集含 Chocolate & factory → 自动命中制造业
            assert "engineering.manufacturing" in {et.theme.key for et in eps[0].themes}
            # 第 2 集无关键词 → 未分类
            assert eps[1].themes == []
            # 人工给第 2 集指定主题并确认
            set_episode_themes(s, eps[1], ["humanities.craft"])
            s.commit()

        stats = reclassify_episodes(engine, catalog, series_key="how-its-made")
        assert stats["episodes_scanned"] == 2
        assert stats["skipped_confirmed"] == 1
        with Session(engine) as s:
            ep2 = s.scalar(select(Episode).where(Episode.episode_number == 2))
            assert [(et.theme.key, et.confirmed) for et in ep2.themes] == [
                ("humanities.craft", True)
            ]
    finally:
        engine.dispose()


def test_v02_web_nav_filters_youtube_and_evergreen_themes(tmdb_settings):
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
            today=date(2026, 12, 18),
        )
        discover_youtube(
            engine,
            tmdb_settings,
            catalog,
            transport=FakeYoutube().transport(),
            sleep=lambda _s: None,
            today=date(2026, 12, 18),
        )
        client = TestClient(create_app(tmdb_settings))

        # 1. 导航顺序：作品 / 待下载 在 审核 前面
        r_idx = client.get("/")
        assert r_idx.status_code == 200
        assert r_idx.text.index('href="/titles"') < r_idx.text.index('href="/to-download"')
        assert r_idx.text.index('href="/to-download"') < r_idx.text.index('href="/review"')
        assert "系统状态与运行记录" in r_idx.text

        # 2. 作品页支持“全部”状态 & YouTube 频道筛选与 16:9 缩略图/外链
        r_yt = client.get("/titles", params={"channel": "veritasium"})
        assert r_yt.status_code == 200
        assert "Why Quantum Mechanics" in r_yt.text
        assert "https://www.youtube.com/watch?v=vid_quantum" in r_yt.text
        assert "NOVA" not in r_yt.text

        r_all = client.get("/titles", params={"status": "all"})
        assert "Planet Earth II" in r_all.text and "Why Quantum Mechanics" in r_all.text

        # 3. 审核页按来源和初筛建议筛选
        r_rev_uk2 = client.get("/review", params={"source": "brand:UK-2"})
        assert "地球脉动 第二季" in r_rev_uk2.text and "Small Town Murders" not in r_rev_uk2.text
        r_rev_exc = client.get("/review", params={"suggestion": "exclude"})
        assert "Small Town Murders" in r_rev_exc.text and "地球脉动 第二季" not in r_rev_exc.text

        # 4. 长青栏目详情页：默认按内容主题主视图，可切按季浏览，并支持单集改分类与批量标
        with Session(engine) as s:
            him_ref = s.scalar(select(ExternalRef).where(ExternalRef.external_id == "tv/1749"))
            him_id = him_ref.entity_id
            ep2_id = s.scalar(
                select(Episode.id)
                .join(Season)
                .where(Season.title_id == him_id, Episode.episode_number == 2)
            )

        r_theme = client.get(f"/title/{him_id}")
        assert r_theme.status_code == 200
        assert (
            "按内容主题" in r_theme.text and "制造业" in r_theme.text and "未分类" in r_theme.text
        )
        assert "Chocolate &amp; Steel Bottles" in r_theme.text

        # 切到按季浏览
        r_season = client.get(f"/title/{him_id}", params={"view": "season"})
        assert "第 15 季" in r_season.text and "整季标记" in r_season.text

        # htmx 人工修改第 2 集分类
        r_edit = client.post(
            f"/episode/{ep2_id}/themes",
            data={"themes": ["science.chemistry"], "view": "theme"},
            headers=HX,
        )
        assert r_edit.status_code == 200
        assert "化学/材料" in r_edit.text
        with Session(engine) as s:
            ets = list(s.scalars(select(EpisodeTheme).where(EpisodeTheme.episode_id == ep2_id)))
            assert len(ets) == 1 and ets[0].confirmed is True

        # 按主题组批量标记片源状态
        r_batch = client.post(
            f"/library/title/{him_id}/theme-episodes",
            data={"group_key": "engineering.manufacturing", "status": "planned"},
            headers=HX,
        )
        assert r_batch.status_code == 200 and "计划中 1 集" in r_batch.text
    finally:
        engine.dispose()
