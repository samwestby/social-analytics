import hashlib
import json
import os
import socket
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import httpx

from analytics.collector import Collector
from analytics.storage import Store
from analytics.tiktok_oauth import SCOPES, receive_code, save_tokens


def token_payload(suffix, lifetime):
    return {
        "access_token": f"access-{suffix}", "refresh_token": f"refresh-{suffix}",
        "open_id": "sandbox-user", "scope": ",".join(SCOPES),
        "expires_in": lifetime, "refresh_expires_in": 7200,
    }


class TikTokTest(unittest.TestCase):
    def test_desktop_pkce_and_callback_reject_wrong_state(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        redirect = f"http://localhost:{port}/callback"
        verifier = "a" * 64

        def simulate_browser(url):
            params = parse_qs(urlsplit(url).query)
            self.assertEqual(params["code_challenge"], [hashlib.sha256(verifier.encode()).hexdigest()])
            self.assertEqual(params["code_challenge_method"], ["S256"])
            self.assertEqual(params["scope"], [",".join(SCOPES)])
            self.assertEqual(params["redirect_uri"], [redirect])

            def reply():
                with httpx.Client(timeout=4, trust_env=False) as client:
                    wrong = client.get(redirect, params={"code": "wrong", "state": "forged"})
                    right = client.get(redirect, params={"code": "code+/=", "state": params["state"][0]})
                return wrong.status_code, right.status_code

            callbacks.append(pool.submit(reply))
            return True

        callbacks = []
        with ThreadPoolExecutor() as pool, patch("analytics.tiktok_oauth.webbrowser.open", simulate_browser):
            self.assertEqual(receive_code("test-key", redirect, verifier), "code+/=")
            self.assertEqual(callbacks[0].result(timeout=4), (400, 200))

    def test_rotated_credentials_pagination_and_snapshots(self):
        env = {"TIKTOK_CLIENT_ID": "test-key", "TIKTOK_CLIENT_SECRET": "test-secret"}
        now = datetime.now(UTC)
        pages = []
        refreshes = []

        def respond(request):
            self.assertEqual(request.url.host, "open.tiktokapis.com")
            if request.url.path == "/v2/oauth/token/":
                form = parse_qs(request.content.decode())
                self.assertEqual(form["client_key"], ["test-key"])
                self.assertEqual(form["client_secret"], ["test-secret"])
                self.assertEqual(form["grant_type"], ["refresh_token"])
                refreshes.append(form["refresh_token"][0])
                return httpx.Response(200, json=token_payload(len(refreshes), 3600))

            self.assertEqual(request.headers["Authorization"], "Bearer access-1")
            if request.url.path == "/v2/user/info/":
                self.assertEqual(request.method, "GET")
                data = {"user": {"open_id": "sandbox-user", "display_name": "Sandbox",
                                 "follower_count": 12, "following_count": 0,
                                 "likes_count": 99, "video_count": 2}}
            else:
                self.assertEqual(request.url.path, "/v2/video/list/")
                self.assertEqual(request.method, "POST")
                body = json.loads(request.content)
                self.assertEqual(body["max_count"], 20)
                pages.append(body.get("cursor"))
                older = "cursor" in body
                data = {"videos": [{
                    "id": "old" if older else "new", "title": "Title",
                    "video_description": "Full caption",
                    "create_time": int((now - timedelta(days=60 if older else 1)).timestamp()),
                    "view_count": 150, "like_count": 3, "comment_count": 0, "share_count": 1,
                }], "has_more": not older, "cursor": 123}
            return httpx.Response(200, json={"data": data, "error": {"code": "ok"}})

        with patch.dict(os.environ, env), TemporaryDirectory() as temp:
            file = Path(temp) / "tiktok-oauth.json"
            save_tokens(file, token_payload("old", -1))
            store = Store(temp)
            collector = Collector(store, ZoneInfo("America/New_York"))
            with httpx.Client(transport=httpx.MockTransport(respond)) as client:
                collector.collect_one(client, "tiktok", now, True, False, {})
                collector.collect_one(client, "tiktok", now + timedelta(hours=1), False, False, {})
            self.assertEqual(store.run_info("tiktok")["last"]["status"], "ok")
            self.assertEqual(pages, [None, 123, None, 123])
            self.assertEqual(refreshes, ["refresh-old"])
            self.assertEqual(json.loads(file.read_text())["refresh_token"], "refresh-1")
            rows = store.content("tiktok")
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["description"], "Full caption")
            self.assertEqual(rows[0]["metrics"], {"views": 150, "likes": 3, "comments": 0, "shares": 1})
            with store.open() as db:
                samples = db.execute("SELECT observed FROM observations WHERE subject='new' ORDER BY observed")
                self.assertEqual([row[0] for row in samples],
                                 [now.isoformat(), (now + timedelta(hours=1)).isoformat()])

