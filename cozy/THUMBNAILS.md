# Ember and Snowfall thumbnails

Every video now gets a "Storybook" thumbnail (cozy/thumbnail.py): the best warm frame of the video, a big italic
title at the bottom left, a gold subline and the "EMBER & SNOWFALL" mark. It is hosted next to the video in the
video's GitHub release (`thumb.jpg`).

Buffer can't set YouTube thumbnails, so the workflow sets it itself through the YouTube Data API once Buffer has
published the video (runs at 00:25 and 03:40 UTC, plus the daily 10:23 UTC run). Until the three secrets below
exist, the run log prints each thumbnail's link instead, so it can be uploaded by hand in YouTube Studio.

## One-time setup (about 10 minutes)

Use the Google account that owns the Ember and Snowfall channel.

1. Open https://console.cloud.google.com and create a project (any name, for example "Ember thumbnails").
2. APIs & Services > Library: search **YouTube Data API v3** and click **Enable**.
3. Google Auth Platform (OAuth consent screen): click **Get started**, app name "Ember thumbnails", your email,
   audience **External**, finish. Then open **Audience** and click **Publish app** (status "In production").
   This keeps the sign-in from expiring after 7 days. Google review isn't needed for your own use.
4. **Clients > Create client**: type **Web application**. Under *Authorized redirect URIs* add
   `https://developers.google.com/oauthplayground`. Create it and copy the **Client ID** and **Client secret**.
5. Open https://developers.google.com/oauthplayground, click the gear icon (top right), tick
   **Use your own OAuth credentials** and paste the Client ID and secret.
6. In the box under Step 1 type `https://www.googleapis.com/auth/youtube` and click **Authorize APIs**.
   Pick the **Ember and Snowfall** channel when asked. On the "Google hasn't verified this app" page click
   **Advanced > Go to Ember thumbnails** and allow.
7. Step 2: click **Exchange authorization code for tokens** and copy the **Refresh token**.
8. In GitHub, SeezaWasim/mrknowitall-media > Settings > Secrets and variables > Actions, add:
   - `YT_THUMBNAILS_CLIENT_ID`
   - `YT_THUMBNAILS_CLIENT_SECRET`
   - `YT_THUMNAILS_REFRESH_TOKEN` (this is the name in use; `YT_THUMBNAILS_REFRESH_TOKEN` and the older
     `COZY_YT_*` names also work)
9. Actions > "Ember and Snowfall (Cozy Corners) daily YouTube video" > Run workflow, mode **thumbs**. The log
   should say `thumbnail set on https://youtu.be/...`.

The script only works on a channel whose name contains "Ember" or "Cozy", so it can't touch another channel.
