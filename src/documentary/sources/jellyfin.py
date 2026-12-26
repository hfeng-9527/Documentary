"""Jellyfin 只读接口客户端（source-mapping.md 第 7 节）。

固定直连（abroad=False，不走 PROXY_URL），通过请求头 Authorization 携带 API Key，
不把密钥拼入 URL，防止泄露到日志或错误输出。支持离线快照保存与读取。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from documentary.core.config import Settings
from documentary.core.http import HttpClient, SourceError
from documentary.core.raw import RawStore

INCLUDE_ITEM_TYPES = "Movie,Series,Season,Episode"
ALLOWED_ITEM_TYPES = frozenset({"Movie", "Series", "Season", "Episode"})
ITEM_FIELDS = (
    "ProviderIds,Overview,Path,ProductionYear,PremiereDate,"
    "ParentIndexNumber,IndexNumber,SeriesId,SeasonId,SeriesName,OriginalTitle,Genres"
)
PAGE_SIZE = 500
MAX_PAGES = 200  # 最多拉取 100,000 条，防异常死循环

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


class MissingJellyfinConfig(SourceError):
    fatal = True


def has_cjk(text: str | None) -> bool:
    return bool(text and _CJK_RE.search(text))


@dataclass
class JellyfinMediaItem:
    jellyfin_id: str
    item_type: str
    name: str
    original_title: str | None = None
    overview: str | None = None
    year: int | None = None
    parent_jellyfin_id: str | None = None
    season_jellyfin_id: str | None = None
    series_name: str | None = None
    season_number: int | None = None
    episode_number: int | None = None
    tmdb_id: str | None = None
    imdb_id: str | None = None
    youtube_id: str | None = None
    genres: list[str] = field(default_factory=list)
    path: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def has_external_id(self) -> bool:
        return bool(self.tmdb_id or self.imdb_id or self.youtube_id)

    @property
    def is_documentary(self) -> bool:
        return any(kw in g.lower() for g in self.genres for kw in ("documentary", "纪录", "紀錄"))


def parse_item(d: dict[str, Any]) -> JellyfinMediaItem | None:
    """将 Jellyfin /Items 返回的单条记录规范化为 JellyfinMediaItem。"""
    jid = _s(d.get("Id"))
    item_type = _s(d.get("Type"))
    if not jid or not item_type or item_type not in ALLOWED_ITEM_TYPES:
        return None
    name = _s(d.get("Name")) or jid

    raw_pids = d.get("ProviderIds")
    pids: dict[str, str] = {}
    if isinstance(raw_pids, dict):
        for k, v in raw_pids.items():
            sv = _s(v)
            if sv:
                pids[str(k).strip().lower()] = sv

    tmdb_id = pids.get("tmdb")
    imdb_id = pids.get("imdb")
    youtube_id = pids.get("youtube")
    if imdb_id and not imdb_id.lower().startswith("tt") and imdb_id.isdigit():
        imdb_id = f"tt{imdb_id}"

    year = _int(d.get("ProductionYear"))
    if year is None:
        prem = _s(d.get("PremiereDate"))
        if prem and len(prem) >= 4 and prem[:4].isdigit():
            year = int(prem[:4])

    season_number: int | None = None
    episode_number: int | None = None
    if item_type == "Season":
        season_number = _int(d.get("IndexNumber"))
    elif item_type == "Episode":
        season_number = _int(d.get("ParentIndexNumber"))
        episode_number = _int(d.get("IndexNumber"))

    if item_type in ("Season", "Episode"):
        parent_id = _s(d.get("SeriesId")) or _s(d.get("ParentId"))
    else:
        parent_id = _s(d.get("ParentId"))

    genres = [str(g).strip() for g in (d.get("Genres") or []) if str(g).strip()]
    return JellyfinMediaItem(
        jellyfin_id=jid,
        item_type=item_type,
        name=name,
        original_title=_s(d.get("OriginalTitle")),
        overview=_s(d.get("Overview")),
        year=year,
        parent_jellyfin_id=parent_id,
        season_jellyfin_id=_s(d.get("SeasonId")),
        series_name=_s(d.get("SeriesName")),
        season_number=season_number,
        episode_number=episode_number,
        tmdb_id=tmdb_id,
        imdb_id=imdb_id,
        youtube_id=youtube_id,
        genres=genres,
        path=_s(d.get("Path")),
        raw=d,
    )


class Jellyfin:
    def __init__(
        self,
        settings: Settings,
        raw: RawStore | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] | None = None,
    ):
        url = settings.jellyfin_url
        key = settings.jellyfin_api_key
        if not url:
            raise MissingJellyfinConfig(
                ".env 里缺 JELLYFIN_URL：请添加如 JELLYFIN_URL=http://your-jellyfin-host:8096"
            )
        if not key:
            raise MissingJellyfinConfig(
                ".env 里缺 JELLYFIN_API_KEY：请在 Jellyfin 后台 → API 密钥生成后写入 .env"
            )
        self.base_url = url.rstrip("/")
        extra = {"sleep": sleep} if sleep else {}
        self.http = HttpClient(
            settings,
            name="Jellyfin",
            abroad=False,  # 局域网 / Tailscale 内网直连，不走境外代理
            rate_per_sec=10.0,
            headers={"Authorization": f'MediaBrowser Token="{key}"'},
            transport=transport,
            **extra,
        )
        self.raw = raw

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> Jellyfin:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def requests(self) -> int:
        return self.http.requests

    def system_info(self) -> dict[str, Any]:
        """读取服务器基本信息并验证 API Key 权限（只读）。"""
        data = self.http.get_json(f"{self.base_url}/System/Info")
        if not isinstance(data, dict):
            raise SourceError("Jellyfin /System/Info 返回格式异常")
        info = {
            "ServerName": _s(data.get("ServerName")),
            "Version": _s(data.get("Version")),
            "Id": _s(data.get("Id")),
        }
        if self.raw:
            self.raw.put("jellyfin", "system", "info", info)
        return info

    def fetch_snapshot(
        self, *, page_size: int = PAGE_SIZE
    ) -> tuple[dict[str, Any], list[JellyfinMediaItem], list[dict[str, Any]]]:
        """分页只读拉取全部 Movie / Series / Season / Episode 条目。"""
        info = self.system_info()
        raw_items: list[dict[str, Any]] = []
        parsed: list[JellyfinMediaItem] = []
        seen_ids: set[str] = set()
        start = 0

        for _ in range(MAX_PAGES):
            data = self.http.get_json(
                f"{self.base_url}/Items",
                params={
                    "Recursive": "true",
                    "CollapseBoxSetItems": "false",
                    "IncludeItemTypes": INCLUDE_ITEM_TYPES,
                    "Fields": ITEM_FIELDS,
                    "StartIndex": start,
                    "Limit": page_size,
                    "SortBy": "SortName",
                    "SortOrder": "Ascending",
                },
            )
            if not isinstance(data, dict):
                raise SourceError("Jellyfin /Items 返回格式异常")
            batch = data.get("Items") or []
            if not batch:
                break
            for entry in batch:
                if not isinstance(entry, dict):
                    continue
                item = parse_item(entry)
                if item is None or item.jellyfin_id in seen_ids:
                    continue
                seen_ids.add(item.jellyfin_id)
                raw_items.append(entry)
                parsed.append(item)
            total = _int(data.get("TotalRecordCount"))
            start += len(batch)
            if len(batch) < page_size or (total is not None and start >= total):
                break

        if self.raw:
            self.raw.put("jellyfin", "snapshot", "latest", {"server": info, "items": raw_items})
        return info, parsed, raw_items


def save_snapshot(path: Path, server: dict[str, Any], raw_items: list[dict[str, Any]]) -> Path:
    """将拉取到的原始条目保存为离线快照 JSON（不含密钥）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"server": server, "total": len(raw_items), "items": raw_items}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_snapshot(path: Path) -> tuple[dict[str, Any], list[JellyfinMediaItem]]:
    """从本地快照 JSON 离线加载条目，供测试或演练回放。"""
    if not path.is_file():
        raise SourceError(f"找不到 Jellyfin 快照文件：{path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SourceError(f"读取 Jellyfin 快照失败：{e}") from None
    if isinstance(data, list):
        server, raw_items = {}, data
    elif isinstance(data, dict):
        server = data.get("server") if isinstance(data.get("server"), dict) else {}
        raw_items = data.get("items") or data.get("Items") or []
    else:
        raise SourceError("Jellyfin 快照格式不正确")
    items: list[JellyfinMediaItem] = []
    seen: set[str] = set()
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        item = parse_item(entry)
        if item and item.jellyfin_id not in seen:
            seen.add(item.jellyfin_id)
            items.append(item)
    return server, items


def _s(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _int(v: Any) -> int | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None
