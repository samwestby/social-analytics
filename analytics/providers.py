import os
import re
import time
from datetime import UTC, date, datetime, timedelta

import httpx
from .tiktok_oauth import API as TIKTOK_API
from .tiktok_oauth import DEFAULT_TOKEN_FILE, active_tokens, app_credentials

PLATFORMS = {
    "youtube": ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"),
    "instagram": ("INSTAGRAM_ACCOUNT_ID", "INSTAGRAM_ACCESS_TOKEN"),
    "facebook": ("FACEBOOK_PAGE_ID", "FACEBOOK_PAGE_ACCESS_TOKEN"),
    "tiktok": ("TIKTOK_CLIENT_ID", "TIKTOK_CLIENT_SECRET"),
    "beehiiv": ("BEEHIIV_PUBLICATION_ID", "BEEHIIV_API_KEY"),
}


class ProviderError(Exception):
    def __init__(self, message, status=None, meta_code=None):
        super().__init__(message)
        self.status = status
        self.meta_code = meta_code


def configured(platform, tiktok_token_file=DEFAULT_TOKEN_FILE):
    if platform == "tiktok":
        return all(app_credentials()) and tiktok_token_file.is_file()
    return all(os.getenv(key, "").strip() for key in PLATFORMS[platform])


def select(obj, **fields):
    result = {}
    for name, source in fields.items():
        value = obj.get(source)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            result[name] = value
        elif isinstance(value, str) and re.fullmatch(r"-?\d+(\.\d+)?", value):
            result[name] = float(value) if "." in value else int(value)
    return result


def timestamp(value):
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, UTC).isoformat()
    if value:
        return datetime.fromisoformat(value).astimezone(UTC).isoformat()
    return None


def post(item_id, title, published, link, kind, metrics, **details):
    return {
        "id": str(item_id), "title": (title or "Untitled")[:500],
        "published": timestamp(published), "link": link, "kind": kind,
        "metrics": metrics, **details,
    }


class Provider:
    def __init__(self, client, platform, tiktok_token_file=DEFAULT_TOKEN_FILE):
        self.client = client
        self.platform = platform
        self.tiktok_token_file = tiktok_token_file
        self.values = [os.getenv(key, "").strip() for key in PLATFORMS[platform]]
        self.issues = set()

    def request(self, url, *, params=None, token=None, header="Authorization", data=None, json_body=None, retry_attempts=3):
        headers = {header: f"Bearer {token}" if header == "Authorization" else token} if token else {}
        for attempt in range(retry_attempts):
            try:
                response = self.client.request("POST" if data or json_body else "GET", url, params=params,
                                               headers=headers, data=data, json=json_body)
            except httpx.RequestError:
                if attempt == retry_attempts - 1:
                    raise ProviderError("Provider could not be reached.") from None
            else:
                if response.status_code == 202:
                    if attempt == retry_attempts - 1:
                        raise ProviderError("Provider is still preparing this response.")
                    retry = response.headers.get("Retry-After", "2")
                    if retry.isdecimal() and int(retry) > 15:
                        raise ProviderError("Provider requested a later retry.")
                    time.sleep(int(retry) if retry.isdecimal() else 2)
                    continue
                if response.is_success:
                    try:
                        return response.json()
                    except ValueError:
                        raise ProviderError("Provider returned invalid JSON.") from None
                if response.status_code not in (408, 429, 500, 502, 503, 504) or attempt == retry_attempts - 1:
                    meta_code = None
                    if response.request.url.host == "graph.facebook.com":
                        try:
                            meta_code = response.json()["error"]["code"]
                        except (ValueError, KeyError, TypeError):
                            pass
                    raise ProviderError(f"Provider returned HTTP {response.status_code}.",
                                        status=response.status_code, meta_code=meta_code)
                retry = response.headers.get("Retry-After", "")
                if retry.isdecimal():
                    if int(retry) > 15:
                        raise ProviderError("Provider requested a later retry.")
                    time.sleep(int(retry))
                    continue
            time.sleep(2 ** attempt)

    def optional(self, label, fetch):
        try:
            return fetch()
        except ProviderError as exc:
            self.issues.add(f"{label}: {exc}")
            return {}

    def youtube(self, cutoff, full, history_ready):
        client_id, client_secret, refresh_token = self.values
        token = self.request("https://oauth2.googleapis.com/token", data={
            "client_id": client_id, "client_secret": client_secret,
            "refresh_token": refresh_token, "grant_type": "refresh_token",
        })["access_token"]
        self.youtube_token = token

        def get(path, **params):
            return self.request("https://www.googleapis.com/youtube/v3/" + path,
                                params=params, token=token)

        channels = get("channels", part="snippet,statistics,contentDetails", mine="true")["items"]
        if len(channels) != 1:
            raise ProviderError("Authorize exactly one channel.")
        channel = channels[0]
        metrics = select(channel["statistics"], audience="subscriberCount", views="viewCount")
        if channel["statistics"].get("hiddenSubscriberCount"):
            metrics.pop("audience", None)
        uploads = channel["contentDetails"]["relatedPlaylists"]["uploads"]

        def videos():
            cursor = None
            while True:
                params = {"pageToken": cursor} if cursor else {}
                batch = get("playlistItems", part="contentDetails", playlistId=uploads,
                            maxResults=50, **params)
                ids = [entry["contentDetails"]["videoId"] for entry in batch["items"]
                       if full or not entry["contentDetails"].get("videoPublishedAt")
                       or timestamp(entry["contentDetails"]["videoPublishedAt"]) >= cutoff]
                if ids:
                    for item in get("videos", part="snippet,statistics", id=",".join(ids))["items"]:
                        snippet = item["snippet"]
                        yield post(item["id"], snippet["title"], snippet["publishedAt"],
                                   f"https://www.youtube.com/watch?v={item['id']}", "video",
                                   select(item["statistics"], views="viewCount",
                                          likes="likeCount", comments="commentCount"))
                cursor = batch.get("nextPageToken")
                if not cursor or len(ids) < len(batch["items"]):
                    break

        def history():
            end = datetime.now(UTC).date() - timedelta(days=1)
            first = date.fromisoformat(os.getenv("YOUTUBE_HISTORY_START") or
                                       channel["snippet"]["publishedAt"][:10])
            start = max(first, end - timedelta(days=35)) if history_ready else first
            output = []
            while start <= end:
                stop = min(end, start + timedelta(days=364))
                result = self.request("https://youtubeanalytics.googleapis.com/v2/reports",
                                      token=token, params={
                    "ids": f"channel=={channel['id']}", "startDate": start.isoformat(),
                    "endDate": stop.isoformat(), "dimensions": "day", "sort": "day",
                    "metrics": "views,subscribersGained,subscribersLost,estimatedMinutesWatched",
                })
                keys = [column["name"] for column in result["columnHeaders"]]
                output.extend(dict(zip(keys, row)) for row in result.get("rows", []))
                start = stop + timedelta(days=1)
            return output

        return channel["id"], channel["snippet"]["title"], metrics, videos(), history

    def meta(self, cutoff, full):
        account, token = self.values
        version = os.getenv("META_GRAPH_VERSION", "v27.0")
        if not re.fullmatch(r"v\d+\.\d+", version) or not account.isdecimal():
            raise ProviderError("Check the Meta API version and numeric account ID.")
        base = f"https://graph.facebook.com/{version}/{account}"
        instagram = self.platform == "instagram"
        obj = self.request(base, token=token, params={
            "fields": "username,followers_count" if instagram else "name,followers_count",
        })
        basic_fields = "id,message,created_time,permalink_url,shares"
        fields = ("id,caption,media_type,media_product_type,permalink,timestamp,like_count,comments_count"
                  if instagram else basic_fields + ",reactions.limit(0).summary(true),comments.limit(0).summary(true)")

        def items():
            cursor = None
            requested_fields = fields
            while True:
                params = {"fields": requested_fields, "limit": 50}
                if cursor:
                    params["after"] = cursor
                if not full and not instagram:
                    params["since"] = int(datetime.fromisoformat(cutoff).timestamp())
                route = base + ("/media" if instagram else "/posts")
                try:
                    batch = self.request(route, token=token, params=params)
                except ProviderError as exc:
                    if (instagram or requested_fields == basic_fields
                            or exc.meta_code not in (10, 200, 283)):
                        raise
                    requested_fields = basic_fields
                    params["fields"] = basic_fields
                    batch = self.request(route, token=token, params=params)
                    self.issues.add("Facebook post reactions and comments are unavailable. "
                                    "Check pages_read_user_content on the Page token.")
                for item in batch["data"]:
                    if instagram:
                        metrics = select(item, likes="like_count", comments="comments_count")
                        if full or timestamp(item["timestamp"]) >= cutoff:
                            insights = self.optional("Media views", lambda: self.request(
                                f"https://graph.facebook.com/{version}/{item['id']}/insights",
                                token=token, params={"metric": "views"}))
                            values = (insights.get("data") or [{}])[0].get("values") or [{}]
                            metrics.update(select(values[0], views="value"))
                        yield post(item["id"], item.get("caption"), item["timestamp"],
                                   item.get("permalink"), item.get("media_product_type") or
                                   item.get("media_type", "media"), metrics)
                    else:
                        metrics = select(item.get("shares", {}), shares="count")
                        for field in ("comments", "reactions"):
                            metrics.update(select(item.get(field, {}).get("summary", {}),
                                                  **{field: "total_count"}))
                        yield post(item["id"], item.get("message"), item["created_time"],
                                   item.get("permalink_url"), "page post", metrics)
                if not batch.get("paging", {}).get("next"):
                    break
                cursor = batch["paging"].get("cursors", {}).get("after")
                if not cursor:
                    raise ProviderError("Meta pagination cursor missing.")

        def history():
            if instagram:
                return []
            output = []
            end = datetime.now(UTC).date()
            start = end - timedelta(days=729 if full else 14)
            while start < end:
                stop = min(end, start + timedelta(days=89))
                payload = self.request(base + "/insights", token=token, params={
                    "metric": "page_daily_follows_unique,page_daily_unfollows_unique", "period": "day",
                    "since": start.isoformat(), "until": stop.isoformat(),
                })
                by_period = {}
                for metric in payload["data"]:
                    for value in metric.get("values", []):
                        if isinstance(value.get("value"), (float, int)):
                            row = by_period.setdefault(value["end_time"], {"period_end": value["end_time"]})
                            row[metric["name"]] = value["value"]
                output.extend(by_period.values())
                start = stop
            return output

        name = obj.get("username") or obj.get("name") or account
        return account, name, select(obj, audience="followers_count"), items(), history

    def tiktok(self, cutoff, full):
        credentials = active_tokens(self.client, self.tiktok_token_file)
        account = credentials["open_id"]
        refreshed = False

        def get(path, fields, body=None):
            nonlocal credentials, refreshed
            while True:
                try:
                    payload = self.request(f"{TIKTOK_API}/{path}/", params={"fields": fields},
                                           token=credentials["access_token"], json_body=body)
                    code = payload["error"]["code"]
                    if code == "ok":
                        return payload["data"]
                    if code != "access_token_invalid":
                        if code == "scope_not_authorized":
                            raise ProviderError("TikTok scope missing. Approve all requested scopes with authorize-tiktok.")
                        raise ProviderError("TikTok rejected the Display API request.")
                except ProviderError as exc:
                    if exc.status != 401:
                        raise
                if refreshed:
                    raise ProviderError("TikTok did not accept the renewed token. Run authorize-tiktok again.")
                credentials = active_tokens(self.client, self.tiktok_token_file, force=True)
                refreshed = True
                if credentials["open_id"] != account:
                    raise ProviderError("TikTok authorization changed during collection. Run sync again.")

        profile = get("user/info",
                      "open_id,display_name,follower_count,following_count,likes_count,video_count")["user"]
        if profile["open_id"] != account:
            raise ProviderError("TikTok returned a different account. Check the active authorization.")
        metrics = select(profile, audience="follower_count", following="following_count",
                         likes="likes_count", videos="video_count")

        def items():
            body = {"max_count": 20}
            seen = set()
            while True:
                batch = get("video/list", "id,create_time,title,video_description,share_url,"
                            "view_count,like_count,comment_count,share_count", body)
                for item in batch["videos"]:
                    if not full and timestamp(item["create_time"]) < cutoff:
                        return
                    yield post(item["id"], item.get("title") or item.get("video_description"),
                               item["create_time"], item.get("share_url"), "video",
                               select(item, views="view_count", likes="like_count",
                                      comments="comment_count", shares="share_count"),
                               description=item.get("video_description"))
                if not batch["has_more"]:
                    return
                cursor = batch.get("cursor")
                if type(cursor) is not int or cursor in seen:
                    raise ProviderError("TikTok pagination cursor missing or repeated.")
                seen.add(cursor)
                body["cursor"] = cursor

        return account, profile.get("display_name") or account, metrics, items(), list

    def beehiiv(self, cutoff, full):
        account, token = self.values
        if not re.fullmatch(r"pub_[\w-]+", account):
            raise ProviderError("Check the beehiiv publication ID.")
        base = f"https://api.beehiiv.com/v2/publications/{account}"
        obj = self.request(base, token=token, params={"expand[]": "stats"})["data"]

        def items():
            page = 1
            while True:
                batch = self.request(base + "/posts", token=token, params={
                    "status": "all", "limit": 100, "page": page, "expand[]": "stats",
                    "order_by": "publish_date", "direction": "desc",
                })
                rows = batch["data"]
                for item in rows:
                    if item.get("status") == "draft" or not item.get("publish_date"):
                        continue
                    if item["publish_date"] > datetime.now(UTC).timestamp():
                        continue
                    if not full and timestamp(item["publish_date"]) < cutoff:
                        return
                    stats = item.get("stats") or {}
                    metrics = select(stats.get("email") or {}, unique_opens="unique_opens",
                                     unique_clicks="unique_clicks", open_rate="open_rate", click_rate="click_rate")
                    metrics.update(select(stats.get("web") or {}, web_views="views"))
                    yield post(item["id"], item["title"], item["publish_date"], item.get("web_url"),
                               "newsletter", metrics)
                if not rows or page >= batch.get("total_pages", page):
                    break
                page += 1

        stats = select(obj.get("stats") or {}, audience="active_subscriptions")
        if "audience" not in stats:
            self.issues.add("Active subscriber count is unavailable.")
        return account, obj.get("name") or account, stats, items(), list

    def collect(self, cutoff, full, history_ready):
        if self.platform == "youtube":
            return self.youtube(cutoff, full, history_ready)
        if self.platform in ("instagram", "facebook"):
            return self.meta(cutoff, full)
        return getattr(self, self.platform)(cutoff, full)
