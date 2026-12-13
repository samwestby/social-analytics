import csv
import io
from datetime import date, datetime
from urllib.parse import quote

import httpx

from .providers import ProviderError, select

BASE = "https://youtubereporting.googleapis.com/v1"
REPORT_TYPE = "channel_basic_a3"


def pages(provider, path, key, token):
    cursor = None
    seen = set()
    while True:
        params = {"pageToken": cursor} if cursor else None
        result = provider.request(f"{BASE}/{path}", token=token, params=params)
        yield from result.get(key, [])
        cursor = result.get("nextPageToken")
        if not cursor:
            return
        if cursor in seen:
            raise ProviderError("YouTube Reporting repeated a page cursor.")
        seen.add(cursor)


def daily_rows(document, account, day):
    reader = csv.DictReader(io.StringIO(document))
    required = {"date", "channel_id", "video_id", "views"}
    if not required.issubset(reader.fieldnames or []):
        raise ProviderError("YouTube Reporting returned an unexpected CSV header.")
    totals = {}
    for row in reader:
        if row["channel_id"] != account or row["date"] not in (day, day.replace("-", "")):
            raise ProviderError("YouTube Reporting returned data for an unexpected channel or date.")
        if not row["video_id"]:
            continue
        metrics = select(row, views="views", engaged_views="engaged_views", likes="likes",
                         comments="comments", shares="shares", watch_time_minutes="watch_time_minutes")
        video = totals.setdefault(row["video_id"], {})
        for name, value in metrics.items():
            video[name] = video.get(name, 0) + value
    return totals


def collect_daily_video_reports(provider, store, account, observed):
    token = provider.youtube_token
    jobs = [job for job in pages(provider, "jobs", "jobs", token)
            if job.get("reportTypeId") == REPORT_TYPE and not job.get("expireTime")]
    if not jobs:
        provider.request(f"{BASE}/jobs", token=token, json_body={
            "reportTypeId": REPORT_TYPE, "name": "Social Analytics daily video activity",
        }, retry_attempts=1)
        return False

    newest = {}
    for job in jobs:
        job_id = quote(job["id"], safe="")
        for item in pages(provider, f"jobs/{job_id}/reports", "reports", token):
            day = date.fromisoformat(item["startTime"][:10]).isoformat()
            revision = datetime.fromisoformat(item["createTime"])
            if day not in newest or revision > newest[day][0]:
                newest[day] = revision, item
    imported = store.youtube_report_revisions(account)
    for day, (revision, item) in sorted(newest.items(), reverse=True):
        if day in imported and datetime.fromisoformat(imported[day]) >= revision:
            continue
        url = httpx.URL(item["downloadUrl"])
        if (url.scheme != "https" or url.host != "youtubereporting.googleapis.com"
                or url.port not in (443, None) or url.userinfo):
            raise ProviderError("YouTube Reporting returned an unexpected download address.")
        try:
            response = provider.client.get(url, headers={"Authorization": f"Bearer {token}"},
                                           follow_redirects=False)
        except httpx.RequestError:
            raise ProviderError("YouTube Reporting CSV could not be downloaded.") from None
        if not response.is_success:
            raise ProviderError(f"YouTube Reporting download returned HTTP {response.status_code}.")
        rows = daily_rows(response.content.decode("utf-8-sig"), account, day)
        store.save_youtube_video_report(account, day, revision.isoformat(), observed, rows)
    return bool(newest or imported)

