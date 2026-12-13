import json
import unittest
from tempfile import TemporaryDirectory

import httpx

from analytics.providers import Provider
from analytics.storage import Store
from analytics.youtube_reporting import collect_daily_video_reports


class YouTubeReportingTest(unittest.TestCase):
    def test_creates_job_once_and_replaces_report_on_revision(self):
        counts = {"create": 0, "download": 0}
        revision = 0

        def respond(request):
            self.assertEqual(request.headers["Authorization"], "Bearer test-token")
            path = request.url.path
            if path == "/v1/jobs" and request.method == "GET":
                return httpx.Response(200, json={"jobs": [
                    {"id": "job", "reportTypeId": "channel_basic_a3"},
                ] if counts["create"] else []})
            if path == "/v1/jobs" and request.method == "POST":
                counts["create"] += 1
                self.assertEqual(json.loads(request.content)["reportTypeId"], "channel_basic_a3")
                return httpx.Response(200, json={"id": "job"})
            if path == "/v1/jobs/job/reports":
                return httpx.Response(200, json={"reports": [{
                    "id": f"report-{revision}",
                    "startTime": "2026-12-10T08:00:00Z",
                    "createTime": f"2026-12-{11 + revision}T08:00:00Z",
                    "downloadUrl": f"https://youtubereporting.googleapis.com/v1/media/report-{revision}",
                }]})
            self.assertEqual(path, f"/v1/media/report-{revision}")
            counts["download"] += 1
            return httpx.Response(200, text="date,channel_id,video_id,views,country_code\n"
                                  f"20261210,UC1,old,{5 + revision},US\n"
                                  "20261210,UC1,old,3,CA\n")

        with TemporaryDirectory() as folder, httpx.Client(transport=httpx.MockTransport(respond)) as client:
            store = Store(folder)
            provider = Provider(client, "youtube")
            provider.youtube_token = "test-token"
            observed = "2026-12-12T15:00:00+00:00"
            store.save("youtube", "UC1", "My Channel", {}, [{
                "id": "old", "title": "Old video", "published": "2026-08-01T00:00:00+00:00",
                "link": None, "kind": "video", "metrics": {},
            }], [], observed)
            fetch = lambda: collect_daily_video_reports(provider, store, "UC1", observed)
            self.assertFalse(fetch())
            self.assertTrue(fetch())
            self.assertEqual(store.youtube_older_activity()[0]["views"], 8)
            self.assertTrue(fetch())
            self.assertEqual(counts, {"create": 1, "download": 1})
            revision = 1
            self.assertTrue(fetch())
            self.assertEqual(store.youtube_older_activity()[0]["views"], 9)
            self.assertEqual(counts, {"create": 1, "download": 2})

