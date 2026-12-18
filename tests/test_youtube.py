"""YouTube Data API v3 离线测试：时长解析、10 分钟门槛、自动收录、缓存幂等与配额错误。"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from youtube_mock import FakeYoutube

from documentary.core.config import load_catalog
from documentary.core.db import make_engine, upgrade
from documentary.core.models import (
    Channel,
    ExternalRef,
    SourceCheckpoint,
    Title,
    YoutubeVideo,
)
from documentary.core.raw import RawStore
from documentary.pipeline.discover import discover_youtube
from documentary.sources.youtube import parse_iso_duration

TODAY = date(2026, 12, 18)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("PT10M", 600),
        ("PT9M59S", 599),
        ("PT1H2M3S", 3723),
        ("PT45S", 45),
        ("P1DT1H", 90000),
        ("", None),
        ("INVALID", None),
    ],
)
def test_parse_iso_duration(raw, expected):
    assert parse_iso_duration(raw) == expected


@pytest.fixture
def yt_env(tmdb_settings):
    upgrade(tmdb_settings)
    engine = make_engine(tmdb_settings)
    fake = FakeYoutube()

    def run(**kw):
        return discover_youtube(
            engine,
            tmdb_settings,
            load_catalog(tmdb_settings.config_dir),
            transport=fake.transport(),
            sleep=lambda _s: None,
            today=TODAY,
            **kw,
        )

    yield engine, fake, run
    engine.dispose()


def test_youtube_full_run_and_idempotency(yt_env, tmdb_settings):
    engine, fake, run = yt_env
    res = run()
    assert res.status == "success", [t.error for t in res.targets]
    assert [t.key for t in res.targets] == [
        "channel:veritasium",
        "channel:branch-education",
        "channel:mark-rober",
        "channel:practical-engineering",
    ]
    by = {t.key: t for t in res.targets}
    # Veritasium: 2008 旧片在 playlist 早停不入列表；vid_short(<10m) & vid_live 被过滤；
    # vid_quantum 自动收录，vid_politics 命中 category 25 进待审核
    assert by["channel:veritasium"].filtered == 2
    assert len(by["channel:veritasium"].new) == 2

    with Session(engine) as s:
        assert s.scalar(select(func.count()).select_from(YoutubeVideo)) == 5
        # 校验自动收录与排除进待审
        q_ref = s.scalar(select(ExternalRef).where(ExternalRef.external_id == "vid_quantum"))
        q_title = s.get(Title, q_ref.entity_id)
        assert q_title.kind == "video"
        assert q_title.tracking_status == "included"
        assert q_title.library_status == "missing"
        assert q_title.channel.key == "veritasium"
        assert q_title.youtube_video.duration_sec == 24 * 60 + 15
        assert "science.physics" in {tt.theme.key for tt in q_title.themes}

        p_ref = s.scalar(select(ExternalRef).where(ExternalRef.external_id == "vid_politics"))
        p_title = s.get(Title, p_ref.entity_id)
        assert p_title.tracking_status == "pending"
        assert p_title.screen_suggestion == "exclude"
        assert any("时政" in r for r in p_title.screen_reasons)

        # uploads_playlist_id 已缓存到 channel 表
        ch = s.scalar(select(Channel).where(Channel.key == "veritasium"))
        assert ch.uploads_playlist_id == "UUHnyfMqiRRG1u-2MsSQLbXA"
        assert s.scalar(select(func.count()).select_from(SourceCheckpoint)) == 4

    with RawStore(tmdb_settings.raw_db_path) as raw:
        assert raw.get("youtube", "video", "vid_quantum")["id"] == "vid_quantum"

    # 立即重跑：新增 0 条，且不再请求 /channels（复用缓存 uploads_playlist_id）
    fake.calls.clear()
    res2 = run()
    assert res2.status == "success"
    assert sum(len(t.new) for t in res2.targets) == 0
    assert "/channels" not in fake.calls


def test_youtube_dry_run_writes_nothing(yt_env, tmdb_settings):
    engine, fake, run = yt_env
    res = run(dry_run=True)
    assert res.dry_run and sum(len(t.new) for t in res.targets) == 5
    with Session(engine) as s:
        assert s.scalar(select(func.count()).select_from(Title)) == 0
        assert s.scalar(select(func.count()).select_from(SourceCheckpoint)) == 0
    assert not tmdb_settings.raw_db_path.exists()


def test_youtube_quota_exceeded_is_fatal(yt_env):
    engine, fake, run = yt_env
    fake.quota_exceeded = True
    res = run()
    assert res.status == "failed"
    assert "配额已用尽" in res.fatal
    assert all(t.skipped for t in res.targets[1:])
    assert len(fake.calls) == 1


def test_youtube_bad_key_is_fatal_and_redacted(yt_env):
    engine, fake, run = yt_env
    fake.key = "another-key"
    res = run()
    assert res.status == "failed"
    assert "YOUTUBE_API_KEY" in res.fatal
    assert fake.key not in res.fatal
    assert all(t.skipped for t in res.targets[1:])
