from datetime import date

from fastapi.testclient import TestClient
from jellyfin_mock import JF_KEY, JF_URL, FakeJellyfin
from sqlalchemy import select
from sqlalchemy.orm import Session

from documentary.core.config import Settings
from documentary.core.db import make_engine, upgrade
from documentary.core.models import (
    Episode,
    ExternalRef,
    JellyfinItem,
    Season,
    SeriesWatch,
    Title,
)
from documentary.pipeline.catalog import sync_catalog
from documentary.pipeline.jellyfin import sync_jellyfin
from documentary.pipeline.states import HAVE, INCLUDED, MISSING, PENDING
from documentary.web.app import create_app

HX = {"HX-Request": "true"}


def _setup_v03_data(settings: Settings) -> tuple[Settings, dict[str, int]]:
    from documentary.core.config import load_catalog

    jf_s = settings.model_copy(update={"jellyfin_url": JF_URL, "jellyfin_api_key": JF_KEY})
    upgrade(jf_s)
    engine = make_engine(jf_s)
    try:
        with Session(engine) as s:
            sync_catalog(s, load_catalog(jf_s.config_dir))
            sw = s.scalar(select(SeriesWatch).where(SeriesWatch.key == "nova"))
            t_nova = Title(
                kind="series",
                title_en="NOVA",
                title_zh="新星",
                year=1974,
                series_watch_id=sw.id if sw else None,
                discovered_via="series_watch",
                tracking_status=INCLUDED,
            )
            se52 = Season(season_number=52, air_date=date(2025, 1, 15))
            ep1 = Episode(
                episode_number=1,
                name_en="Europa Clipper",
                overview="Full untruncated overview about Jupiter moon Europa mission.",
                air_date=date(2025, 1, 15),
                runtime_min=54,
                still_path="/still_ep1.jpg",
                library_status=MISSING,
            )
            ep2 = Episode(
                episode_number=2,
                name_en="Quantum World",
                overview="Deep dive into quantum mechanics.",
                air_date=date(2025, 1, 22),
                runtime_min=53,
                library_status=MISSING,
            )
            se52.episodes.extend([ep1, ep2])
            t_nova.seasons.append(se52)

            # 普通单季剧（验证点击单集抽屉与所属季标记）
            t_reg = Title(
                kind="series",
                title_en="Planet Earth III",
                year=2023,
                discovered_via="brand",
                tracking_status=PENDING,
            )
            se_reg = Season(season_number=1, air_date=date(2023, 10, 22), library_status=MISSING)
            ep_reg = Episode(
                episode_number=1,
                name_en="Coasts",
                overview="Coasts overview.",
                air_date=date(2023, 10, 22),
                library_status=None,
            )
            se_reg.episodes.append(ep_reg)
            t_reg.seasons.append(se_reg)

            # 一部用于手工绑定的待审核作品
            t_drone = Title(
                kind="series",
                title_en="Aerial China",
                title_zh="航拍高原",
                year=2024,
                discovered_via="brand",
                tracking_status=PENDING,
            )
            se_d = Season(season_number=1, library_status=MISSING)
            ep_d = Episode(episode_number=1, name_en="Lakes", library_status=None)
            se_d.episodes.append(ep_d)
            t_drone.seasons.append(se_d)

            s.add_all([t_nova, t_reg, t_drone])
            s.flush()
            s.add_all(
                [
                    ExternalRef(
                        entity_type="title",
                        entity_id=t_nova.id,
                        source="tmdb",
                        external_id="tv/3562",
                    ),
                    ExternalRef(
                        entity_type="title",
                        entity_id=t_reg.id,
                        source="tmdb",
                        external_id="tv/900101",
                    ),
                ]
            )
            s.commit()
            ids = {
                "t_nova": t_nova.id,
                "ep1": ep1.id,
                "ep2": ep2.id,
                "t_reg": t_reg.id,
                "se_reg": se_reg.id,
                "ep_reg": ep_reg.id,
                "t_drone": t_drone.id,
                "se_d": se_d.id,
                "ep_d": ep_d.id,
            }

        sync_jellyfin(engine, jf_s, transport=FakeJellyfin())
    finally:
        engine.dispose()
    return jf_s, ids


def test_episode_drawer_and_standalone_page(settings):
    jf_s, ids = _setup_v03_data(settings)
    client = TestClient(create_app(jf_s))

    # 1. 长青栏目与普通剧详情页均渲染单集抽屉触发链接
    r_nova = client.get(f"/title/{ids['t_nova']}")
    assert r_nova.status_code == 200
    assert f"/episode/{ids['ep1']}/drawer" in r_nova.text

    r_reg = client.get(f"/title/{ids['t_reg']}")
    assert r_reg.status_code == 200
    assert f"/episode/{ids['ep_reg']}/drawer" in r_reg.text

    # 2. 单集抽屉展示完整简介、Jellyfin 命中、TMDB 直链与下一集切换
    r_dr = client.get(f"/episode/{ids['ep1']}/drawer", headers=HX)
    assert r_dr.status_code == 200
    assert "木星深空探测器" in r_dr.text
    assert "聚焦木卫二冰下海洋的深空任务。" in r_dr.text
    assert "https://www.themoviedb.org/tv/3562/season/52/episode/1" in r_dr.text
    assert f"/episode/{ids['ep2']}/drawer" in r_dr.text
    assert "本集命中" in r_dr.text

    # 3. 独立单集详情页 /episode/{id}
    r_pg = client.get(f"/episode/{ids['ep1']}")
    assert r_pg.status_code == 200
    assert "w780/still_ep1.jpg" in r_pg.text
    assert "Full untruncated overview about Jupiter moon Europa mission." in r_pg.text
    assert "下一集" in r_pg.text
    assert "Jellyfin 匹配与状态历史" in r_pg.text

    # 4. 人工编辑单集中文锁定 manual，且重跑 Jellyfin 同步不覆盖
    r_zh = client.post(
        f"/episode/{ids['ep1']}/zh",
        data={
            "name_zh": "欧罗巴快船（人工修订）",
            "overview_zh": "人工编辑后的完整中文简介。",
            "scope": "drawer",
        },
        headers=HX,
    )
    assert r_zh.status_code == 200
    assert "欧罗巴快船（人工修订）" in r_zh.text
    assert "人工编辑" in r_zh.text

    engine = make_engine(jf_s)
    try:
        sync_jellyfin(engine, jf_s, transport=FakeJellyfin())
        with Session(engine) as s:
            ep1 = s.get(Episode, ids["ep1"])
            assert ep1.name_zh == "欧罗巴快船（人工修订）"
            assert ep1.zh_origin == "manual"
    finally:
        engine.dispose()

    # 5. 在单集抽屉修改主题与标记片源状态
    r_th = client.post(
        f"/episode/{ids['ep1']}/themes",
        data={"themes": ["science", "science.space"], "scope": "drawer"},
        headers=HX,
    )
    assert r_th.status_code == 200
    assert "宇宙/天文" in r_th.text

    r_lib = client.post(
        f"/library/episode/{ids['ep1']}",
        data={"status": "planned", "scope": "drawer"},
        headers=HX,
    )
    assert r_lib.status_code == 200
    assert "计划中" in r_lib.text

    # 6. 普通剧单集抽屉可标记所属季片源
    r_reg_lib = client.post(
        f"/library/season/{ids['se_reg']}",
        data={"status": "planned", "scope": "drawer", "episode_id": str(ids["ep_reg"])},
        headers=HX,
    )
    assert r_reg_lib.status_code == 200
    assert "计划中" in r_reg_lib.text


def test_jellyfin_unmatched_page_bind_ignore_and_xss_safety(settings):
    jf_s, ids = _setup_v03_data(settings)
    client = TestClient(create_app(jf_s))

    # 1. 概览与待下载页展示未匹配角标，顶栏动态出现未匹配入口
    r_idx = client.get("/")
    assert r_idx.status_code == 200
    assert "/jellyfin/unmatched" in r_idx.text
    r_dl = client.get("/to-download")
    assert r_dl.status_code == 200
    assert "Jellyfin 未匹配 1 条" in r_dl.text

    # 2. 未匹配页只列无编号主剧（折叠其子集，不含库外普通电影），且 XSS 脚本已转义
    r_unm = client.get("/jellyfin/unmatched")
    assert r_unm.status_code == 200
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r_unm.text
    assert "<script>alert(1)</script>" not in r_unm.text
    assert "Regular Action Movie" not in r_unm.text
    assert "未跟踪频道的工程视频" not in r_unm.text
    assert "科学与探索合集" not in r_unm.text
    assert "包含 1 条下属未匹配季/集" in r_unm.text

    engine = make_engine(jf_s)
    try:
        with Session(engine) as s:
            jf_series = s.scalar(
                select(JellyfinItem).where(JellyfinItem.jellyfin_id == "jf-unmatched-series")
            )
            assert jf_series is not None
            jf_id = jf_series.id

        # 3. HTMX 搜索候选作品
        r_srch = client.get(
            "/jellyfin/search-targets", params={"item_id": jf_id, "q": "航拍"}, headers=HX
        )
        assert r_srch.status_code == 200
        assert "航拍高原" in r_srch.text

        # 4. 手工绑定主剧：自动收录 + 级联子集标已入库 + 对齐中文 + 响应转义防 XSS
        r_bind = client.post(
            f"/jellyfin/item/{jf_id}/bind",
            data={"title_id": str(ids["t_drone"])},
            headers=HX,
        )
        assert r_bind.status_code == 200
        assert "<script>alert(1)</script>" not in r_bind.text
        assert "已收录并标为已入库" in r_bind.text

        with Session(engine) as s:
            t_d = s.get(Title, ids["t_drone"])
            assert t_d.tracking_status == INCLUDED
            assert s.get(Season, ids["se_d"]).library_status == HAVE
            ep_d = s.get(Episode, ids["ep_d"])
            assert ep_d.name_zh == "第一集 高原湖泊"

        # 5. 重跑 Jellyfin 同步自动复用手工绑定，不再回到未匹配页
        res = sync_jellyfin(engine, jf_s, transport=FakeJellyfin())
        assert res.manual_reused >= 1
        assert res.unmatched_items == 0

        # 6. 解绑后测试忽略与取消忽略记忆
        r_unbind = client.post(f"/jellyfin/item/{jf_id}/unbind", headers=HX)
        assert r_unbind.status_code == 200
        r_ign = client.post(f"/jellyfin/item/{jf_id}/ignore", headers=HX)
        assert r_ign.status_code == 200
        assert "<script>alert(1)</script>" not in r_ign.text

        res_after_ign = sync_jellyfin(engine, jf_s, transport=FakeJellyfin())
        assert res_after_ign.ignored_items >= 1
        assert res_after_ign.unmatched_items == 0

        r_show_ign = client.get("/jellyfin/unmatched?show=ignored")
        assert r_show_ign.status_code == 200
        assert "取消忽略" in r_show_ign.text

        r_unign = client.post(f"/jellyfin/item/{jf_id}/unignore", headers=HX)
        assert r_unign.status_code == 200
        r_unm_again = client.get("/jellyfin/unmatched")
        assert "航拍合集" in r_unm_again.text
    finally:
        engine.dispose()
