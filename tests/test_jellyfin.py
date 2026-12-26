import sqlite3
from datetime import date

import pytest
from alembic import command
from jellyfin_mock import JF_KEY, JF_URL, FakeJellyfin
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from documentary.cli import app as cli_app
from documentary.core.config import Settings
from documentary.core.db import _alembic_config, make_engine, upgrade
from documentary.core.http import AuthError
from documentary.core.models import (
    Episode,
    ExternalRef,
    JellyfinItem,
    Season,
    SeriesWatch,
    StatusEvent,
    Title,
)
from documentary.pipeline.jellyfin import sync_jellyfin
from documentary.pipeline.states import EXCLUDED, HAVE, INCLUDED, MISSING, PENDING, set_library
from documentary.sources.jellyfin import Jellyfin, MissingJellyfinConfig


def _jf_settings(settings: Settings, **extra) -> Settings:
    return settings.model_copy(update={"jellyfin_url": JF_URL, "jellyfin_api_key": JF_KEY, **extra})


def _seed_catalog(engine) -> dict[str, int]:
    """构造测试库：普通剧(pending/excluded)、长青剧(per_episode)、电影及同编号剧集(防冲突)。"""
    with Session(engine) as s:
        sw = SeriesWatch(
            key="nova", name="NOVA", tmdb_tv_id=3562, per_episode=True, since_year=2010
        )
        s.add(sw)
        s.flush()

        # 1. 待审核普通剧（TMDB tv/900101）
        t1 = Title(
            kind="series",
            title_en="Planet Earth III",
            title_zh="地球脉动3（TMDB旧译）",
            overview_zh="TMDB旧简介",
            zh_origin="tmdb",
            year=2023,
            discovered_via="brand",
            tracking_status=PENDING,
        )
        se1 = Season(season_number=1, air_date=date(2023, 10, 22), library_status=MISSING)
        ep1 = Episode(
            episode_number=1,
            name_en="Coasts",
            overview="Coasts English overview",
            air_date=date(2023, 10, 22),
            library_status=None,
        )
        se1.episodes.append(ep1)
        t1.seasons.append(se1)

        # 2. 已排除普通剧（IMDb tt9001020，单季无分集行，测试以 Jellyfin 已有为最优先）
        t2 = Title(
            kind="series",
            title_en="Hidden Ocean",
            year=2022,
            discovered_via="brand",
            tracking_status=EXCLUDED,
        )
        se2 = Season(season_number=1, air_date=date(2022, 5, 1), library_status=MISSING)
        t2.seasons.append(se2)

        # 3. 长青栏目 NOVA（TMDB tv/3562，per_episode=True）
        t3 = Title(
            kind="series",
            title_en="NOVA",
            title_zh="人工锁定剧名",
            zh_origin="manual",
            year=1974,
            series_watch_id=sw.id,
            discovered_via="series_watch",
            tracking_status=INCLUDED,
        )
        se3 = Season(season_number=52, air_date=date(2025, 1, 15), library_status=None)
        ep3_1 = Episode(
            episode_number=1,
            name_en="Europa Clipper",
            overview="Long English overview about Europa.",
            air_date=date(2025, 1, 15),
            library_status=MISSING,
        )
        ep3_2 = Episode(
            episode_number=2,
            name_en="Quantum World",
            name_zh="量子世界（TMDB中文）",
            overview_zh="TMDB 已有中文简介",
            zh_origin="tmdb",
            air_date=date(2025, 1, 22),
            library_status=MISSING,
        )
        se3.episodes.extend([ep3_1, ep3_2])
        t3.seasons.append(se3)

        # 4. 纪录长片（TMDB movie/800101）
        t4 = Title(
            kind="film",
            title_en="Deep Solo",
            year=2021,
            discovered_via="manual_include",
            tracking_status=PENDING,
            library_status=MISSING,
        )

        # 5. 同数字编号的剧集（TMDB tv/800101，验证绝不被 movie/800101 误伤）
        t5 = Title(
            kind="series",
            title_en="Collision TV Show",
            year=2021,
            discovered_via="brand",
            tracking_status=PENDING,
        )
        se5 = Season(season_number=1, library_status=MISSING)
        t5.seasons.append(se5)

        # 6. YouTube 科普视频（external_ref youtube/ytVidHit001）
        t6 = Title(
            kind="video",
            title_en="Why It Was Almost Impossible to Make the Blue LED",
            year=2024,
            discovered_via="channel",
            tracking_status=PENDING,
            library_status=MISSING,
        )

        s.add_all([t1, t2, t3, t4, t5, t6])
        s.flush()

        s.add_all(
            [
                ExternalRef(
                    entity_type="title", entity_id=t1.id, source="tmdb", external_id="tv/900101"
                ),
                ExternalRef(
                    entity_type="title", entity_id=t2.id, source="imdb", external_id="tt9001020"
                ),
                ExternalRef(
                    entity_type="title", entity_id=t3.id, source="tmdb", external_id="tv/3562"
                ),
                ExternalRef(
                    entity_type="title", entity_id=t4.id, source="tmdb", external_id="movie/800101"
                ),
                ExternalRef(
                    entity_type="title", entity_id=t5.id, source="tmdb", external_id="tv/800101"
                ),
                ExternalRef(
                    entity_type="title",
                    entity_id=t6.id,
                    source="youtube",
                    external_id="ytVidHit001",
                ),
            ]
        )
        s.commit()
        return {
            "t1": t1.id,
            "se1": se1.id,
            "ep1": ep1.id,
            "t2": t2.id,
            "se2": se2.id,
            "t3": t3.id,
            "ep3_1": ep3_1.id,
            "ep3_2": ep3_2.id,
            "t4": t4.id,
            "t5": t5.id,
            "se5": se5.id,
            "t6": t6.id,
        }


def test_migration_0005_roundtrip_and_fts_triggers_intact(settings):
    upgrade(settings)
    con = sqlite3.connect(settings.db_path)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    triggers = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    con.close()
    assert "jellyfin_item" in tables
    assert {"title_fts_ai", "title_fts_ad", "title_fts_au"} <= triggers

    # 往返降级 0004 再升回 0005，FTS5 仍正常检索
    command.downgrade(_alembic_config(settings), "0004")
    upgrade(settings)
    engine = make_engine(settings)
    try:
        with Session(engine) as s:
            t = Title(
                kind="film",
                title_en="Ocean Odyssey",
                title_zh="海洋奥德赛",
                discovered_via="brand",
                tracking_status=INCLUDED,
            )
            s.add(t)
            s.commit()
            hits = list(
                s.execute(
                    text("SELECT rowid FROM title_fts WHERE title_fts MATCH '\"海洋奥\"'")
                ).scalars()
            )
            assert t.id in hits
    finally:
        engine.dispose()


def test_jellyfin_url_validation_and_abroad_false(settings):
    with pytest.raises(ValueError):
        Settings(_env_file=None, jellyfin_url="ftp://bad-host:8096")
    with pytest.raises(MissingJellyfinConfig):
        Jellyfin(settings)

    s_with_proxy = _jf_settings(settings, proxy_url="http://127.0.0.1:10808")
    with Jellyfin(s_with_proxy, transport=FakeJellyfin()) as jf:
        assert jf.http.proxy is None  # 内网直连，不走境外代理
        info = jf.system_info()
        assert info["ServerName"] == "HomeNAS-Jellyfin"


def test_jellyfin_auth_error_does_not_leak_key(settings):
    s = _jf_settings(settings, jellyfin_api_key="wrong_secret_999")
    with Jellyfin(s, transport=FakeJellyfin()) as jf, pytest.raises(AuthError) as exc:
        jf.system_info()
    assert "wrong_secret_999" not in str(exc.value)


def test_sync_jellyfin_exact_match_promote_zh_and_idempotency(settings, tmp_path):
    upgrade(settings)
    engine = make_engine(settings)
    ids = _seed_catalog(engine)
    jf_s = _jf_settings(settings)
    snap_path = tmp_path / "snap.json"

    try:
        # 1. dry-run 不写主库，但可保存快照
        dry = sync_jellyfin(
            engine,
            jf_s,
            dry_run=True,
            save_snapshot_path=snap_path,
            transport=FakeJellyfin(),
        )
        assert dry.dry_run and snap_path.is_file()
        assert dry.matched_titles == 5
        assert dry.promoted_included == 4  # t1(pending), t2(excluded), t4(pending), t6(youtube)
        with Session(engine) as s:
            assert s.get(Title, ids["t1"]).tracking_status == PENDING
            assert s.get(Title, ids["t2"]).tracking_status == EXCLUDED
            assert s.scalar(select(JellyfinItem)) is None

        # 2. 正式离线从快照同步（验证 --from-snapshot）
        res = sync_jellyfin(engine, jf_s, from_snapshot_path=snap_path)
        assert res.requests == 0
        assert res.matched_titles == 5
        assert res.promoted_included == 4
        assert res.skipped_outside == 4  # outside movie/series/ep + untracked youtube
        assert res.unmatched_items == 2  # unmatched series + its episode（BoxSet 已过滤）

        with Session(engine) as s:
            # t1: pending -> included, season 1 -> have, zh_origin tmdb -> jellyfin
            t1 = s.get(Title, ids["t1"])
            assert t1.tracking_status == INCLUDED
            assert t1.title_zh == "地球脉动 第三季（Jellyfin译名）"
            assert t1.overview_zh == "来自家用媒体库的完整中文简介，探索地球最后一片荒野。"
            assert t1.zh_origin == "jellyfin"
            assert s.get(Season, ids["se1"]).library_status == HAVE
            ep1 = s.get(Episode, ids["ep1"])
            assert ep1.name_zh == "海岸奇观" and ep1.zh_origin == "jellyfin"

            # t2: excluded -> included（以 Jellyfin 为最优先），单季无分集兜底标 have
            t2 = s.get(Title, ids["t2"])
            assert t2.tracking_status == INCLUDED
            assert s.get(Season, ids["se2"]).library_status == HAVE

            # t3 (NOVA): manual 剧名绝不被覆盖；S52E01 同步中文+have；S52E02 英文不覆盖 TMDB 中文
            t3 = s.get(Title, ids["t3"])
            assert t3.title_zh == "人工锁定剧名" and t3.zh_origin == "manual"
            ep3_1 = s.get(Episode, ids["ep3_1"])
            assert ep3_1.library_status == HAVE
            assert ep3_1.name_zh == "木星深空探测器" and ep3_1.zh_origin == "jellyfin"
            ep3_2 = s.get(Episode, ids["ep3_2"])
            assert ep3_2.library_status == HAVE
            assert ep3_2.name_zh == "量子世界（TMDB中文）" and ep3_2.zh_origin == "tmdb"

            # t4 (Movie) vs t5 (TV 同 TMDB 数字 ID 800101)：隔离不串台
            t4 = s.get(Title, ids["t4"])
            t5 = s.get(Title, ids["t5"])
            assert t4.tracking_status == INCLUDED and t4.library_status == HAVE
            assert t5.tracking_status == PENDING
            assert s.get(Season, ids["se5"]).library_status == MISSING

            # t6: YouTube 编号精确匹配，自动收录 + 已入库 + 同步中文
            t6 = s.get(Title, ids["t6"])
            assert t6.tracking_status == INCLUDED and t6.library_status == HAVE
            assert t6.title_zh == "蓝光 LED 为什么几乎造不出来" and t6.zh_origin == "jellyfin"
            assert (
                s.scalar(
                    select(JellyfinItem).where(JellyfinItem.jellyfin_id == "jf-boxset-ignored")
                )
                is None
            )

            # status_event.actor 全部记为 jellyfin
            actors = {ev.actor for ev in s.scalars(select(StatusEvent))}
            assert actors == {"jellyfin"}
            ev_count_first = len(list(s.scalars(select(StatusEvent))))

        # 3. 幂等重跑：不产生重复 status_event，中文不再重复计数
        res2 = sync_jellyfin(engine, jf_s, from_snapshot_path=snap_path)
        assert res2.promoted_included == 0
        assert res2.library_marked_have == 0
        assert res2.zh_titles_updated == 0
        assert res2.zh_episodes_updated == 0
        with Session(engine) as s:
            assert len(list(s.scalars(select(StatusEvent)))) == ev_count_first
    finally:
        engine.dispose()


def test_jellyfin_removal_reverts_only_jellyfin_owned_not_manual(settings):
    upgrade(settings)
    engine = make_engine(settings)
    ids = _seed_catalog(engine)
    jf_s = _jf_settings(settings)

    try:
        # 先把 t5 第1季由人工标为 have（绝不该被后续同步回退）
        with Session(engine) as s:
            se5 = s.get(Season, ids["se5"])
            set_library(s, se5, HAVE, actor="manual", reason="人工已有")
            s.commit()

        # 第一轮全量同步
        sync_jellyfin(engine, jf_s, transport=FakeJellyfin())

        # 把 NOVA S52E01 改为人工标 have，而电影 t4 保持 jellyfin 标 have
        with Session(engine) as s:
            ep3_1 = s.get(Episode, ids["ep3_1"])
            set_library(s, ep3_1, MISSING, actor="manual")
            set_library(s, ep3_1, HAVE, actor="manual")
            s.commit()

        # 第二轮同步：Jellyfin 中只保留 NOVA 系列本身（移除 t4 电影与 NOVA 两集）
        reduced = [
            {
                "Id": "jf-series-nova",
                "Type": "Series",
                "Name": "新星科普（NOVA）",
                "ProviderIds": {"Tmdb": "3562"},
            }
        ]
        res = sync_jellyfin(engine, jf_s, transport=FakeJellyfin(items=reduced))
        # t4 电影、ep3_2（jellyfin 标）及 se1/se2 均回退
        assert res.library_reverted_missing >= 2

        with Session(engine) as s:
            assert s.get(Title, ids["t4"]).library_status == MISSING  # jellyfin 标 -> 回退
            assert s.get(Episode, ids["ep3_2"]).library_status == MISSING  # jellyfin 标 -> 回退
            assert s.get(Episode, ids["ep3_1"]).library_status == HAVE  # 人工标 -> 保护不回退
            assert s.get(Season, ids["se5"]).library_status == HAVE  # 人工标 -> 保护不回退

        # 第三轮：Jellyfin 返回 0 条（异常空库），安全熔断不回退任何项
        empty_res = sync_jellyfin(engine, jf_s, transport=FakeJellyfin(items=[]))
        assert empty_res.empty_library is True
        assert empty_res.library_reverted_missing == 0
    finally:
        engine.dispose()


def test_cli_check_config_and_sync_jellyfin_from_snapshot(settings, tmp_path, monkeypatch):
    upgrade(settings)
    engine = make_engine(settings)
    _seed_catalog(engine)
    engine.dispose()

    jf_s = _jf_settings(settings)
    snap = tmp_path / "jf.json"
    # 用已有 fixture 直接当快照
    from jellyfin_mock import FIXTURE_DIR

    snap.write_text((FIXTURE_DIR / "items.json").read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.setattr("documentary.cli.load_settings", lambda: jf_s)
    runner = CliRunner()

    r_chk = runner.invoke(cli_app, ["check-config"])
    assert r_chk.exit_code == 0
    assert "Jellyfin 地址：已设置" in r_chk.stdout
    assert JF_KEY not in r_chk.stdout
    assert JF_URL not in r_chk.stdout

    r_dry = runner.invoke(cli_app, ["sync-jellyfin", "--dry-run", "--from-snapshot", str(snap)])
    assert r_dry.exit_code == 0
    assert "dry-run" in r_dry.stdout
    assert "精确命中" in r_dry.stdout

    r_run = runner.invoke(cli_app, ["sync-jellyfin", "--from-snapshot", str(snap)])
    assert r_run.exit_code == 0
    assert "Jellyfin 只读对齐完成" in r_run.stdout


def test_import_missing_docs_from_jellyfin_skips_commercial_movies(tmdb_settings):
    from tmdb_mock import FakeTmdb

    from documentary.core.config import load_catalog
    from documentary.pipeline.catalog import sync_catalog

    jf_s = _jf_settings(tmdb_settings)
    upgrade(jf_s)
    engine = make_engine(jf_s)
    catalog = load_catalog(jf_s.config_dir)

    jf_items = [
        {
            "Id": "jf-doc-movie-44992",
            "Type": "Movie",
            "Name": "哈勃望远镜",
            "Overview": "来自 Jellyfin 的哈勃望远镜中文简介。",
            "ProductionYear": 2010,
            "Genres": ["纪录"],
            "ProviderIds": {"Tmdb": "44992", "Imdb": "tt1433813"},
        },
        {
            "Id": "jf-commercial-movie",
            "Type": "Movie",
            "Name": "Oppenheimer",
            "ProductionYear": 2023,
            "Genres": ["Drama", "History"],
            "ProviderIds": {"Tmdb": "872585"},
        },
        {
            "Id": "jf-doc-series-68595",
            "Type": "Series",
            "Name": "地球脉动 2",
            "Overview": "Jellyfin 地球脉动 2 中文简介。",
            "ProductionYear": 2016,
            "Genres": ["Documentary"],
            "ProviderIds": {"Tmdb": "68595"},
        },
        {
            "Id": "jf-doc-series-68595-s1",
            "Type": "Season",
            "Name": "第 1 季",
            "SeriesId": "jf-doc-series-68595",
            "IndexNumber": 1,
            "ProviderIds": {},
        },
    ]

    try:
        with Session(engine) as s:
            sync_catalog(s, catalog)
            s.commit()

        # 1. dry-run 只统计预计建档，不发 TMDB 请求也不写库
        fake_tmdb = FakeTmdb()
        dry = sync_jellyfin(
            engine,
            jf_s,
            dry_run=True,
            import_missing_docs=True,
            catalog=catalog,
            transport=FakeJellyfin(items=jf_items),
            tmdb_transport=fake_tmdb.transport(),
            sleep=lambda _sec: None,
        )
        assert dry.imported_films == 1 and dry.imported_series == 1
        assert dry.tmdb_requests == 0
        assert len(fake_tmdb.calls) == 0

        # 2. 正式导入：仅纳管带“纪录/Documentary”的电影与剧集，跳过普通商业电影
        res = sync_jellyfin(
            engine,
            jf_s,
            import_missing_docs=True,
            catalog=catalog,
            transport=FakeJellyfin(items=jf_items),
            tmdb_transport=fake_tmdb.transport(),
            sleep=lambda _sec: None,
        )
        assert res.imported_films == 1 and res.imported_series == 1
        assert res.tmdb_requests == 2
        assert res.matched_titles == 2
        assert res.skipped_outside == 1  # Oppenheimer 被跳过

        with Session(engine) as s:
            titles = list(s.scalars(select(Title)))
            assert len(titles) == 2
            film = next(t for t in titles if t.kind == "film")
            assert film.title_en == "Hubble"
            assert film.title_zh == "哈勃望远镜" and film.zh_origin == "jellyfin"
            assert film.overview_zh == "来自 Jellyfin 的哈勃望远镜中文简介。"
            assert film.tracking_status == INCLUDED and film.library_status == HAVE
            assert film.discovered_via == "jellyfin"
            assert film.poster_path == "/hubble_poster.jpg" and film.runtime_min == 44

            series = next(t for t in titles if t.kind == "series")
            assert series.title_zh == "地球脉动 2" and series.zh_origin == "jellyfin"
            assert series.tracking_status == INCLUDED
            assert any(se.library_status == HAVE for se in series.seasons)

        # 3. 幂等复跑：不再重复建档或调用 TMDB
        res2 = sync_jellyfin(
            engine,
            jf_s,
            import_missing_docs=True,
            catalog=catalog,
            transport=FakeJellyfin(items=jf_items),
            tmdb_transport=fake_tmdb.transport(),
            sleep=lambda _sec: None,
        )
        assert res2.imported_films == 0 and res2.imported_series == 0
        assert res2.tmdb_requests == 0
    finally:
        engine.dispose()
