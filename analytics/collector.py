import logging
import os
import threading
from datetime import UTC, datetime, timedelta

import httpx

from .providers import PLATFORMS, Provider, ProviderError, configured, post

from .tiktok_oauth import TikTokError
from .youtube_reporting import collect_daily_video_reports

LOGGER = logging.getLogger(__name__)


class Collector:
    def __init__(self, store, zone, demo=False):
        self.store = store
        self.zone = zone
        self.tiktok_token_file = store.directory / "tiktok-oauth.json"
        self.demo = demo
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.last_nightly_backup = None
        self.backup_error = False
        self.recent = timedelta(minutes=int(os.getenv("SYNC_INTERVAL_MINUTES", "60")))
        self.catalog = timedelta(days=int(os.getenv("FULL_SCAN_INTERVAL_DAYS", "7")))
        if self.recent.total_seconds() <= 0 or self.catalog.total_seconds() <= 0:
            raise ValueError("Sync intervals must be positive.")

    def sync(self, platform=None, force=False):
        with self.lock:
            now = datetime.now(UTC)
            if not self.demo:
                self.store.purge_youtube_stale()
            with httpx.Client(timeout=25, follow_redirects=False) as client:
                for name in (platform,) if platform else PLATFORMS:
                    if not self.demo and not configured(name, self.tiktok_token_file):
                        continue
                    info = self.store.run_info(name)
                    if not force and info["last"] and (
                        now - datetime.fromisoformat(info["last"]["started"]) < self.recent
                    ):
                        continue
                    full = not info["catalog"] or (
                        now - datetime.fromisoformat(info["catalog"]["started"]) >= self.catalog
                    )
                    self.collect_one(client, name, now, full, bool(info["history"]), info)

    def collect_one(self, client, name, now, full, history_ready, info):
        observed = now.isoformat()
        cutoff = (now - timedelta(days=30)).isoformat()
        try:
            if self.demo:
                self.demo_data(name, now)
                self.store.log(name, observed, "ok", "Sample data", int(full), 1, 16)
                return
            provider = Provider(client, name, self.tiktok_token_file)
            account, title, metrics, stream, history = provider.collect(cutoff, full, history_ready)
            posts = list(stream)
            reports = []
            checked = False
            if name in ("youtube", "facebook") and (
                not info["history"] or now - datetime.fromisoformat(info["history"]["started"])
                >= timedelta(hours=6)
            ):
                reports = provider.optional("Daily history", history)
                checked = isinstance(reports, list)
            self.store.save(name, account, title, metrics, posts, reports, observed)
            if name == "youtube":
                ready = provider.optional("YouTube Reporting", lambda: collect_daily_video_reports(
                    provider, self.store, account, observed))
                if ready is False:
                    provider.issues.add("Waiting for YouTube’s first daily video report.")
            detail = " ".join(sorted(provider.issues))
            self.store.log(name, observed, "partial" if detail else "ok", detail,
                           int(full), int(checked), len(posts))
        except (ProviderError, TikTokError, KeyError, TypeError, ValueError) as exc:
            message = str(exc) if isinstance(exc, (ProviderError, TikTokError)) else "Unexpected provider response or configuration."
            self.store.log(name, observed, "error", message)
        except Exception as exc:
            LOGGER.error("Collection failed for %s (%s)", name, type(exc).__name__)
            self.store.log(name, observed, "error", "Local collection could not finish.")

    def demo_data(self, name, now):
        base = 1500 + list(PLATFORMS).index(name) * 430
        if name in ("instagram", "tiktok", "beehiiv"):
            metric = "web_views" if name == "beehiiv" else "views"
            published = (now - timedelta(days=60)).isoformat()
            for days_ago, views in ((7, 1200), (0, 1650)):
                older_post = post("demo-older", "Sample from two months ago", published,
                                  None, "newsletter" if name == "beehiiv" else "video",
                                  {metric: views})
                self.store.save(name, "demo", name.title(), {}, [older_post], [],
                                (now - timedelta(days=days_ago)).isoformat())
        for age in reversed(range(16)):
            when = now - timedelta(days=age)
            audience = base - age * (4 + list(PLATFORMS).index(name))
            kind = "newsletter" if name == "beehiiv" else "video"
            item = post(f"demo-{age}", f"Sample {kind} {16 - age}", when.isoformat(),
                        None, kind, {"views": 614 + age * 37} if name != "beehiiv" else
                        {"opens": 200 + age * 11, "click_rate": 4.1})
            item["boosted"] = age == 2 and name == "instagram"
            reports = [{"day": when.date().isoformat(), "views": 920 + age * 13,
                        "subscribersGained": 11, "subscribersLost": 3}] if name == "youtube" else []
            self.store.save(name, "demo", name.title(), {"audience": audience}, [item],
                            reports, when.isoformat())

    def backup(self):
        try:
            self.store.backup()
            self.backup_error = False
        except (OSError, RuntimeError):
            self.backup_error = True
            LOGGER.error("Local backup failed")
        except Exception as exc:
            self.backup_error = True
            LOGGER.error("Local backup failed (%s)", type(exc).__name__)

    def run(self):
        while not self.stop.is_set():
            try:
                self.sync()
                today = datetime.now(self.zone).date()
                if today != self.last_nightly_backup:
                    self.backup()
                    if not self.backup_error:
                        self.last_nightly_backup = today
            except Exception as exc:
                LOGGER.error("Collector cycle failed (%s)", type(exc).__name__)
            self.stop.wait(60)
