import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep

from fastapi.testclient import TestClient

from analytics.__main__ import application
from analytics.storage import Store


class DemoTest(unittest.TestCase):
    def test_local_collection_and_backup(self):
        with TemporaryDirectory() as directory:
            app = application(demo=True, directory=directory)
            with TestClient(app, base_url="http://127.0.0.1") as client:
                self.assertEqual(client.get("/").status_code, 200)
                self.assertEqual(client.get("/", headers={"Host": "external.invalid"}).status_code, 400)
                self.assertEqual(client.post("/api/sync").status_code, 403)
                for _ in range(40):
                    status = client.get("/api/status").json()
                    if all(item["success"] for item in status["platforms"]):
                        break
                    sleep(0.1)
                self.assertTrue(all(item["success"] for item in status["platforms"]), status)

                overview = client.get("/api/overview").json()
                self.assertEqual(len(overview["accounts"]), 5)
                self.assertTrue(all(account["current"]["days"] == 7 for account in overview["accounts"]))
                self.assertEqual(len(client.get("/api/content?platform=tiktok&q=two+months").json()), 1)
                self.assertEqual(len(client.get("/api/older-activity").json()), 3)

                response = client.post("/api/sync", headers={"X-Analytics-Local": "1"})
                self.assertEqual(response.status_code, 202)
                self.assertEqual(len(client.get("/api/content?platform=tiktok").json()), 17)

            backup = max((Path(directory) / "backups").glob("*.sqlite3"))
            with closing(sqlite3.connect(backup)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(db.execute("SELECT count(*) FROM accounts").fetchone()[0], 5)
            self.assertEqual(len(Store(directory).content("youtube")), 16)

