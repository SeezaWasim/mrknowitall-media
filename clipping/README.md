# Clipping autopilot

Runs in GitHub Actions every 3 hours (workflow "Clipping autopilot"), so clips keep coming when the Mac is off.

1. **make**: for each enabled campaign in `campaigns.json`, look for new streams on its sources (Twitch VODs or a YouTube channel's uploads), transcribe the audio (faster-whisper), let Gemini pick the best 20 to 45 second moments, and cut each into a 1080x1920 clip with a hook at the top and burned-in captions. Finished clips wait in `queue/`.
2. **post**: fill each campaign's open posting slots (`post_times_utc`, up to `lookahead_hours` ahead) in Buffer. The clip is hosted on this repo's GitHub Pages so Buffer can fetch it.
3. **clean**: remove hosted copies a day after they post.

State (streams already clipped, queue, scheduled posts) lives in `state.json`.

## Secrets (Settings > Secrets and variables > Actions)
- `GEMINI_API_KEY`: picks the moments.
- `CLIPPING_BUFFER_API_KEY`: the clipping Buffer account (LuxDrop), not the Mr. Know It All one.

## Adding or pausing a campaign
Edit `campaigns.json`: add sources, the brief, caption template and the Buffer channel names, and set `enabled`. Only add channels you're allowed to clip.

## Lauren Hamden campaign
Clips go to Instagram (the only platform that counts for payouts) and also to the TikTok account, to grow it. Captions carry #LaurenHamden and @LaurenHamden; no logos, watermarks or end cards.

## Still manual
- Submit each live link in Content Rewards (most campaigns want it within 30 minutes of posting).
- Add Instagram's Paid partnership label in the Instagram app after each reel goes live.
