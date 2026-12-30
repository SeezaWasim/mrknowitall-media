"""Ember and Snowfall (formerly Cozy Corners Ambience) daily YouTube poster.

Each run fills the next DAYS_AHEAD days with one landscape ambience video a day:
  1. pick a theme for the day (Christmas / Christmas study / Christmas sleep in season, study / sleep / winter after)
  2. find an unused full-screen 16:9 "cozy ambience" clip on Pixabay (API)
  3. turn it into a seamless loop and lay copyright-safe music from cozy/music/<mood>/ under it (14.5 min)
  4. host the file as a GitHub release asset (keeps the git history small)
  5. schedule it on the Cozy Corners YouTube channel in Buffer at POST_TIME US Central
  6. make a "Storybook" thumbnail (cozy/thumbnail.py), host it next to the video, and once Buffer has
     published the video, set it on YouTube through the YouTube Data API (Buffer can't set YouTube thumbnails)

Runs on GitHub Actions, so the Mac can be off. Secrets: COZY_BUFFER_API_KEY, PIXABAY_API_KEY, and for thumbnails
COZY_YT_CLIENT_ID, COZY_YT_CLIENT_SECRET, COZY_YT_REFRESH_TOKEN (see cozy/THUMBNAILS.md). Without the YouTube
secrets the thumbnails are still made and the run log links them, to upload by hand in YouTube Studio.
Flags:  --dry-run  only log what it would pick
        --probe    render one video and upload it as the "cozy-probe" release, but post nothing
        --thumbs   only make missing thumbnails and set the ones that are due on YouTube (fast, no rendering)
        --repost YYYY-MM-DD   that day's video never reached YouTube: show Buffer's status/error for its post and,
                   unless it was sent, delete it and book the same video again (REPOST_AT env, default in 20 min)
"""
import datetime as dt
import json
import os
import pathlib
import random
import re
import shutil
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import thumbnail  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
STATE = HERE / "state.json"
LOG = HERE / "run.log"
WORK = pathlib.Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "cozy"
TZ = ZoneInfo("America/Chicago")
POST_TIME = (18, 0)          # 6:00 PM US Central = 5:00 AM Pakistan
DAYS_AHEAD = 2               # free Buffer plan: 10 queued posts, 2 YouTube posts a day
LENGTH = 870                 # 14.5 min: Buffer and unverified YouTube channels allow at most 15 min
KEEP_RELEASE_DAYS = 3        # delete the hosted file this long after its post time
API = "https://api.buffer.com"
DRY = "--dry-run" in sys.argv
PROBE = "--probe" in sys.argv
THUMBS_ONLY = "--thumbs" in sys.argv
REPOST = sys.argv[sys.argv.index("--repost") + 1] if "--repost" in sys.argv else None
THUMB_DAYS = 2               # set thumbnails for videos posted at most this many days ago

CHRISTMAS_WORDS = {"christmas", "xmas", "santa", "ornament", "ornaments", "advent", "holiday", "holidays",
                   "christmas tree", "gifts", "garland", "nativity"}
COZY_WORDS = {"cozy", "cosy", "fireplace", "fire", "rain", "rainy", "snow", "snowy", "winter", "cafe", "coffee",
              "window", "candle", "candles", "book", "books", "library", "room", "cabin", "night", "interior",
              "lamp", "ambience", "ambient", "home", "bedroom", "living room", "fall", "autumn", "lofi"}
# No people, nothing busy or off-mood.
BANNED_WORDS = {"woman", "man", "girl", "boy", "people", "person", "child", "children", "kid", "kids", "baby",
                "couple", "family", "dance", "dancing", "party", "face", "portrait", "model", "fashion", "sexy",
                "halloween", "horror", "skull", "zombie", "war", "fight", "explosion", "logo", "text", "intro",
                "countdown", "green screen", "chroma", "abstract", "particles", "background loop",
                "santa", "santa claus", "reindeer", "beard", "costume", "elf", "cat", "dog", "pet", "animal", "cartoon",
                "greeting", "merry christmas", "happy new year", "greeting card", "typography", "lettering",
                "isolated", "black background", "black-background", "overlay", "motion-graphic", "motion graphics",
                "typing", "computer", "keyboard", "skater", "skating", "ice-skating", "crowd", "tourist", "shopping", "reading", "newspaper", "hand", "hands", "match", "matchstick"}

THEMES = {
    "christmas": {
        "queries": ["christmas fireplace", "cozy christmas", "christmas ambience", "christmas living room",
                    "christmas window snow", "cozy ambience christmas"],
        "need": CHRISTMAS_WORDS, "music": "christmas",
        "titles": ["Cozy Christmas {scene} Ambience 🎄 Relaxing Christmas Music",
                   "{scene} on Christmas Eve 🎄 Cozy Christmas Music & Ambience",
                   "Christmas {scene} Ambience ✨ Soft Christmas Songs to Relax"],
        "intro": "Settle into a cozy Christmas {scene_l} with soft Christmas music playing in the background. "
                 "Perfect for wrapping gifts, relaxing with a warm drink, reading or unwinding after a long day. 🎄✨",
        "tags": "#christmasambience #cozyambience #christmasmusic #cozychristmas #christmas",
    },
    "christmas-study": {
        "queries": ["cozy ambience", "christmas cafe", "cozy christmas room", "christmas window",
                    "christmas tree lights", "christmas books"],
        "need": CHRISTMAS_WORDS, "music": "christmas",
        "titles": ["Cozy Christmas Study Ambience 📚 {scene} with Christmas Music",
                   "Study With Me at Christmas 🎄 Cozy {scene} Ambience",
                   "Christmas {scene} for Studying & Focus 🎄 Cozy Ambience"],
        "intro": "A cozy Christmas {scene_l} to keep you company while you study, work or read, with gentle "
                 "Christmas music in the background. 📚🎄",
        "tags": "#studyambience #christmasambience #studymusic #cozyambience #studywithme",
    },
    "christmas-sleep": {
        "queries": ["christmas night", "christmas fireplace night", "snowy night window", "christmas tree lights",
                    "christmas night snow"],
        "need": CHRISTMAS_WORDS, "music": "christmas",
        "titles": ["Christmas Night {scene} 🌙 Calm Christmas Music for Sleep",
                   "Cozy Christmas Night Ambience 🌙 {scene} & Soft Christmas Music",
                   "Fall Asleep by the {scene} 🎄 Peaceful Christmas Ambience"],
        "intro": "Wind down on a quiet Christmas night: a cozy {scene_l} and calm Christmas music to help you "
                 "relax and drift off to sleep. 🌙🎄",
        "tags": "#sleepmusic #christmasambience #cozyambience #relaxingmusic #christmasnight",
    },
    "study": {
        "queries": ["rain window", "cozy cafe", "cozy ambience", "library books", "cozy room rain", "coffee shop"],
        "need": COZY_WORDS, "music": "calm",
        "titles": ["Cozy {scene} Ambience 📚 Calm Music for Studying & Focus",
                   "Study With Me ☕ Cozy {scene} Ambience",
                   "Rainy Day {scene} ☔ Cozy Ambience for Study & Work"],
        "intro": "A calm, cozy {scene_l} with gentle music to help you focus while you study, work or read. 📚☕",
        "tags": "#studyambience #cozyambience #studymusic #focusmusic #studywithme",
    },
    "sleep": {
        "queries": ["fireplace", "night window rain", "cozy bedroom", "snow night", "cozy ambience night",
                    "candle night"],
        "need": COZY_WORDS, "music": "calm",
        "titles": ["Cozy {scene} at Night 🌙 Calm Music for Sleep & Relaxation",
                   "Fall Asleep by the {scene} 🌙 Cozy Ambience",
                   "Peaceful {scene} Ambience 🌙 Sleep, Relax & Unwind"],
        "intro": "Unwind in a peaceful {scene_l} with calm music to help you relax and fall asleep. 🌙",
        "tags": "#sleepmusic #cozyambience #relaxingmusic #sleepambience #calmmusic",
    },
    "winter": {
        "queries": ["snow window", "winter cabin", "cozy fireplace snow", "snowfall window", "winter night"],
        "need": COZY_WORDS, "music": "calm",
        "titles": ["Cozy Winter {scene} ❄️ Calm Music & Snowy Ambience",
                   "Snowy {scene} Ambience ❄️ Relax, Study & Sleep",
                   "Winter {scene} ❄️ Cozy Ambience with Soft Music"],
        "intro": "Stay warm in a cozy winter {scene_l} while the snow falls outside, with soft music to relax, "
                 "study or sleep. ❄️",
        "tags": "#winterambience #cozyambience #snowambience #relaxingmusic #cozywinter",
    },
}
SCENES = [("fireplace", "Fireplace"), ("fire", "Fireplace"), ("cafe", "Café"), ("coffee", "Café"),
          ("cabin", "Cabin"), ("library", "Library"), ("books", "Reading Nook"), ("book", "Reading Nook"),
          ("christmas tree", "Christmas Tree"), ("bedroom", "Bedroom"), ("living room", "Living Room"),
          ("rain", "Rainy Window"), ("snow", "Snowy Window"), ("window", "Window"), ("candle", "Candlelight"),
          ("room", "Room")]


def log(m):
    line = f"{dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC  {m}"
    print(line, flush=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


def load_state():
    s = json.loads(STATE.read_text()) if STATE.exists() else {}
    s.setdefault("used", {})
    s.setdefault("slots", {})
    return s


def save_state(s):
    STATE.write_text(json.dumps(s, indent=2, sort_keys=True))


def sh(*args, timeout=1800):
    r = subprocess.run([str(a) for a in args], capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError(f"{args[0]} failed: {r.stderr[-800:]}")
    return r.stdout


def duration(path):
    return float(sh("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path).strip())


# ---------------------------------------------------------------- theme of the day
def in_christmas_season(day):
    return (day.month == 11 and day.day >= 15) or (day.month == 12 and day.day <= 26)


def theme_for(day):
    if in_christmas_season(day):
        order = ["christmas", "christmas-study", "christmas-sleep"]
    elif day.month in (12, 1, 2):
        order = ["winter", "study", "sleep"]
    else:
        order = ["study", "sleep", "study"]
    name = order[day.toordinal() % len(order)]
    if not music_tracks(THEMES[name]["music"]):
        # No calm music yet: keep posting Christmas videos while in season, otherwise stop clearly.
        if in_christmas_season(day):
            name = "christmas"
        else:
            raise RuntimeError(f"No songs in cozy/music/{THEMES[name]['music']}/ - add some (see the README there).")
    return name


# ---------------------------------------------------------------- music
AUDIO = re.compile(r"\.(mp3|m4a|wav|aac|flac|ogg)$", re.I)


def music_tracks(mood):
    folder = HERE / "music" / mood
    if not folder.is_dir():
        return []
    meta = {}
    if (folder / "tracks.json").exists():
        meta = {t["file"]: t for t in json.loads((folder / "tracks.json").read_text())}
    out = []
    for f in sorted(folder.iterdir()):
        if AUDIO.search(f.name):
            m = meta.get(f.name, {})
            title = m.get("title") or re.sub(r"[-_]+", " ", AUDIO.sub("", f.name)).strip().title()
            out.append({"path": f, "title": title, "artist": m.get("artist", ""), "credit": m.get("credit", "")})
    return out


def build_music(mood, seed, out):
    tracks = music_tracks(mood)
    rnd = random.Random(seed)
    order, total = [], 0.0
    norm_dir = WORK / "norm"
    norm_dir.mkdir(parents=True, exist_ok=True)
    for t in tracks:
        t["norm"] = norm_dir / (t["path"].stem + ".wav")
        if not t["norm"].exists():
            sh("ffmpeg", "-y", "-loglevel", "error", "-i", t["path"], "-vn", "-ar", "44100", "-ac", "2", t["norm"])
        t["len"] = duration(t["norm"])
    while total < LENGTH:
        rnd_round = tracks[:]
        rnd.shuffle(rnd_round)
        if order and len(rnd_round) > 1 and rnd_round[0]["path"] == order[-1]["path"]:
            rnd_round.append(rnd_round.pop(0))
        for t in rnd_round:
            if total >= LENGTH:
                break
            order.append({**t, "start": total})
            total += t["len"]
    lst = WORK / "music.txt"
    lst.write_text("".join(f"file '{t['norm']}'\n" for t in order))
    sh("ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-t", LENGTH,
       "-af", f"afade=t=in:d=2,afade=t=out:st={LENGTH - 4}:d=4", "-c:a", "aac", "-b:a", "192k", out)
    # Tracklist with timestamps (YouTube turns it into chapters).
    # YouTube chapters: first line 0:00, at least 3 lines, each at least 10 s long, in order.
    lines = [f"{int(t['start']) // 60}:{int(t['start']) % 60:02d} {t['title']}"
             + (f" – {t['artist']}" if t["artist"] else "") for t in order if t["start"] < LENGTH - 30]
    credits = sorted({t["credit"] for t in order if t["credit"]})
    return lines, credits


# ---------------------------------------------------------------- Pixabay
def pixabay_hits(key, query):
    r = requests.get("https://pixabay.com/api/videos/", timeout=60, params={
        "key": key, "q": query, "video_type": "all", "min_width": 1920, "min_height": 1080,
        "safesearch": "true", "order": "popular", "per_page": 100})
    r.raise_for_status()
    return r.json().get("hits", [])


def tagset(hit):
    return {t.strip().lower() for t in hit.get("tags", "").split(",") if t.strip()}


def words(tags):
    return tags | {w for t in tags for w in t.split()}


CLIPS_PER_VIDEO = 10
SEG_MAX = 20.0                # seconds of each clip used in the slideshow
XF = 1.5                      # crossfade between clips


def pick_clips(key, theme, state, seed, n=CLIPS_PER_VIDEO):
    """About n different unused clips for one video, from all of the theme's searches."""
    th = THEMES[theme]
    rnd = random.Random(seed)
    pool, seen = [], set()
    for q in th["queries"]:
        got = 0
        for h in pixabay_hits(key, q):
            w = words(tagset(h))
            v = best_file(h)
            if (h["id"] in seen or str(h["id"]) in state["used"] or not v or not (6 <= h.get("duration", 0) <= 120)
                    or w & BANNED_WORDS or not (w | tagset(h)) & th["need"]):
                continue
            seen.add(h["id"])
            pool.append((h, v))
            got += 1
        log(f"   Pixabay '{q}': {got} usable")
    pool.sort(key=lambda x: x[0].get("downloads", 0), reverse=True)
    top = pool[:max(n * 4, 30)]
    rnd.shuffle(top)
    picks = top[:n]
    for h, _ in picks:
        log(f"   picked {h['id']} by {h.get('user')}: {h.get('tags')}")
    return picks


def best_file(hit):
    """Smallest rendition that is at least 1920x1080 and close to 16:9."""
    vids = [v for v in (hit.get("videos") or {}).values() if v.get("url")]
    ok = [v for v in vids if v["width"] >= 1920 and v["height"] >= 1080 and abs(v["width"] / v["height"] - 16 / 9) < 0.08]
    return min(ok, key=lambda v: v["width"]) if ok else None


def scene_name(hit):
    tags = tagset(hit)
    w = words(tags)
    for key, name in SCENES:
        if key in tags or (" " not in key and key in w):
            return name
    return "Corner"


# ---------------------------------------------------------------- video
def download(url, path):
    with requests.get(url, stream=True, timeout=300) as r:
        r.raise_for_status()
        with path.open("wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)


def render_multi(picks, music_mood, seed, out):
    """Slideshow of the clips with crossfades; the sequence loops seamlessly back to the first clip."""
    WORK.mkdir(parents=True, exist_ok=True)
    srcs, lens, kept = [], [], []
    for i, (h, v) in enumerate(picks):
        src = WORK / f"clip{i}.mp4"
        try:
            download(v["url"], src)
            L = min(duration(src), SEG_MAX) - 0.1
        except Exception as e:
            log(f"   skipped clip {h['id']}: {e}")
            continue
        if L < XF * 3:
            continue
        srcs.append(src)
        lens.append(L)
        kept.append(h)
    if len(srcs) < 2:
        raise RuntimeError("Fewer than 2 clips downloaded")
    norm = "scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,fps=30,setsar=1,format=yuv420p"
    args, parts = [], []
    for i, (src, L) in enumerate(zip(srcs, lens)):
        args += ["-i", src]
        parts.append(f"[{i}:v]trim=0:{L:.2f},setpts=PTS-STARTPTS,{norm}[c{i}]")
    # Repeat the first clip's opening at the end so the whole sequence loops without a jump.
    args += ["-i", srcs[0]]
    parts.append(f"[{len(srcs)}:v]trim=0:{XF + 0.2:.2f},setpts=PTS-STARTPTS,{norm}[c{len(srcs)}]")
    seq = lens + [XF + 0.2]
    cur, total = "c0", seq[0]
    for i in range(1, len(seq)):
        nxt = f"x{i}"
        parts.append(f"[{cur}][c{i}]xfade=transition=fade:duration={XF}:offset={total - XF:.2f}[{nxt}]")
        total = total + seq[i] - XF
        cur = nxt
    # Drop the first XF seconds: the sequence then starts and ends on the same frame of clip 1.
    end = total - 0.2
    parts.append(f"[{cur}]trim=start={XF}:end={end:.2f},setpts=PTS-STARTPTS,format=yuv420p[v]")
    unit = WORK / "unit.mp4"
    sh("ffmpeg", "-y", "-loglevel", "error", *args, "-filter_complex", ";".join(parts), "-map", "[v]", "-an",
       "-c:v", "libx264", "-preset", "medium", "-crf", "22", "-maxrate", "4M", "-bufsize", "8M",
       "-g", "60", "-keyint_min", "60", "-sc_threshold", "0", "-profile:v", "high", unit, timeout=3000)
    for src in srcs:
        src.unlink(missing_ok=True)
    ul = duration(unit)
    reps = int(LENGTH // ul) + 2
    lst = WORK / "unit.txt"
    lst.write_text(f"file '{unit}'\n" * reps)
    music = WORK / "music.m4a"
    tracklist, credits = build_music(music_mood, seed, music)
    sh("ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-i", music,
       "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "copy", "-t", LENGTH, "-movflags", "+faststart", out)
    d = duration(out)
    if abs(d - LENGTH) > 3:
        raise RuntimeError(f"Rendered video is {d:.0f}s, expected {LENGTH}s")
    log(f"   rendered {out.name}: {d / 60:.1f} min, {out.stat().st_size / 1e6:.0f} MB "
        f"({len(srcs)} clips, sequence {ul:.0f}s)")
    # Middle of each clip in the finished video (the sequence starts XF seconds into clip 1).
    starts, t = [], 0.0
    for L in lens:
        starts.append(t)
        t += L - XF
    middles = [(max(1.0, s + L / 2 - XF), h) for s, L, h in zip(starts, lens, kept)]
    return tracklist, credits, middles


def describe(theme, hit, scene, tracklist, credits):
    th = THEMES[theme]
    parts = [th["intro"].format(scene=scene, scene_l=scene.lower()),
             "🎶 Tracklist (tap a time to jump to that song)\n" + "\n".join(tracklist),
             "🔔 Subscribe to Ember and Snowfall for a new cozy scene every day.",
             "Credits\nVideo: " + ", ".join(dict.fromkeys(h.get("user", "Pixabay") for h in
                                                    (hit if isinstance(hit, list) else [hit]))) + " on Pixabay" +
             "\nMusic: YouTube Audio Library" + ("".join("\n" + c for c in credits)),
             th["tags"]]
    return "\n\n".join(parts)[:4900]


def make_title(theme, scene, seed):
    t = random.Random(seed).choice(THEMES[theme]["titles"]).format(scene=scene)
    # "Christmas Christmas Tree" and similar doubles read badly.
    t = re.sub(r"\b(Christmas) Christmas\b", r"\1", t)
    return t[:100]


# ---------------------------------------------------------------- GitHub releases (file hosting)
class Releases:
    def __init__(self):
        self.repo = os.environ["GITHUB_REPOSITORY"]
        self.h = {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json"}
        self.api = f"https://api.github.com/repos/{self.repo}"

    def get(self, tag):
        r = requests.get(f"{self.api}/releases/tags/{tag}", headers=self.h, timeout=60)
        return r.json() if r.status_code == 200 else None

    def delete(self, tag):
        rel = self.get(tag)
        if rel:
            requests.delete(f"{self.api}/releases/{rel['id']}", headers=self.h, timeout=60)
        requests.delete(f"{self.api}/git/refs/tags/{tag}", headers=self.h, timeout=60)

    def publish(self, tag, path, title):
        self.delete(tag)
        r = requests.post(f"{self.api}/releases", headers=self.h, timeout=60, json={
            "tag_name": tag, "name": f"Ember and Snowfall: {title}", "prerelease": True,
            "body": "Hosted video for the Cozy Corners Ambience YouTube schedule. Deleted after it is posted."})
        r.raise_for_status()
        rel = r.json()
        up = rel["upload_url"].split("{")[0]
        with path.open("rb") as f:
            r = requests.post(up, params={"name": path.name}, data=f, timeout=1800,
                              headers={**self.h, "Content-Type": "video/mp4"})
        r.raise_for_status()
        url = r.json()["browser_download_url"]
        # Make sure the public link really serves the file before handing it to Buffer.
        for _ in range(20):
            h = requests.head(url, allow_redirects=True, timeout=60)
            if h.status_code == 200 and int(h.headers.get("content-length", 0)) == path.stat().st_size:
                return url
            time.sleep(15)
        raise RuntimeError(f"Release file never became public at {url}")

    def add_asset(self, tag, path, ctype):
        rel = self.get(tag)
        if not rel:
            raise RuntimeError(f"No release {tag}")
        for a in rel.get("assets", []):
            if a["name"] == path.name:
                requests.delete(f"{self.api}/releases/assets/{a['id']}", headers=self.h, timeout=60)
        up = rel["upload_url"].split("{")[0]
        r = requests.post(up, params={"name": path.name}, data=path.read_bytes(), timeout=300,
                          headers={**self.h, "Content-Type": ctype})
        r.raise_for_status()
        return r.json()["browser_download_url"]


# ---------------------------------------------------------------- Buffer
def gql(key, query, variables=None):
    r = requests.post(API, json={"query": query, "variables": variables or {}},
                      headers={"Authorization": f"Bearer {key}"}, timeout=120)
    d = r.json()
    if d.get("errors"):
        raise RuntimeError(json.dumps(d["errors"])[:500])
    return d["data"]


def cozy_channel(key):
    orgs = gql(key, "query { account { organizations { id name } } }")["account"]["organizations"]
    seen = []
    for o in orgs:
        for c in gql(key, "query { channels(input: {organizationId: %s}) { id name displayName service } }"
                     % json.dumps(o["id"]))["channels"]:
            seen.append(f"{c['service']}:{c.get('displayName') or c['name']}")
            names = f"{c['name']} {c.get('displayName')}".lower()
            if c["service"] == "youtube" and ("ember" in names or "cozy" in names):
                return c
    # Never post anywhere else (e.g. the KnowItAll channel) by mistake.
    raise SystemExit("No YouTube channel named Ember and Snowfall (or Cozy Corners) in this Buffer account. Channels found: "
                     + (", ".join(seen) or "none"))


CREATE = """mutation($input: CreatePostInput!) { createPost(input: $input) { __typename
  ... on PostActionSuccess { post { id dueAt } } ... on MutationError { message } } }"""


def schedule(key, ch, title, text, url, when):
    inp = {"channelId": ch["id"], "text": text, "schedulingType": "automatic", "mode": "customScheduled",
           "dueAt": when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
           "assets": [{"video": {"url": url, "metadata": {"title": title}}}],
           "metadata": {"youtube": {"title": title, "type": "regularVideo", "categoryId": "10",
                                    "privacy": "public", "madeForKids": False, "notifySubscribers": True,
                                    "embeddable": True, "license": "youtube"}}}
    res = gql(key, CREATE, {"input": inp})["createPost"]
    if res["__typename"] != "PostActionSuccess":
        raise RuntimeError(f"{res['__typename']}: {res.get('message')}")
    return res["post"]["id"]


EDIT = """mutation($input: EditPostInput!) { editPost(input: $input) { __typename
  ... on PostActionSuccess { post { id dueAt } } ... on MutationError { message } } }"""


def youtube_md(title):
    return {"youtube": {"title": title, "type": "regularVideo", "categoryId": "10", "privacy": "public",
                        "madeForKids": False, "notifySubscribers": True, "embeddable": True, "license": "youtube"}}


def replace_post(key, ch, pid, title, text, url, when):
    """Swap the video, title and description of a queued post; if editing is refused, re-create it."""
    try:
        res = gql(key, EDIT, {"input": {"id": pid, "text": text, "metadata": youtube_md(title),
                                        "assets": [{"video": {"url": url, "metadata": {"title": title}}}]}})["editPost"]
        if res["__typename"] == "PostActionSuccess":
            return pid
        log(f"   edit refused ({res.get('message')}), re-creating the post")
    except Exception as e:
        log(f"   edit failed ({e}), re-creating the post")
    new = schedule(key, ch, title, text, url, when)
    for q in ('mutation { deletePost(input: {id: %s}) { __typename } }',
              'mutation { deletePost(id: %s) { __typename } }'):
        try:
            gql(key, q % json.dumps(pid))
            break
        except Exception as e:
            err = e
    else:
        log(f"   could not delete old post {pid}: {err} - delete it in Buffer")
    return new


# ---------------------------------------------------------------- main
def make_one(pix_key, state, day):
    theme = theme_for(day)
    seed = f"{day.isoformat()}-{theme}-multi"
    log(f"{day}: theme {theme}")
    picks = pick_clips(pix_key, theme, state, seed)
    if len(picks) < 3:
        raise RuntimeError(f"Only {len(picks)} unused Pixabay clips found for {theme}")
    hits = [h for h, _ in picks]
    scenes = [scene_name(h) for h in hits]
    scene = max(set(scenes), key=lambda s: (s != "Corner", scenes.count(s)))
    title = make_title(theme, scene, seed)
    log(f"   title: {title}")
    return theme, seed, picks, scene, title


def produce(pix_key, state, day, tag):
    theme, seed, picks, scene, title = make_one(pix_key, state, day)
    out = WORK / f"{tag}.mp4"
    tracklist, credits, middles = render_multi(picks, THEMES[theme]["music"], seed, out)
    rel = Releases()
    url = rel.publish(tag, out, title)
    log(f"   hosted at {url}")
    thumb = None
    try:
        thumb = make_thumb(out, [(t, scene_name(h) == scene) for t, h in middles], theme, scene, tag, rel)
    except Exception as e:
        log(f"   thumbnail FAILED: {e}")
    out.unlink(missing_ok=True)
    hits = [h for h, _ in picks]
    return {"theme": theme, "title": title, "url": url, "hits": hits, "thumb": thumb,
            "text": describe(theme, hits, scene, tracklist, credits)}


# ---------------------------------------------------------------- thumbnails
def make_thumb(video, candidates, theme, scene, tag, rel):
    """Pick the best frame, draw the Storybook thumbnail, host it in the video's release. Returns its URL."""
    frame, t = thumbnail.best_frame(video, candidates, WORK / "thumb")
    head, sub = thumbnail.words_for(theme, scene)
    out = thumbnail.make_thumbnail(frame, WORK / "thumb.jpg", head, sub)
    url = rel.add_asset(tag, out, "image/jpeg")
    log(f"   thumbnail '{head}' / '{sub}' (frame at {t:.0f}s): {url}")
    return url


def scene_from_title(title):
    for _, name in SCENES:
        if name.lower() in title.lower():
            return name
    return "Corner"


def backfill_thumbs(state, now):
    """Videos made before thumbnails existed (or whose thumbnail failed): make one from the hosted file."""
    rel = Releases()
    for d, slot in sorted(state["slots"].items()):
        day = dt.date.fromisoformat(d)
        if slot.get("thumb") or not slot.get("release") or day < now.date() - dt.timedelta(days=THUMB_DAYS):
            continue
        r = rel.get(slot["release"])
        video = next((a["browser_download_url"] for a in (r or {}).get("assets", []) if a["name"].endswith(".mp4")), None)
        if not video:
            continue
        theme, scene = slot.get("theme", "christmas"), scene_from_title(slot.get("title", ""))
        log(f"{d}: making the missing thumbnail")
        try:
            cands = [(t, False) for t in range(8, 160, 16)]
            slot["thumb"] = make_thumb(video, cands, theme, scene, slot["release"], rel)
            save_state(state)
        except Exception as e:
            log(f"   thumbnail FAILED: {e}")


class YouTube:
    """Only what thumbnails need: find the channel's recent uploads and set a thumbnail."""
    API = "https://www.googleapis.com/youtube/v3"

    def __init__(self):
        r = requests.post("https://oauth2.googleapis.com/token", timeout=60, data={
            "client_id": os.environ["COZY_YT_CLIENT_ID"], "client_secret": os.environ["COZY_YT_CLIENT_SECRET"],
            "refresh_token": os.environ["COZY_YT_REFRESH_TOKEN"], "grant_type": "refresh_token"})
        if r.status_code != 200:
            raise RuntimeError(f"YouTube sign-in failed ({r.status_code}): {r.text[:300]}")
        self.h = {"Authorization": f"Bearer {r.json()['access_token']}"}
        chans = self.get("channels", part="snippet,contentDetails", mine="true").get("items", [])
        ch = next((c for c in chans if re.search(r"ember|cozy", c["snippet"]["title"], re.I)), None)
        if not ch:
            # Never touch another channel by mistake.
            raise RuntimeError("The YouTube sign-in is not for Ember and Snowfall (found: "
                               + ", ".join(c["snippet"]["title"] for c in chans) + ")")
        self.uploads = ch["contentDetails"]["relatedPlaylists"]["uploads"]

    def get(self, what, **params):
        r = requests.get(f"{self.API}/{what}", headers=self.h, params=params, timeout=60)
        r.raise_for_status()
        return r.json()

    def recent(self):
        items = self.get("playlistItems", part="snippet", playlistId=self.uploads, maxResults=50).get("items", [])
        return [(i["snippet"]["title"], i["snippet"]["resourceId"]["videoId"], i["snippet"].get("publishedAt", ""))
                for i in items]

    def set_thumbnail(self, video_id, jpg_bytes):
        r = requests.post("https://www.googleapis.com/upload/youtube/v3/thumbnails/set", timeout=120,
                          params={"videoId": video_id, "uploadType": "media"}, data=jpg_bytes,
                          headers={**self.h, "Content-Type": "image/jpeg"})
        if r.status_code != 200:
            raise RuntimeError(f"thumbnails.set {r.status_code}: {r.text[:300]}")


def slot_when(d, slot):
    """When the slot's video goes out: its own repost time if it was booked again, else POST_TIME that day."""
    if slot.get("repost_at"):
        return dt.datetime.fromisoformat(slot["repost_at"]).astimezone(TZ)
    day = dt.date.fromisoformat(d)
    return dt.datetime(day.year, day.month, day.day, *POST_TIME, tzinfo=TZ)


def set_due_thumbnails(state, now):
    """After Buffer has published a video, put its thumbnail on YouTube."""
    due = []
    for d, slot in sorted(state["slots"].items()):
        when = slot_when(d, slot)
        if (slot.get("thumb") and slot.get("thumb_set") is None and now >= when
                and when.date() >= now.date() - dt.timedelta(days=THUMB_DAYS)):
            due.append((d, slot))
    if not due:
        return
    if not all(os.environ.get(k) for k in ("COZY_YT_CLIENT_ID", "COZY_YT_CLIENT_SECRET", "COZY_YT_REFRESH_TOKEN")):
        for d, slot in due:
            if not slot.get("thumb_noted"):
                log(f"{d}: no YouTube secrets yet - upload this thumbnail in YouTube Studio by hand: {slot['thumb']}")
                slot["thumb_noted"] = True
        save_state(state)
        return
    yt = YouTube()
    videos = yt.recent()
    for d, slot in due:
        match = [v for t, v, _ in videos if t.strip() == slot["title"].strip()]
        if not match:
            log(f"{d}: video not on YouTube yet (looked for '{slot['title']}'), will try again next run")
            continue
        try:
            img = requests.get(slot["thumb"], timeout=120)
            img.raise_for_status()
            yt.set_thumbnail(match[0], img.content)
            slot["thumb_set"] = match[0]
            log(f"{d}: thumbnail set on https://youtu.be/{match[0]}")
        except Exception as e:
            log(f"{d}: setting the thumbnail FAILED: {e}")
        save_state(state)


def buffer_post(key, pid):
    last = None
    for sel in ("id status text dueAt sentAt error { message }", "id status text dueAt sentAt error",
                "id status text dueAt sentAt"):
        try:
            return gql(key, "query($input: PostInput!) { post(input: $input) { %s } }" % sel,
                       {"input": {"id": pid}})["post"]
        except RuntimeError as e:
            last = e
    raise last


def delete_post(key, pid):
    for q in ('mutation { deletePost(input: {id: %s}) { __typename } }',
              'mutation { deletePost(id: %s) { __typename } }'):
        try:
            gql(key, q % json.dumps(pid))
            return True
        except Exception as e:
            err = e
    log(f"   could not delete Buffer post {pid}: {err}")
    return False


def repost(key, ch, state, d, now):
    """A booked video never reached YouTube: find out why, then book the same video again."""
    slot = state["slots"].get(d) or sys.exit(f"No video booked for {d}")
    p = buffer_post(key, slot["post_id"])
    log(f"{d}: Buffer post {slot['post_id']} status={p.get('status')} due={p.get('dueAt')} "
        f"sent={p.get('sentAt')} error={json.dumps(p.get('error'))}")
    if p.get("status") in ("sent", "sending"):
        log("   Buffer says it was sent - not booking it again")
        return
    rel = Releases().get(slot["release"])
    url = next((a["browser_download_url"] for a in (rel or {}).get("assets", []) if a["name"].endswith(".mp4")), None)
    if not url:
        sys.exit(f"   the hosted video for {d} is gone ({slot['release']}) - it would have to be rendered again")
    text = p.get("text") or ""
    when = (dt.datetime.fromisoformat(os.environ["REPOST_AT"]).astimezone(TZ) if os.environ.get("REPOST_AT")
            else now + dt.timedelta(minutes=20))
    delete_post(key, slot["post_id"])
    for attempt in range(3):
        try:
            pid = schedule(key, ch, slot["title"], text, url, when)
            break
        except RuntimeError as e:
            log(f"   booking for {when:%a %b %d %I:%M %p} CT refused: {e}")
            if "limit" not in str(e).lower() or attempt == 2:
                raise
            nxt = (when + dt.timedelta(days=1)).date()
            when = dt.datetime(nxt.year, nxt.month, nxt.day, 10, 0, tzinfo=TZ)
    slot.update({"post_id": pid, "repost_at": when.isoformat(), "reposted_from": p.get("id")})
    slot.pop("thumb_set", None)
    save_state(state)
    log(f"   booked again for {when:%a %b %d %I:%M %p} CT (Buffer post {pid})")


def main():
    pix_key = os.environ.get("PIXABAY_API_KEY") or sys.exit("Add the PIXABAY_API_KEY secret.")
    state = load_state()
    now = dt.datetime.now(TZ)

    if THUMBS_ONLY:
        backfill_thumbs(state, now)
        set_due_thumbnails(state, now)
        return

    if PROBE:
        day = now.date()
        v = produce(pix_key, state, day, "cozy-probe")
        log(f"   PROBE ok: {v['url']}")
        log("   description preview:\n" + v["text"])
        state["probe"] = {"url": v["url"], "title": v["title"], "thumb": v.get("thumb"), "at": now.isoformat()}
        save_state(state)
        return

    key = os.environ.get("COZY_BUFFER_API_KEY")
    if not key and not DRY:
        sys.exit("Add the COZY_BUFFER_API_KEY secret (the Buffer account that has the Cozy Corners YouTube channel).")
    ch = cozy_channel(key) if key else None
    if ch:
        log(f"Buffer channel: {ch.get('displayName') or ch['name']}")

    if REPOST:
        repost(key, ch, state, REPOST, now)
        return

    # Clean up hosted files of videos that went out a while ago.
    if not DRY:
        rel = Releases()
        for d, slot in state["slots"].items():
            if slot.get("release") and slot_when(d, slot).date() < now.date() - dt.timedelta(days=KEEP_RELEASE_DAYS):
                rel.delete(slot["release"])
                slot.pop("release")
                log(f"{d}: removed hosted file")
        if state.get("probe") and now.date().isoformat() > state["probe"]["at"][:10]:
            rel.delete("cozy-probe")
            state.pop("probe")
        save_state(state)

    for n in range(DAYS_AHEAD + 1):
        day = (now + dt.timedelta(days=n)).date()
        when = dt.datetime(day.year, day.month, day.day, *POST_TIME, tzinfo=TZ)
        slot = state["slots"].get(day.isoformat())
        if when - now < dt.timedelta(hours=2) or (slot and slot.get("clips")):
            continue
        try:
            if DRY:
                make_one(pix_key, state, day)
                continue
            tag = f"cozy-{day:%Y%m%d}-s"
            v = produce(pix_key, state, day, tag)
            if slot:   # queued single-clip video: replace it with the slideshow
                pid = replace_post(key, ch, slot["post_id"], v["title"], v["text"], v["url"], when)
                log(f"   replaced queued post for {when:%a %b %d %I:%M %p} CT (Buffer post {pid})")
                if slot.get("release") and slot["release"] != tag:
                    Releases().delete(slot["release"])
            else:
                pid = schedule(key, ch, v["title"], v["text"], v["url"], when)
                log(f"   scheduled for {when:%a %b %d %I:%M %p} CT (Buffer post {pid})")
            for h in v["hits"]:
                state["used"][str(h["id"])] = day.isoformat()
            state["slots"][day.isoformat()] = {"theme": v["theme"], "title": v["title"], "release": tag,
                                               "post_id": pid, "clips": [h["pageURL"] for h in v["hits"]]}
            if v.get("thumb"):
                state["slots"][day.isoformat()]["thumb"] = v["thumb"]
            save_state(state)
        except Exception as e:
            log(f"   FAILED: {e}")
            if "limit" in str(e).lower():
                break

    if not DRY:
        try:
            backfill_thumbs(state, now)
            set_due_thumbnails(state, now)
        except Exception as e:
            log(f"thumbnails FAILED: {e}")

if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
        if LOG.exists():
            LOG.write_text("\n".join(LOG.read_text().splitlines()[-1500:]) + "\n")
