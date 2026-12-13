import unittest
from datetime import UTC, datetime
from unittest.mock import patch

import httpx

from analytics.providers import PLATFORMS, Provider


class ProviderContractTest(unittest.TestCase):
    def test_collectors_map_endpoint_payloads(self):
        now = datetime.now(UTC)
        iso = now.isoformat()
        epoch = int(now.timestamp())
        config = {key: value for fields in PLATFORMS.values()
                  for key, value in zip(fields, ["1234", "token", "refresh"])}
        config.update(BEEHIIV_PUBLICATION_ID="pub_test", YOUTUBE_HISTORY_START="2026-01-01")

        def response(request):
            path = request.url.path.rstrip("/")
            self.assertNotIn("token", request.url.params)
            if path == "/token":
                payload = {"access_token": "test"}
            elif path.endswith("/channels"):
                payload = {"items": [{"id": "UC1", "snippet": {"title": "Channel", "publishedAt": iso},
                                     "statistics": {"subscriberCount": "20"},
                                     "contentDetails": {"relatedPlaylists": {"uploads": "playlist"}}}]}
            elif path.endswith("/playlistItems"):
                payload = {"items": [{"contentDetails": {"videoId": "1"}}]}
            elif path.endswith("/youtube/v3/videos"):
                payload = {"items": [{"id": "1", "snippet": {"title": "Video", "publishedAt": iso},
                                     "statistics": {"viewCount": "0"}}]}
            elif path.endswith("/reports"):
                payload = {"columnHeaders": [{"name": "day"}, {"name": "views"}],
                           "rows": [["2026-01-01", 4]]}
            elif path.endswith("/posts") and request.url.host == "api.beehiiv.com":
                payload = {"data": [{"id": "1", "title": "Issue", "publish_date": epoch,
                                     "stats": {"web": {"views": 0}}}], "total_pages": 1}
            elif path.endswith("/pub_test"):
                payload = {"data": {"name": "Publication", "stats": {"active_subscriptions": 20}}}
            elif path.endswith("/media"):
                payload = {"data": [{"id": "1", "timestamp": iso, "like_count": 0}]}
            elif path.endswith("/posts"):
                payload = {"data": [{"id": "1", "created_time": iso, "shares": {"count": 0}}]}
            elif path.endswith("/insights"):
                payload = {"data": [{"name": "views", "values": [{"value": 0}]}]}
            elif path.endswith("/1234"):
                payload = {"name": "Page", "username": "Profile", "followers_count": 20}
            else:
                self.fail(f"Unexpected request path {path}")
            return httpx.Response(200, json=payload)

        fields = {"youtube": "views", "instagram": "views", "facebook": "shares",
                  "beehiiv": "web_views"}
        with patch.dict("os.environ", config, clear=True):
            with httpx.Client(transport=httpx.MockTransport(response)) as client:
                for platform, metric in fields.items():
                    with self.subTest(platform=platform):
                        provider = Provider(client, platform)
                        _, _, account, posts, history = provider.collect(iso, True, False)
                        self.assertEqual(account["audience"], 20)
                        item, = posts
                        self.assertEqual(item["metrics"][metric], 0)
                        self.assertNotIn("saves", item["metrics"])
                        if platform == "youtube":
                            self.assertEqual(history()[0]["views"], 4)
