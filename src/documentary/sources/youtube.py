"""YouTube Data API v3：按频道上传列表极省配额拉取视频详情（source-mapping.md 第 4 节）。

调用链路（全部 1 unit/次，绝不用 100 units 的 search.list）：
1. channels.list(part=contentDetails,snippet) → 拿 uploads_playlist_id（存库复用）
2. playlistItems.list(maxResults=50) → 按发布时间倒序翻页，早于 since 即停
3. videos.list(每批 50 条) → 拿时长、播放量、分类、缩略图并存 raw.db
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from documentary.core.config import Settings
from documentary.core.http import HttpClient, NotFound, SourceError
from documentary.core.raw import RawStore

BASE = "https://www.googleapis.com/youtube/v3"
BATCH_SIZE = 50
MAX_PAGES = 200  # 单频道最多翻 10,000 条，防异常死循环

_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


class MissingKey(SourceError):
    fatal = True


@dataclass
class YoutubeVideoItem:
    video_id: str
    title: str
    description: str | None = None
    published_at: datetime | None = None
    duration_sec: int | None = None
    view_count: int | None = None
    like_count: int | None = None
    category_id: str | None = None
    default_audio_language: str | None = None
    live_broadcast_content: str | None = None
    thumbnail_url: str | None = None
    tags: list[str] = field(default_factory=list)


class Youtube:
    def __init__(
        self,
        settings: Settings,
        raw: RawStore | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] | None = None,
    ):
        key = settings.youtube_api_key
        if not key:
            raise MissingKey(
                ".env 里缺 YOUTUBE_API_KEY：在项目文件夹的 .env 里加一行 YOUTUBE_API_KEY=你的key"
            )
        self._key = key
        extra = {"sleep": sleep} if sleep else {}
        self.http = HttpClient(settings, name="YouTube", abroad=True, transport=transport, **extra)
        self.raw = raw

    def close(self) -> None:
        self.http.close()

    @property
    def requests(self) -> int:
        return self.http.requests

    def _get(self, path: str, **params: Any) -> Any:
        return self.http.get_json(f"{BASE}{path}", {"key": self._key, **params})

    def uploads_playlist(self, channel_id: str) -> str:
        """查频道的上传列表编号（1 unit）。"""
        data = self._get("/channels", part="contentDetails,snippet", id=channel_id)
        items = data.get("items") or []
        if not items:
            raise NotFound(f"YouTube 找不到频道：{channel_id}")
        item = items[0]
        if self.raw:
            self.raw.put("youtube", "channel", channel_id, item)
        uploads = ((item.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")
        if not uploads:
            raise NotFound(f"YouTube 频道 {channel_id} 没有 uploads 列表")
        return str(uploads)

    def playlist_video_ids(self, playlist_id: str, *, since: datetime | None = None) -> list[str]:
        """按发布时间倒序拉取上传列表里的视频 ID；翻到整页早于 since 时停止。"""
        out: list[str] = []
        seen: set[str] = set()
        page_token: str | None = None
        for _ in range(MAX_PAGES):
            params: dict[str, Any] = {
                "part": "snippet,contentDetails",
                "playlistId": playlist_id,
                "maxResults": BATCH_SIZE,
            }
            if page_token:
                params["pageToken"] = page_token
            data = self._get("/playlistItems", **params)
            items = data.get("items") or []
            if not items:
                break
            reached_older = False
            for item in items:
                cd = item.get("contentDetails") or {}
                sn = item.get("snippet") or {}
                vid = _s(cd.get("videoId")) or _s((sn.get("resourceId") or {}).get("videoId"))
                pub = _dt(cd.get("videoPublishedAt") or sn.get("publishedAt"))
                if since and pub and pub < since:
                    reached_older = True
                    continue
                if vid and vid not in seen:
                    seen.add(vid)
                    out.append(vid)
            page_token = data.get("nextPageToken")
            if reached_older or not page_token:
                break
        return out

    def videos(self, video_ids: list[str]) -> list[YoutubeVideoItem]:
        """按每批 50 条批量取视频详情、时长与统计。"""
        out: list[YoutubeVideoItem] = []
        for i in range(0, len(video_ids), BATCH_SIZE):
            batch = video_ids[i : i + BATCH_SIZE]
            data = self._get(
                "/videos",
                part="snippet,contentDetails,statistics",
                id=",".join(batch),
            )
            for item in data.get("items") or []:
                vid = _s(item.get("id"))
                if not vid:
                    continue
                if self.raw:
                    self.raw.put("youtube", "video", vid, item)
                out.append(parse_video(item))
        return out


def parse_video(d: dict[str, Any]) -> YoutubeVideoItem:
    sn = d.get("snippet") or {}
    cd = d.get("contentDetails") or {}
    st = d.get("statistics") or {}
    thumbs = sn.get("thumbnails") or {}
    thumb = None
    for size in ("maxres", "standard", "high", "medium", "default"):
        url = _s((thumbs.get(size) or {}).get("url"))
        if url:
            thumb = url
            break
    lang = _s(sn.get("defaultAudioLanguage")) or _s(sn.get("defaultLanguage"))
    if lang and "-" in lang:
        lang = lang.split("-", 1)[0].lower()
    elif lang:
        lang = lang.lower()
    return YoutubeVideoItem(
        video_id=str(d["id"]),
        title=_s(sn.get("title")) or "",
        description=_s(sn.get("description")),
        published_at=_dt(sn.get("publishedAt")),
        duration_sec=parse_iso_duration(cd.get("duration")),
        view_count=_int(st.get("viewCount")),
        like_count=_int(st.get("likeCount")),
        category_id=_s(sn.get("categoryId")),
        default_audio_language=lang,
        live_broadcast_content=_s(sn.get("liveBroadcastContent")),
        thumbnail_url=thumb,
        tags=[t for t in (sn.get("tags") or []) if isinstance(t, str) and t.strip()],
    )


def parse_iso_duration(text: str | None) -> int | None:
    """解析 YouTube ISO 8601 时长（如 PT1H12M30S → 4350 秒）。"""
    if not text or not isinstance(text, str):
        return None
    m = _DURATION_RE.match(text.strip())
    if not m or not any(m.groups()):
        return None
    days = int(m.group("days") or 0)
    hours = int(m.group("hours") or 0)
    minutes = int(m.group("minutes") or 0)
    seconds = int(m.group("seconds") or 0)
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def has_cjk(text: str | None) -> bool:
    return bool(text and _CJK_RE.search(text))


def _s(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _int(v: Any) -> int | None:
    try:
        return int(v) if v is not None else None
    except (ValueError, TypeError):
        return None


def _dt(v: Any) -> datetime | None:
    if not v or not isinstance(v, str):
        return None
    try:
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None
