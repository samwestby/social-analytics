# Social Analytics

A personal collector for YouTube, Instagram, Facebook, TikTok and beehiiv. The Windows app shows audience changes, content, connection status and older posts with newly observed views. Demo data lives in a separate database.

## Run on Windows

From PowerShell in this folder, with Python 3.12 or later:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m analytics serve --demo
```

Open [localhost:8765](http://127.0.0.1:8765). Stop with Ctrl+C. Omit `--demo` for your own accounts after following the [API access guide](API-ACCESS.md). Restart after editing `.env`. The collector runs while the local server is open.

The project also has a Docker Compose configuration with a localhost port and a persistent data volume. Use the native Windows commands for initial authorization. TikTok token refreshes persist in the mounted data folder. Docker was unavailable during this build.

## What gets collected

| Platform | Initial collection |
|---|---|
| YouTube | Channel and uploads, current counts, daily channel activity and subscriber changes from Analytics, plus daily per-video activity from Reporting |
| Instagram | Profile and media, followers, likes, comments, and views where supported |
| Facebook | Page and Page posts, followers, reactions, comments and shares, with an attempt to backfill daily follower insights |
| TikTok | Display API v2 profile and public videos, followers, following, likes received, public video count, and per-video views, likes, comments and shares |
| beehiiv | Publication totals, published issues, email opens and clicks, and web views |

The first successful scan walks the accessible catalog. The standard cycle checks the latest 30 days hourly, with a full catalog refresh weekly. Change these intervals in `.env`. The older-post view displays observed gains between actual poll times for Instagram, TikTok and beehiiv. A spike can appear on the next older-post refresh. YouTube has a separate view for older videos with activity on the latest available daily report. Facebook has no older-post view count in this version.

The dashboard uses Eastern calendar dates. YouTube’s daily reports use Pacific dates, labeled in the account row. Snapshot changes use two consecutive local days and carry a separate label. The app leaves absent days blank or pending and displays partial ranges with coverage. Older posts get current snapshots on import. An import cannot recreate counts at specific ages. YouTube Reporting starts when the first sync creates a job, and its first files arrive asynchronously. The collector reuses jobs and replaces a report date when YouTube publishes a newer revision.

## Data and backups

Live SQLite data lives under `data/live`. Demo data lives under `data/demo`. Each has a `backups` folder. The server backs up on the first cycle of each local date and after a manual sync. Backups older than 28 days are rotated out when the next backup runs. To restore a copy, stop the app, set aside the current database and its SQLite sidecar files, then copy the selected backup to `analytics.sqlite3` in the matching folder.

Git excludes `.env`, data, backups and downloaded Google credential files. Each API connection still needs a live check against the account’s permissions, definitions and data retention rules. The current YouTube collector removes older Data API observations and clears authorized reports after an extended loss of report access. Reconcile video deletions, retention and backup deletion handling against platform policy before relying on live storage long term.

Advanced dashboard views, precise age comparisons, campaign reports and remote hosting come after first live collection.
