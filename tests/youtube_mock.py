"""假的 YouTube Data API v3：覆盖 channels / playlistItems（含分页）/ videos / 配额与密钥错误。"""

from __future__ import annotations

import httpx

YT_KEY = "AIzaFakeYoutubeKeyForOfflineTests123456"

CHANNELS = {
    "UCHnyfMqiRRG1u-2MsSQLbXA": "UUHnyfMqiRRG1u-2MsSQLbXA",  # Veritasium
    "UCdp4_l1vPmpN-gDbUwhaRUQ": "UUdp4_l1vPmpN-gDbUwhaRUQ",  # Branch Education
    "UCY1kMZp36IQSyNx_9h4mpCg": "UUY1kMZp36IQSyNx_9h4mpCg",  # Mark Rober
    "UCMOqf8ab-42UUQIdVoKwjlQ": "UUMOqf8ab-42UUQIdVoKwjlQ",  # Practical Engineering
}

PLAYLIST_PAGES = {
    ("UUHnyfMqiRRG1u-2MsSQLbXA", None): {
        "nextPageToken": "p2",
        "items": [
            {
                "contentDetails": {
                    "videoId": "vid_quantum",
                    "videoPublishedAt": "2025-02-10T15:00:00Z",
                },
                "snippet": {"publishedAt": "2025-02-10T15:00:00Z"},
            },
            {
                "contentDetails": {
                    "videoId": "vid_short",
                    "videoPublishedAt": "2025-01-15T12:00:00Z",
                },
                "snippet": {"publishedAt": "2025-01-15T12:00:00Z"},
            },
            {
                "contentDetails": {
                    "videoId": "vid_live",
                    "videoPublishedAt": "2025-01-10T12:00:00Z",
                },
                "snippet": {"publishedAt": "2025-01-10T12:00:00Z"},
            },
        ],
    },
    ("UUHnyfMqiRRG1u-2MsSQLbXA", "p2"): {
        "items": [
            {
                "contentDetails": {
                    "videoId": "vid_politics",
                    "videoPublishedAt": "2024-08-01T10:00:00Z",
                },
                "snippet": {"publishedAt": "2024-08-01T10:00:00Z"},
            },
            {
                "contentDetails": {
                    "videoId": "vid_old_2008",
                    "videoPublishedAt": "2008-05-01T10:00:00Z",
                },
                "snippet": {"publishedAt": "2008-05-01T10:00:00Z"},
            },
        ],
    },
    ("UUdp4_l1vPmpN-gDbUwhaRUQ", None): {
        "items": [
            {
                "contentDetails": {
                    "videoId": "vid_cpu_3d",
                    "videoPublishedAt": "2025-03-01T14:00:00Z",
                },
                "snippet": {"publishedAt": "2025-03-01T14:00:00Z"},
            },
        ],
    },
    ("UUY1kMZp36IQSyNx_9h4mpCg", None): {
        "items": [
            {
                "contentDetails": {
                    "videoId": "vid_glitter",
                    "videoPublishedAt": "2024-12-20T16:00:00Z",
                },
                "snippet": {"publishedAt": "2024-12-20T16:00:00Z"},
            },
        ],
    },
    ("UUMOqf8ab-42UUQIdVoKwjlQ", None): {
        "items": [
            {
                "contentDetails": {
                    "videoId": "vid_dam",
                    "videoPublishedAt": "2024-11-12T13:00:00Z",
                },
                "snippet": {"publishedAt": "2024-11-12T13:00:00Z"},
            },
        ],
    },
}

VIDEOS = {
    "vid_quantum": {
        "id": "vid_quantum",
        "snippet": {
            "title": "Why Quantum Mechanics Is Even Weirder Than You Think",
            "description": "An exploration of quantum physics and entanglement.",
            "publishedAt": "2025-02-10T15:00:00Z",
            "categoryId": "27",
            "defaultAudioLanguage": "en-US",
            "liveBroadcastContent": "none",
            "tags": ["physics", "quantum"],
            "thumbnails": {"high": {"url": "https://i.ytimg.com/vi/vid_quantum/hqdefault.jpg"}},
        },
        "contentDetails": {"duration": "PT24M15S"},
        "statistics": {"viewCount": "5400000", "likeCount": "210000"},
    },
    "vid_short": {
        "id": "vid_short",
        "snippet": {
            "title": "Quick 9-Minute Experiment",
            "description": "Short clip under 10 minutes.",
            "publishedAt": "2025-01-15T12:00:00Z",
            "categoryId": "28",
            "liveBroadcastContent": "none",
        },
        "contentDetails": {"duration": "PT9M59S"},
        "statistics": {"viewCount": "900000", "likeCount": "40000"},
    },
    "vid_live": {
        "id": "vid_live",
        "snippet": {
            "title": "Upcoming Science Q&A Stream",
            "description": "Live stream.",
            "publishedAt": "2025-01-10T12:00:00Z",
            "categoryId": "28",
            "liveBroadcastContent": "upcoming",
        },
        "contentDetails": {"duration": "PT45M"},
        "statistics": {"viewCount": "0"},
    },
    "vid_politics": {
        "id": "vid_politics",
        "snippet": {
            "title": "How Election Polls Work",
            "description": "Discussing election modeling.",
            "publishedAt": "2024-08-01T10:00:00Z",
            "categoryId": "25",
            "liveBroadcastContent": "none",
            "thumbnails": {"medium": {"url": "https://i.ytimg.com/vi/vid_politics/mqdefault.jpg"}},
        },
        "contentDetails": {"duration": "PT18M10S"},
        "statistics": {"viewCount": "1200000", "likeCount": "50000"},
    },
    "vid_cpu_3d": {
        "id": "vid_cpu_3d",
        "snippet": {
            "title": "How Do Computer Chips Work? 3D Animation",
            "description": "Deep 3D animation of CPU transistors and semiconductor logic.",
            "publishedAt": "2025-03-01T14:00:00Z",
            "categoryId": "28",
            "defaultAudioLanguage": "en",
            "liveBroadcastContent": "none",
            "thumbnails": {"high": {"url": "https://i.ytimg.com/vi/vid_cpu_3d/hqdefault.jpg"}},
        },
        "contentDetails": {"duration": "PT28M40S"},
        "statistics": {"viewCount": "3100000", "likeCount": "145000"},
    },
    "vid_glitter": {
        "id": "vid_glitter",
        "snippet": {
            "title": "Engineering the World's Largest Nerf Blaster",
            "description": "Building a giant engineering project with pneumatic valves.",
            "publishedAt": "2024-12-20T16:00:00Z",
            "categoryId": "28",
            "liveBroadcastContent": "none",
            "thumbnails": {"high": {"url": "https://i.ytimg.com/vi/vid_glitter/hqdefault.jpg"}},
        },
        "contentDetails": {"duration": "PT15M00S"},
        "statistics": {"viewCount": "12500000", "likeCount": "520000"},
    },
    "vid_dam": {
        "id": "vid_dam",
        "snippet": {
            "title": "How Concrete Dams Hold Back Millions of Tons of Water",
            "description": "Civil engineering breakdown of arch dams and spillways.",
            "publishedAt": "2024-11-12T13:00:00Z",
            "categoryId": "28",
            "liveBroadcastContent": "none",
            "thumbnails": {"high": {"url": "https://i.ytimg.com/vi/vid_dam/hqdefault.jpg"}},
        },
        "contentDetails": {"duration": "PT16M30S"},
        "statistics": {"viewCount": "2200000", "likeCount": "88000"},
    },
}


class FakeYoutube:
    def __init__(self, *, key: str = YT_KEY, quota_exceeded: bool = False):
        self.key = key
        self.quota_exceeded = quota_exceeded
        self.calls: list[str] = []
        self.fail: dict[str, int] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/youtube/v3")
        params = request.url.params
        self.calls.append(path)

        if self.quota_exceeded:
            return httpx.Response(
                403,
                json={
                    "error": {
                        "code": 403,
                        "message": "You have exceeded your YouTube API quota.",
                        "errors": [{"reason": "quotaExceeded"}],
                    }
                },
            )
        if params.get("key") != self.key:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "code": 400,
                        "message": "API key not valid. Please pass a valid API key.",
                        "errors": [{"reason": "keyInvalid"}],
                    }
                },
            )
        for frag, code in self.fail.items():
            if frag in str(request.url):
                return httpx.Response(code, json={"error": {"message": "fake yt error"}})

        if path == "/channels":
            cid = params.get("id")
            uploads = CHANNELS.get(cid)
            if not uploads:
                return httpx.Response(200, json={"items": []})
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": cid,
                            "contentDetails": {"relatedPlaylists": {"uploads": uploads}},
                        }
                    ]
                },
            )

        if path == "/playlistItems":
            pid = params.get("playlistId")
            token = params.get("pageToken")
            page = PLAYLIST_PAGES.get((pid, token), {"items": []})
            return httpx.Response(200, json=page)

        if path == "/videos":
            ids = (params.get("id") or "").split(",")
            items = [VIDEOS[i] for i in ids if i in VIDEOS]
            return httpx.Response(200, json={"items": items})

        return httpx.Response(404, json={"error": {"message": "not found"}})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)
