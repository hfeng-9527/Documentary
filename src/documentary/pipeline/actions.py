"""你在网页上的操作：审核（收录 / 排除）、改主题、改跟踪状态、标记片源状态。

所有改动都记成 actor = manual 的状态变化。
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from documentary.core.models import (
    Episode,
    EpisodeTheme,
    ExternalRef,
    JellyfinItem,
    Season,
    Theme,
    Title,
    TitleTheme,
)
from documentary.pipeline.jellyfin import (
    apply_zh_from_jellyfin_episode,
    apply_zh_from_jellyfin_title,
)
from documentary.pipeline.prescreen import EXCLUDE, INCLUDE
from documentary.pipeline.states import (
    EXCLUDED,
    HAVE,
    INCLUDED,
    MISSING,
    PENDING,
    PLANNED,
    TRACKING_ZH,
    set_episode_tracking,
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
    s: Session,
    brand_id: int | None,
    mode: str,
    *,
    channel_id: int | None = None,
    title_ids: list[int] | None = None,
) -> dict[str, int]:
    """整组处理一个品牌或 YouTube 频道的待审核条目（传入 title_ids 时仅作用于当前筛选子集）。

    mode：
    - all：全部收录
    - suggested：建议收录的收录、建议排除的排除、需人工留下
    - exclude_suggested：仅排除建议排除的条目，其余全部保留待审
    """
    q = select(Title).where(Title.tracking_status == PENDING)
    if title_ids is not None:
        if not title_ids:
            return {"included": 0, "excluded": 0, "left": 0}
        q = q.where(Title.id.in_(title_ids))
    elif channel_id is not None:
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


def update_episode_zh(
    s: Session,
    episode: Episode,
    *,
    name_zh: str | None = None,
    overview_zh: str | None = None,
) -> None:
    """人工编辑单集中文名/简介，锁定 zh_origin=manual（后续自动同步/翻译不覆盖）。"""
    nzh = (name_zh or "").strip() or None
    ozh = (overview_zh or "").strip() or None
    episode.name_zh = nzh
    episode.overview_zh = ozh
    episode.zh_origin = MANUAL if (nzh or ozh) else None
    s.flush()


def _upsert_jellyfin_ref(
    s: Session, jellyfin_id: str, entity_type: str, entity_id: int, method: str = MANUAL
) -> None:
    ref = s.scalar(
        select(ExternalRef).where(
            ExternalRef.source == "jellyfin", ExternalRef.external_id == jellyfin_id
        )
    )
    if ref is None:
        s.add(
            ExternalRef(
                entity_type=entity_type,
                entity_id=entity_id,
                source="jellyfin",
                external_id=jellyfin_id,
                match_method=method,
            )
        )
    else:
        ref.entity_type = entity_type
        ref.entity_id = entity_id
        ref.match_method = method


def bind_jellyfin_item(
    s: Session,
    item: JellyfinItem,
    title: Title,
    *,
    season_number: int | None = None,
    episode_number: int | None = None,
) -> None:
    """人工将无编号 Jellyfin 条目绑定到指定作品（可选季/集），记忆绑定并同步收录/入库/中文。"""
    reason = "Jellyfin 未匹配手工绑定"
    item.ignored = False
    item.match_method = MANUAL

    eff_season = season_number if season_number is not None else item.season_number
    eff_episode = episode_number if episode_number is not None else item.episode_number
    if eff_season is None and len(title.seasons) == 1 and item.item_type in ("Season", "Episode"):
        eff_season = title.seasons[0].season_number

    target_se = (
        next((se for se in title.seasons if se.season_number == eff_season), None)
        if eff_season is not None
        else None
    )
    target_ep = (
        next((ep for ep in target_se.episodes if ep.episode_number == eff_episode), None)
        if (target_se is not None and eff_episode is not None)
        else None
    )

    if title.tracking_status != INCLUDED:
        set_tracking(s, title, INCLUDED, reason=reason, actor=MANUAL)

    if target_ep is not None and (item.item_type == "Episode" or episode_number is not None):
        item.entity_type = "episode"
        item.entity_id = target_ep.id
        _upsert_jellyfin_ref(s, item.jellyfin_id, "episode", target_ep.id, MANUAL)
        if title.per_episode:
            set_episode_tracking(s, target_ep, INCLUDED, reason=reason, actor=MANUAL)
            set_library(s, target_ep, HAVE, actor=MANUAL, reason=reason)
        elif target_se is not None:
            set_library(s, target_se, HAVE, actor=MANUAL, reason=reason)
        apply_zh_from_jellyfin_episode(target_ep, item.name, item.overview)
    elif target_se is not None and (
        item.item_type in ("Season", "Episode") or season_number is not None
    ):
        item.entity_type = "season"
        item.entity_id = target_se.id
        _upsert_jellyfin_ref(s, item.jellyfin_id, "season", target_se.id, MANUAL)
        if not title.per_episode:
            set_library(s, target_se, HAVE, actor=MANUAL, reason=reason)
    else:
        item.entity_type = "title"
        item.entity_id = title.id
        _upsert_jellyfin_ref(s, item.jellyfin_id, "title", title.id, MANUAL)
        apply_zh_from_jellyfin_title(title, item.name, item.overview)
        if title.kind != "series":
            set_library(s, title, HAVE, actor=MANUAL, reason=reason)
        else:
            # 若绑定的是 Series，顺带把库内已缓存的子季/子集立刻级联对齐
            children = list(
                s.scalars(
                    select(JellyfinItem).where(
                        JellyfinItem.parent_jellyfin_id == item.jellyfin_id,
                        JellyfinItem.present.is_(True),
                        JellyfinItem.ignored.is_(False),
                    )
                )
            )
            seasons_map = {se.season_number: se for se in title.seasons}
            matched_any_child = False
            for ch in children:
                ch_se_num = ch.season_number
                if ch_se_num is None and len(title.seasons) == 1:
                    ch_se_num = title.seasons[0].season_number
                se = seasons_map.get(ch_se_num) if ch_se_num is not None else None
                if se is None:
                    continue
                if ch.item_type == "Episode" and ch.episode_number is not None:
                    ep = next(
                        (e for e in se.episodes if e.episode_number == ch.episode_number), None
                    )
                    if ep is not None:
                        ch.entity_type = "episode"
                        ch.entity_id = ep.id
                        ch.match_method = "parent"
                        _upsert_jellyfin_ref(s, ch.jellyfin_id, "episode", ep.id, "id")
                        if title.per_episode:
                            set_episode_tracking(s, ep, INCLUDED, reason=reason, actor=MANUAL)
                            set_library(s, ep, HAVE, actor=MANUAL, reason=reason)
                        else:
                            set_library(s, se, HAVE, actor=MANUAL, reason=reason)
                        apply_zh_from_jellyfin_episode(ep, ch.name, ch.overview)
                        matched_any_child = True
                        continue
                ch.entity_type = "season"
                ch.entity_id = se.id
                ch.match_method = "parent"
                _upsert_jellyfin_ref(s, ch.jellyfin_id, "season", se.id, "id")
                if not title.per_episode:
                    set_library(s, se, HAVE, actor=MANUAL, reason=reason)
                matched_any_child = True
            if not matched_any_child and not title.per_episode and len(title.seasons) == 1:
                set_library(s, title.seasons[0], HAVE, actor=MANUAL, reason=reason)
    s.flush()


def ignore_jellyfin_item(s: Session, item: JellyfinItem, *, ignored: bool = True) -> None:
    """将无编号 Jellyfin 条目标记为忽略（或取消忽略），后续同步自动记住。"""
    item.ignored = ignored
    if ignored:
        item.entity_type = None
        item.entity_id = None
        item.match_method = None
        ref = s.scalar(
            select(ExternalRef).where(
                ExternalRef.source == "jellyfin", ExternalRef.external_id == item.jellyfin_id
            )
        )
        if ref is not None:
            s.delete(ref)
    s.flush()


def unbind_jellyfin_item(s: Session, item: JellyfinItem) -> None:
    """解除 Jellyfin 条目的手工绑定，使其回到未匹配列表（不自动删除已有片源状态）。"""
    item.entity_type = None
    item.entity_id = None
    item.match_method = None
    item.ignored = False
    ref = s.scalar(
        select(ExternalRef).where(
            ExternalRef.source == "jellyfin", ExternalRef.external_id == item.jellyfin_id
        )
    )
    if ref is not None:
        s.delete(ref)
    s.flush()


def include_episode(s: Session, episode: Episode, *, reason: str | None = None) -> None:
    set_episode_tracking(
        s, episode, INCLUDED, reason=(reason or "").strip() or "单集收录", actor=MANUAL
    )


def exclude_episode(s: Session, episode: Episode, *, reason: str | None = None) -> None:
    set_episode_tracking(
        s, episode, EXCLUDED, reason=(reason or "").strip() or "单集排除", actor=MANUAL
    )
    if episode.library_status == PLANNED:
        set_library(s, episode, MISSING, actor=MANUAL, reason="排除单集同步清除计划中")


def change_episode_tracking(
    s: Session, episode: Episode, new: str, *, reason: str | None = None
) -> None:
    if new == INCLUDED:
        include_episode(s, episode, reason=reason)
    elif new == EXCLUDED:
        exclude_episode(s, episode, reason=reason)
    elif new == PENDING:
        set_episode_tracking(
            s, episode, PENDING, reason=(reason or "").strip() or "退回待审核", actor=MANUAL
        )
    else:
        raise ValueError(f"单集跟踪状态只能是 pending / included / excluded：{new}")


def batch_episode_tracking(
    s: Session, episodes: list[Episode], new: str, *, reason: str | None = None
) -> None:
    for ep in episodes:
        change_episode_tracking(s, ep, new, reason=reason)


def mark(s: Session, obj, status: str) -> None:
    if isinstance(obj, Episode) and status in (PLANNED, HAVE):
        se = obj.season
        if se and se.title and se.title.per_episode and obj.tracking_status != INCLUDED:
            set_episode_tracking(s, obj, INCLUDED, reason="标记片源自动收录", actor=MANUAL)
    set_library(s, obj, status, actor=MANUAL)


def mark_season_episodes(s: Session, season: Season, status: str) -> None:
    per_ep = bool(season.title and season.title.per_episode)
    for ep in season.episodes:
        if per_ep and status in (PLANNED, HAVE) and ep.tracking_status != INCLUDED:
            set_episode_tracking(s, ep, INCLUDED, reason="整季标记自动收录", actor=MANUAL)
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
        if status in (PLANNED, HAVE) and ep.tracking_status != INCLUDED:
            se = ep.season
            if se and se.title and se.title.per_episode:
                set_episode_tracking(s, ep, INCLUDED, reason=f"{reason}自动收录", actor=MANUAL)
        set_library(s, ep, status, actor=MANUAL, reason=reason)


def mark_title(s: Session, title: Title, status: str) -> None:
    """整部标记：系列的每一季（按集系列的每一集），长片和视频就是它本身。"""
    if title.kind != "series":
        set_library(s, title, status, actor=MANUAL)
        return
    for se in title.seasons:
        if title.per_episode:
            for ep in se.episodes:
                if status in (PLANNED, HAVE) and ep.tracking_status != INCLUDED:
                    set_episode_tracking(s, ep, INCLUDED, reason="整部标记自动收录", actor=MANUAL)
                set_library(s, ep, status, actor=MANUAL, reason="整部标记")
        else:
            set_library(s, se, status, actor=MANUAL, reason="整部标记")
