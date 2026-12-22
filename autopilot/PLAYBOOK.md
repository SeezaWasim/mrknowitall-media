# Mr. Know It All playbook

Last updated 22 Dec 2026, based on Muse's review of the 30 Instagram reels posted 4–21 Dec.

## Where things stand (4–21 Dec)
- 30 reels in 18 days. Median 136 plays, 5,310 plays in total, 29 followers. Reels reach well past the followers.
- People watch but rarely react: median 1 like per reel, 52 likes in total, and **0 comments on all 30 reels**.
- Winners: Nintendo older than Ford (893 plays), sharks older than trees (552), the sugar cube fact (283), the galaxy fact (274).
- Most likes: the Geminids "save this date" reel (200 plays, 7 likes). It was the only caption that said "Save this".
- Losers: space superlatives with nothing familiar to compare to. The closest black hole got 11 plays, Venus day vs year 21, lightning vs the Sun 38.

## Rules for every pack
1. **"Older than you think" is the series.** Compare two familiar things on a timeline: "X is older than Y", "X was alive when Y happened". At least two thirds of packs follow this pattern. Avoid niche space missions, news, self-help and abstract superlatives.
2. **Put the two dates in the first seconds.** The `versus` key (at most 13 characters, e.g. `1886 VS 1889`) appears in big type under the hook for the first 3 seconds.
3. **End on a question with two choices, not a yes/no question.** The `comment_prompt` names two options ("Coke or Pepsi: which side are you on? 🥤"), and the narration's last question says the same thing. "Did you know this?" got 0 comments.
4. **End on a card worth saving.** `recap_text` holds 2 or 3 short lines of at most 20 characters each: the fact, the number, the date. The video shows them with SAVE THIS for the last 2.5 seconds. Instagram and TikTok captions add a "Save this" line.
5. **Keep it short.** Viewers stay about 6 seconds on average. The first sentence is the whole claim, and narration is 90–105 words.
6. **Packs tied to a date** (meteor showers, eclipses) carry `post_by: YYYY-MM-DD`. If no slot opens before that date, the autopilot moves the pack to `queue/failed` and doesn't post it.

## Pack keys
Required: `youtube_title`, `hook_text`, `caption`, `comment_prompt`, `narration`, `keywords` (12).
Optional: `versus`, `recap_text`, `post_by`.
Caption tagline: `🧠 Be the smart one in your group. Follow for 2 facts a day, under a minute.`

## What the autopilot does
- Puts `comment_prompt` in the caption. On Instagram it also tries to post it as the first comment. That is a paid Buffer feature: if Buffer refuses it, the post goes out without it, and the comment has to be pinned by hand.
- **Full-screen test:** every slot before 2 Jan 2027 (US Central) uses the full-screen layout with no gameplay. The `layout` field in `poster/state.json` records which layout each post used. After the test, compare median plays with 136. Set the `FULLSCREEN_TEST_UNTIL` env var to change the end date.
- When gameplay is used, the game HUD is cropped off: mission text, minimap and wanted stars.

## Things to do by hand on Instagram
- Pin the 3 best reels: Nintendo/Ford, Sharks/trees, Geminids.
- Change the bio to say "2 facts a day, under a minute".
- Pin each reel's two-choice question as the first comment, if Buffer can't post it.
- Link the account to Muse so it can read audience demographics, active times, saves and shares.

## Results to check on 2 Jan 2027
- Median plays on full-screen reels compared with 136.
- Likes per 100 plays compared with about 1.
- Comments: any number above 0 means the two-choice question works. If it stays at 0, the next step is replying to or stitching bigger facts accounts, not posting more.
