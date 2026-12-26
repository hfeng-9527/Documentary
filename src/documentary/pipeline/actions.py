"""你在网页上的操作：审核（收录 / 排除）、改主题、改跟踪状态、标记片源状态。

所有改动都记成 actor = manual 的状态变化。
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from documentary.core.models import Episode, EpisodeTheme, Season, Theme, Title, TitleTheme
from documentary.pipeline.prescreen import EXCLUDE, INCLUDE
from documentary.pipeline.states import (
    EXCLUDED,
    INCLUDED,
    PENDING,
    TRACKING_ZH,
    set_library,
    set_tracking,
)

MANUAL = "manual"


def include(s: Session, title: Title, *, themes: list[str] | None = None) -> None:
    if themes is not None:
        set_themes(s, title, themes)
    else:  # 没改主题就是认可现有的
        for tt in title.themes:
            tt.confirmed = True
    set_tracking(s, title, INCLUDED, reason="审核收录", actor=MANUAL)


def exclude(s: Session, title: Title, *, reason: str | None = None) -> None:
    reason = (reason or "").strip() or "审核排除"
    set_tracking(s, title, EXCLUDED, reason=reason, actor=MANUAL)


def change_tracking(s: Session, title: Title, new: str, *, reason: str | None = None) -> None:
    reason = (reason or "").strip() or f"手动改为{TRACKING_ZH.get(new, new)}"
    set_tracking(s, title, new, reason=reason, actor=MANUAL)


def set_themes(s: Session, title: Title, keys: list[str]) -> None:
    """用你选的主题替换现有主题，全部记为人工确认。"""
    themes = {t.key: t for t in s.scalars(select(Theme).where(Theme.key.in_(keys)))}
    keep = set(themes)
    for tt in list(title.themes):
        if tt.theme.key not in keep:
            title.themes.remove(tt)
        else:
            tt.confirmed = True
            keep.discard(tt.theme.key)
    for key in keys:
        if key in keep:
            title.themes.append(TitleTheme(theme_id=themes[key].id, origin=MANUAL, confirmed=True))
            keep.discard(key)


def apply_group(
    s: Session, brand_id: int | None, mode: str, *, channel_id: int | None = None
) -> dict[str, int]:
    """整组处理一个品牌或 YouTube 频道的待审核条目。

    mode：
    - all：全部收录
    - suggested：建议收录的收录、建议排除的排除、需人工留下
    - exclude_suggested：仅排除建议排除的条目，其余全部保留待审
    """
    q = select(Title).where(Title.tracking_status == PENDING)
    if channel_id is not None:
        q = q.where(Title.channel_id == channel_id)
    elif brand_id is not None:
        q = q.where(Title.brand_id == brand_id)
    else:
        q = q.where(Title.brand_id.is_(None), Title.channel_id.is_(None))
    titles = s.scalars(q).all()
    done = {"included": 0, "excluded": 0, "left": 0}
    for t in titles:
        if mode == "exclude_suggested":
            if t.screen_suggestion == EXCLUDE:
                reason = "按初筛建议排除：" + "；".join(
                    r for r in t.screen_reasons if not r.startswith("主题：")
                )
                set_tracking(s, t, EXCLUDED, reason=reason, actor=MANUAL)
                done["excluded"] += 1
            else:
                done["left"] += 1
            continue
        if mode == "all" or t.screen_suggestion == INCLUDE:
            include(s, t)
            done["included"] += 1
        elif t.screen_suggestion == EXCLUDE:
            reason = "按初筛建议排除：" + "；".join(
                r for r in t.screen_reasons if not r.startswith("主题：")
            )
            set_tracking(s, t, EXCLUDED, reason=reason, actor=MANUAL)
            done["excluded"] += 1
        else:
            done["left"] += 1
    return done


def update_zh(
    s: Session,
    title: Title,
    *,
    title_zh: str | None = None,
    overview_zh: str | None = None,
) -> None:
    """人工编辑作品中文片名/简介，锁定 zh_origin=manual（后续自动翻译/同步不覆盖）。"""
    tzh = (title_zh or "").strip() or None
    ozh = (overview_zh or "").strip() or None
    title.title_zh = tzh
    title.overview_zh = ozh
    title.zh_origin = MANUAL if (tzh or ozh) else None
    s.flush()


def mark(s: Session, obj, status: str) -> None:
    set_library(s, obj, status, actor=MANUAL)


def mark_season_episodes(s: Session, season: Season, status: str) -> None:
    for ep in season.episodes:
        set_library(s, ep, status, actor=MANUAL, reason="整季标记")


def set_episode_themes(s: Session, episode: Episode, keys: list[str]) -> None:
    """用人工选择的主题替换长青栏目单集主题，全部标记为人工确认（后续自动重筛不覆盖）。"""
    themes = {t.key: t for t in s.scalars(select(Theme).where(Theme.key.in_(keys)))}
    keep = set(themes)
    for et in list(episode.themes):
        if et.theme.key not in keep:
            episode.themes.remove(et)
        else:
            et.origin = MANUAL
            et.confirmed = True
            keep.discard(et.theme.key)
    for key in keys:
        if key in keep:
            episode.themes.append(
                EpisodeTheme(theme_id=themes[key].id, origin=MANUAL, confirmed=True)
            )
            keep.discard(key)


def mark_episodes_batch(
    s: Session, episodes: list[Episode], status: str, *, reason: str = "按主题批量标记"
) -> None:
    for ep in episodes:
        set_library(s, ep, status, actor=MANUAL, reason=reason)


def mark_title(s: Session, title: Title, status: str) -> None:
    """整部标记：系列的每一季（长青栏目的每一集），长片和视频就是它本身。"""
    if title.kind != "series":
        set_library(s, title, status, actor=MANUAL)
        return
    for se in title.seasons:
        if title.per_episode:
            for ep in se.episodes:
                set_library(s, ep, status, actor=MANUAL, reason="整部标记")
        else:
            set_library(s, se, status, actor=MANUAL, reason="整部标记")
