"""IMDb 官方免费公开评分数据包（`title.ratings.tsv.gz`）流式读取客户端。

官方地址：https://datasets.imdbws.com/title.ratings.tsv.gz（每日更新，无需 API Key）。
流式逐行解析、只保留本库已存在 `imdb_id` 的评分，内存占用恒定极低。
"""

from __future__ import annotations

import gzip
import tempfile
from collections.abc import Iterable
from pathlib import Path

import httpx

from documentary.core.config import Settings
from documentary.core.http import USER_AGENT, ProxyError, SourceError
from documentary.core.logging import redact

IMDB_RATINGS_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"


def parse_ratings_lines(
    lines: Iterable[str], wanted: set[str]
) -> tuple[dict[str, tuple[float, int]], int]:
    """流式解析 IMDb title.ratings TSV，仅返回在 wanted（小写 tconst 集合）中的记录。"""
    matched: dict[str, tuple[float, int]] = {}
    scanned = 0
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("tconst"):
            continue
        scanned += 1
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        tconst = parts[0].strip().lower()
        if tconst not in wanted:
            continue
        try:
            score = float(parts[1])
            votes = int(parts[2])
        except ValueError:
            continue
        if score > 0 and votes > 0:
            matched[tconst] = (score, votes)
    return matched, scanned


def load_ratings_file(path: Path, wanted: set[str]) -> tuple[dict[str, tuple[float, int]], int]:
    """从本地 `.tsv.gz` 或 `.tsv` 文件流式读取 IMDb 评分。"""
    if not path.is_file():
        raise SourceError(f"找不到 IMDb 评分文件：{path}")
    try:
        with path.open("rb") as fh:
            magic = fh.read(2)
        if magic == b"\x1f\x8b":
            with gzip.open(path, "rt", encoding="utf-8", errors="replace") as gz:
                return parse_ratings_lines(gz, wanted)
        with path.open("r", encoding="utf-8", errors="replace") as txt:
            return parse_ratings_lines(txt, wanted)
    except OSError as e:
        raise SourceError(f"读取 IMDb 评分文件失败：{e}") from None


def fetch_ratings(
    settings: Settings,
    wanted: set[str],
    *,
    url: str = IMDB_RATINGS_URL,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 60.0,
) -> tuple[dict[str, tuple[float, int]], int]:
    """流式下载 IMDb 官方 `title.ratings.tsv.gz` 到临时文件并解析命中评分。"""
    if not wanted:
        return {}, 0
    proxy = None if transport else settings.proxy_url
    try:
        with (
            httpx.Client(
                proxy=proxy,
                timeout=timeout,
                headers={"User-Agent": USER_AGENT},
                transport=transport,
                follow_redirects=True,
            ) as client,
            client.stream("GET", url) as resp,
        ):
            if resp.status_code != 200:
                msg = f"IMDb 数据包返回 HTTP {resp.status_code}：{redact(str(resp.url))}"
                raise SourceError(msg)
            with tempfile.SpooledTemporaryFile(max_size=12 * 1024 * 1024) as buf:
                for chunk in resp.iter_bytes(65536):
                    buf.write(chunk)
                buf.seek(0)
                magic = buf.read(2)
                buf.seek(0)
                if magic == b"\x1f\x8b":
                    with gzip.open(buf, "rt", encoding="utf-8", errors="replace") as gz:
                        return parse_ratings_lines(gz, wanted)
                return parse_ratings_lines(
                    (line.decode("utf-8", errors="replace") for line in buf), wanted
                )
    except httpx.ProxyError as e:
        msg = (
            f"连不上代理 {proxy}：请确认代理软件开着，并检查 .env 的 PROXY_URL（{redact(str(e))}）"
        )
        raise ProxyError(msg) from None
    except httpx.ConnectError as e:
        if proxy:
            msg = (
                f"连不上代理 {proxy}：请确认代理软件开着，"
                f"并检查 .env 的 PROXY_URL（{redact(str(e))}）"
            )
            raise ProxyError(msg) from None
        raise SourceError(f"IMDb 数据包连接失败：{redact(str(e))}") from None
    except httpx.TimeoutException:
        raise SourceError("IMDb 数据包下载超时") from None
    except httpx.HTTPError as e:
        raise SourceError(f"IMDb 数据包下载出错：{redact(str(e))}") from None
    except OSError as e:
        raise SourceError(f"IMDb 数据包解压失败：{e}") from None
