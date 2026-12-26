"""离线 Jellyfin httpx.MockTransport，用于测试客户端、同步管线与分页。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "jellyfin"
JF_URL = "http://jellyfin.test:8096"
JF_KEY = "test_jf_readonly_key_0001"


class FakeJellyfin(httpx.BaseTransport):
    def __init__(
        self,
        *,
        items: list[dict[str, Any]] | None = None,
        server_info: dict[str, Any] | None = None,
        expected_key: str = JF_KEY,
        page_cap: int | None = None,
    ):
        self.expected_key = expected_key
        self.server_info = (
            server_info
            if server_info is not None
            else json.loads((FIXTURE_DIR / "system_info.json").read_text(encoding="utf-8"))
        )
        if items is not None:
            self.items = list(items)
        else:
            raw = json.loads((FIXTURE_DIR / "items.json").read_text(encoding="utf-8"))
            self.items = list(raw["Items"])
        self.page_cap = page_cap
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        auth = request.headers.get("Authorization", "")
        if f'Token="{self.expected_key}"' not in auth:
            return httpx.Response(401, json={"error": "Unauthorized"}, request=request)

        path = request.url.path.rstrip("/")
        if path == "/System/Info":
            return httpx.Response(200, json=self.server_info, request=request)
        if path == "/Items":
            assert request.url.params.get("CollapseBoxSetItems") == "false"
            start = int(request.url.params.get("StartIndex", "0"))
            limit = int(request.url.params.get("Limit", "500"))
            if self.page_cap is not None:
                limit = min(limit, self.page_cap)
            chunk = self.items[start : start + limit]
            return httpx.Response(
                200,
                json={"TotalRecordCount": len(self.items), "Items": chunk},
                request=request,
            )
        return httpx.Response(404, json={"error": "Not found"}, request=request)
