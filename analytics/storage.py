import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
  platform TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL,
  PRIMARY KEY (platform, id)
);
CREATE TABLE IF NOT EXISTS posts (
  platform TEXT NOT NULL, account TEXT NOT NULL, id TEXT NOT NULL,
  title TEXT NOT NULL, published TEXT, url TEXT, kind TEXT, boosted INTEGER, description TEXT,
  PRIMARY KEY (platform, account, id)
);
CREATE TABLE IF NOT EXISTS observations (
  platform TEXT NOT NULL, account TEXT NOT NULL, subject TEXT NOT NULL,
  observed TEXT NOT NULL, metrics TEXT NOT NULL,
  PRIMARY KEY (platform, account, subject, observed)
);
CREATE TABLE IF NOT EXISTS reports (
  platform TEXT NOT NULL, account TEXT NOT NULL, period TEXT NOT NULL,
  collected TEXT NOT NULL, metrics TEXT NOT NULL,
  PRIMARY KEY (platform, account, period)
);
CREATE TABLE IF NOT EXISTS youtube_report_days (
  account TEXT NOT NULL, day TEXT NOT NULL, revision TEXT NOT NULL, imported TEXT NOT NULL,
  PRIMARY KEY (account, day)
);
CREATE TABLE IF NOT EXISTS youtube_video_days (
  account TEXT NOT NULL, day TEXT NOT NULL, video TEXT NOT NULL, metrics TEXT NOT NULL,
  PRIMARY KEY (account, day, video)
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, platform TEXT NOT NULL, started TEXT NOT NULL,
  finished TEXT NOT NULL, status TEXT NOT NULL, detail TEXT,
  full_scan INTEGER NOT NULL, history_ready INTEGER NOT NULL,
  post_count INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_platform ON runs(platform, id DESC);
CREATE INDEX IF NOT EXISTS posts_published ON posts(published DESC);
"""


class Store:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "analytics.sqlite3"
        with self.open() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(posts)")}
            if "description" not in columns:
                db.execute("ALTER TABLE posts ADD COLUMN description TEXT")

    @contextmanager
    def open(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def save(self, platform, account, name, metrics, posts, reports, observed):
        with self.open() as db:
            db.execute("INSERT OR REPLACE INTO accounts VALUES (?, ?, ?)", (platform, account, name))
            if metrics:
                self.observe(db, platform, account, "", observed, metrics)
            for item in posts:
                db.execute("INSERT OR REPLACE INTO posts (platform, account, id, title, published, url, kind, boosted, description) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                    platform, account, item["id"], item["title"], item["published"],
                    item["link"], item["kind"], item.get("boosted"), item.get("description"),
                ))
                if item["metrics"]:
                    self.observe(db, platform, account, item["id"], observed, item["metrics"])
            for report in reports:
                period = report.get("day") or report["period_end"]
                db.execute("INSERT OR REPLACE INTO reports VALUES (?, ?, ?, ?, ?)",
                           (platform, account, period, observed, json.dumps(report)))

    @staticmethod
    def observe(db, platform, account, subject, observed, metrics):
        db.execute("INSERT OR REPLACE INTO observations VALUES (?, ?, ?, ?, ?)",
                   (platform, account, subject, observed, json.dumps(metrics)))

    def log(self, platform, started, status, detail, full_scan=0, history_ready=0, post_count=0):
        with self.open() as db:
            db.execute("INSERT INTO runs VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?)", (
                platform, started, datetime.now(UTC).isoformat(), status, detail,
                full_scan, history_ready, post_count,
            ))

    def run_info(self, platform):
        with self.open() as db:
            rows = {}
            for key, condition in {
                "last": "1", "success": "status IN ('ok','partial')",
                "catalog": "full_scan=1", "history": "history_ready=1",
            }.items():
                row = db.execute(f"""SELECT * FROM runs WHERE platform=? AND {condition}
                                  ORDER BY id DESC LIMIT 1""", (platform,)).fetchone()
                rows[key] = dict(row) if row else None
            return rows

    def backup(self):
        folder = self.directory / "backups"
        folder.mkdir(exist_ok=True)
        now = datetime.now(UTC)
        name = now.strftime("%Y-%m-%d_%H%M%S_%f")
        temp = folder / (name + ".tmp")
        target = folder / (name + ".sqlite3")
        try:
            with self.open() as source:
                destination = sqlite3.connect(temp)
                try:
                    source.backup(destination)
                finally:
                    destination.close()
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)
        cutoff = (now - timedelta(days=28)).strftime("%Y-%m-%d")
        for backup in folder.glob("????-??-??_*.sqlite3"):
            if backup.name[:10] < cutoff:
                backup.unlink()
        return name

    def youtube_report_revisions(self, account):
        with self.open() as db:
            return dict(db.execute("SELECT day, revision FROM youtube_report_days WHERE account=?",
                                   (account,)).fetchall())

    def save_youtube_video_report(self, account, day, revision, imported, rows):
        with self.open() as db:
            db.execute("DELETE FROM youtube_video_days WHERE account=? AND day=?", (account, day))
            db.executemany("INSERT INTO youtube_video_days VALUES (?, ?, ?, ?)",
                           ((account, day, video, json.dumps(metrics)) for video, metrics in rows.items()))
            db.execute("INSERT OR REPLACE INTO youtube_report_days VALUES (?, ?, ?, ?)",
                       (account, day, revision, imported))

    def youtube_older_activity(self, limit=12):
        with self.open() as db:
            rows = db.execute("""SELECT p.title, p.url, d.day, json_extract(d.metrics, '$.views') AS views
                FROM youtube_video_days d JOIN posts p
                  ON p.platform='youtube' AND p.account=d.account AND p.id=d.video
                WHERE date(p.published) < date(d.day, '-30 days')
                  AND d.day=(SELECT MAX(r.day) FROM youtube_report_days r WHERE r.account=d.account)
                  AND views > 0 ORDER BY views DESC LIMIT ?""", (limit,)).fetchall()
            return [dict(row) for row in rows]

    def purge_youtube_stale(self):
        cutoff = (datetime.now(UTC) - timedelta(days=29)).isoformat()
        with self.open() as db:
            db.execute("DELETE FROM observations WHERE platform='youtube' AND observed < ?", (cutoff,))
            db.execute("""DELETE FROM posts WHERE platform='youtube' AND NOT EXISTS (
                SELECT 1 FROM observations o WHERE o.platform=posts.platform AND o.account=posts.account
                AND o.subject=posts.id)""")
            # Daily reports are retained only with a recent successful OAuth-backed report check.
            verified = db.execute("""SELECT 1 FROM runs WHERE platform='youtube'
                                     AND history_ready=1 AND finished>=? LIMIT 1""", (cutoff,)).fetchone()
            if not verified:
                db.execute("DELETE FROM reports WHERE platform='youtube'")
                db.execute("DELETE FROM youtube_video_days")
                db.execute("DELETE FROM youtube_report_days")

    def overview(self, days, zone):
        today = datetime.now(zone).date()
        start = today - timedelta(days=days)
        prior = start - timedelta(days=days)
        output = []
        with self.open() as db:
            accounts = db.execute("SELECT * FROM accounts ORDER BY platform").fetchall()
            for account in accounts:
                platform, identifier, name = account
                observed = db.execute("""SELECT observed, metrics FROM observations
                    WHERE platform=? AND account=? AND subject='' ORDER BY observed""",
                    (platform, identifier)).fetchall()
                daily = {}
                last = None
                for snapshot in observed:
                    stamp = datetime.fromisoformat(snapshot["observed"])
                    value = json.loads(snapshot["metrics"]).get("audience")
                    if value is not None:
                        daily[stamp.astimezone(zone).date()] = value
                    last = {"date": snapshot["observed"], **json.loads(snapshot["metrics"])}
                changes = {day.isoformat(): value - daily[day - timedelta(days=1)]
                           for day, value in daily.items()
                           if day - timedelta(days=1) in daily and prior <= day < today}
                basis = f"Snapshot changes ({zone.key})"
                if platform == "youtube":
                    rows = db.execute("""SELECT period, metrics FROM reports WHERE platform=?
                                       AND account=? AND period>=? AND period<?""",
                                      (platform, identifier, prior.isoformat(), today.isoformat()))
                    changes = {}
                    for row in rows:
                        metric = json.loads(row["metrics"])
                        if "subscribersGained" in metric and "subscribersLost" in metric:
                            changes[row["period"]] = metric["subscribersGained"] - metric["subscribersLost"]
                    basis = "YouTube Analytics (Pacific time)"

                def period(first, end):
                    values = [v for d, v in changes.items() if first.isoformat() <= d < end.isoformat()]
                    return {"total": sum(values) if values else None, "days": len(values)}

                output.append({
                    "platform": platform, "account": identifier, "name": name, "latest": last,
                    "basis": basis, "yesterday": changes.get((today - timedelta(days=1)).isoformat()),
                    "current": period(start, today), "previous": period(prior, start),
                })
        return {"from": start.isoformat(), "until": (today - timedelta(days=1)).isoformat(),
                "days": days, "accounts": output}

    def content(self, platform=None, query="", limit=100):
        with self.open() as db:
            rows = db.execute("""SELECT p.*, o.metrics, o.observed FROM posts p
                LEFT JOIN observations o ON o.platform=p.platform AND o.account=p.account
                AND o.subject=p.id AND o.observed=(SELECT MAX(previous.observed)
                FROM observations previous WHERE previous.platform=p.platform
                AND previous.account=p.account AND previous.subject=p.id)
                WHERE (? IS NULL OR p.platform=?) AND (? = '' OR instr(lower(p.title), lower(?)) > 0)
                ORDER BY p.published DESC LIMIT ?""", (platform, platform, query, query, limit)
                ).fetchall()
            return [{**dict(row), "metrics": json.loads(row["metrics"] or "{}")} for row in rows]

    def older_activity(self, limit=12):
        cutoff = (datetime.now(UTC) - timedelta(days=30)).isoformat()
        with self.open() as db:
            rows = db.execute("""WITH samples AS (
                SELECT o.*, ROW_NUMBER() OVER (
                    PARTITION BY o.platform, o.account, o.subject ORDER BY o.observed DESC
                ) AS position
                FROM observations o JOIN posts p
                    ON p.platform=o.platform AND p.account=o.account AND p.id=o.subject
                WHERE p.published < ? AND o.platform IN ('instagram', 'tiktok', 'beehiiv')
                    AND (json_type(o.metrics, '$.views') IS NOT NULL
                         OR json_type(o.metrics, '$.web_views') IS NOT NULL)
                )
                SELECT p.title, p.platform, p.id, current.observed, prior.observed AS previous,
                    coalesce(json_extract(current.metrics, '$.views'), json_extract(current.metrics, '$.web_views'))
                    - coalesce(json_extract(prior.metrics, '$.views'), json_extract(prior.metrics, '$.web_views')) AS views
                FROM samples current
                JOIN samples prior ON prior.platform=current.platform AND prior.account=current.account
                  AND prior.subject=current.subject AND prior.position=2
                JOIN posts p ON p.platform=current.platform AND p.account=current.account AND p.id=current.subject
                WHERE current.position=1 AND views>0
                ORDER BY current.observed DESC, views DESC LIMIT ?""", (cutoff, limit))
            return [dict(row) for row in rows]
