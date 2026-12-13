# Connect your accounts

Enter secrets in the project’s local `.env` file. The repository includes `.env.example` with every field. Keep secrets out of chat and Git. You can set up the platforms in any order.

## YouTube

1. Create or select a project in [Google Cloud Console](https://console.cloud.google.com/).
2. Under APIs & Services, enable **YouTube Data API v3**, **YouTube Analytics API**, and **YouTube Reporting API**.
3. Set up the OAuth consent screen in Google Auth Platform. If the app is in Testing, add the Google account that owns the YouTube channel as a test user. Google may expire refresh tokens after seven days for external apps in Testing, so expect to authorize again if that happens.
4. Under Clients, create a **Desktop app** OAuth client and download its JSON to your computer.
5. From this project, run the command below with your actual file path. Select the channel you want to track when Google asks. The command saves `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET` and `YOUTUBE_REFRESH_TOKEN` to `.env` for you.

```powershell
.venv\Scripts\python.exe -m analytics authorize-youtube "C:\path\to\client_secret.json"
```

The first sync reuses an existing channel activity reporting job or creates one. Google generates the daily CSVs asynchronously. The existing read-only YouTube Analytics consent covers this step. If Reporting was just enabled, restart the app and check **Connections** for progress.

[Google’s authorization guide](https://developers.google.com/youtube/reporting/guides/authorization) · [Channel reports](https://developers.google.com/youtube/analytics/channel_reports)

## Facebook and Instagram

This collector uses Instagram API with Facebook Login. Your Instagram account must be a Creator or Business account linked to a Facebook Page you manage. If the Facebook Page you track differs from the Page linked to Instagram, use the matching ID and token for each.

1. Create or choose a [Meta developer app](https://developers.facebook.com/apps/) that supports Facebook Login and Instagram API with Facebook Login. Add your own Meta account to an app role for development and accept any pending invitation.
2. Open [Graph API Explorer](https://developers.facebook.com/tools/explorer/), choose your app and generate a user token with `pages_show_list`, `pages_read_engagement`, `read_insights`, `instagram_basic` and `instagram_manage_insights`. Grant access to the correct Page and Instagram account in the consent dialog.
3. Run `GET /me/accounts?fields=id,name,tasks,access_token,instagram_business_account{id,username}`. If the Instagram field is absent, query `GET /PAGE_ID?fields=instagram_business_account{id,username}` for your linked Page.
4. Put the Facebook Page `id` and its returned Page `access_token` in `FACEBOOK_PAGE_ID` and `FACEBOOK_PAGE_ACCESS_TOKEN`. Confirm the Page grants the `ANALYZE` task for Insights.
5. Put the linked `instagram_business_account.id` in `INSTAGRAM_ACCOUNT_ID`. For `INSTAGRAM_ACCESS_TOKEN`, use the Facebook user token with Instagram permissions. Check that it can read `/INSTAGRAM_ACCOUNT_ID?fields=username,followers_count` in the Explorer.
6. For sustained collection, exchange the short-lived Meta user token for a long-lived one using Meta’s token exchange, then fetch the Page token again from that long-lived user token. Replace your saved values when they expire. Match `META_GRAPH_VERSION` to the supported version selected in Explorer.

[Meta Page Insights setup](https://developers.facebook.com/docs/insights/get-started) · [Meta token guide](https://developers.facebook.com/docs/facebook-login/guides/access-tokens/get-long-lived/)

## TikTok for Developers (Sandbox)

1. In the Sandbox app, enable Login Kit with **Desktop** authorization and add your TikTok account as a target user. Configure `user.info.basic`, `user.info.stats` and `video.list`. Login Kit may already include the basic scope.
2. In `.env`, set `TIKTOK_CLIENT_ID` to the Sandbox **Client key**, `TIKTOK_CLIENT_SECRET` to the Sandbox secret, and `TIKTOK_REDIRECT_URI` to the exact Desktop redirect URI registered with TikTok. For this setup use `http://localhost:8765/callback`. Single quotes around values are valid. Credentials from the previous TikTok for Business integration are ignored.
3. Stop the dashboard if it is listening on the callback port. From PowerShell in the project folder, run:

```powershell
.venv\Scripts\python.exe -m analytics authorize-tiktok
```

4. In the browser, sign in as the Sandbox target user and grant all three permissions. Return to PowerShell and check for “TikTok authorization saved.” The helper closes the loopback server after receiving the code. If the port is busy, close the process using it or change the Desktop registration and `.env` to the same free loopback port.
5. Start the dashboard with `.venv\Scripts\python.exe -m analytics serve`. Open [localhost:8765](http://127.0.0.1:8765), click **Sync now** if needed, and check **Connections → TikTok**. Check your audience count and select TikTok in **Recent content** to confirm that public videos and their metrics appear. Run a later sync to collect another timestamped observation.

The command stores user tokens in `data/live/tiktok-oauth.json`, a local credentials file excluded from Git and the app’s SQLite backups. Keep that file private along with `.env`. The collector refreshes access as needed and saves the rotated token. For a container, authorize from Windows in the project folder and keep mounting `./data` so token changes persist.

Display API only exposes public videos and the fields TikTok returns. The first import records current counts. Older TikTok for Business records, if present, remain under their original account ID. The new connection uses the Sandbox app’s `open_id`.

[TikTok Desktop Login Kit](https://developers.tiktok.com/docs/en/login-kit-desktop) · [Token management](https://developers.tiktok.com/docs/en/login-kit-manage-user-access-tokens) · [User Info](https://developers.tiktok.com/docs/en/tiktok-api-v2-get-user-info/) · [List Videos](https://developers.tiktok.com/docs/en/tiktok-api-v2-video-list)

## beehiiv

1. Sign in as the workspace owner or admin and open **Settings → Workspace Settings → API**. Complete identity verification if prompted.
2. Create a dedicated API key. Restrict it to the intended publication if your account offers that option.
3. Copy the key into `BEEHIIV_API_KEY` and copy the publication ID, including `pub_`, into `BEEHIIV_PUBLICATION_ID`.

[beehiiv’s setup guide](https://www.beehiiv.com/support/article/13091918395799-Where-can-I-find-my-publication-ID-)

## Start the first live sync

Run `.venv\Scripts\python.exe -m analytics serve`, then open [localhost:8765](http://127.0.0.1:8765). Collection starts on launch. Watch **Connections** for progress and use **Sync now** to retry. A partial status means the base sync worked but a metric or history request needs attention. Compare the first successful counts and date ranges with each platform’s own analytics. If you want help with a setup error, share the platform and status message.
