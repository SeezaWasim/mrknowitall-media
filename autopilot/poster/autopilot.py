"""Mr. Know It All autopilot.

Each run:
  1. Finds the next posting slots (11:30 AM and 6:30 PM US Central) that aren't booked yet.
  2. For each open slot in the next ~30 hours, takes the oldest topic pack from queue/,
     makes the video, uploads it to GitHub Pages and schedules it in Buffer on
     Instagram (Reel) and YouTube (Short).
  3. Removes old videos from GitHub once they've been posted.

Usage (from the MoneyPrinterTurbo folder, via uv):
  uv run python ../poster/autopilot.py            # normal run
  uv run python ../poster/autopilot.py --dry-run  # show what it would do
"""
import argparse
import base64
import datetime as dt
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

HERE = pathlib.Path(__file__).resolve().parent          # .../Faceless_Videos/poster
ROOT = HERE.parent                                       # .../Faceless_Videos
QUEUE, USED, FAILED, MADE = ROOT / "queue", ROOT / "queue" / "used", ROOT / "queue" / "failed", ROOT / "made"
STATE = HERE / "state.json"
LOG = HERE / "autopilot.log"
SECRETS = pathlib.Path.home() / ".mrknowitall" / "secrets.json"


def load_secrets():
    """Keys come from environment variables in the cloud (GitHub Actions secrets), or the Mac's secrets.json."""
    import os
    sec = load_json(SECRETS, {})
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    env = {"buffer_api_key": os.environ.get("BUFFER_API_KEY"),
           "github_token": os.environ.get("GITHUB_TOKEN"),
           "github_user": repo.split("/")[0] if repo else None,
           "github_repo": repo.split("/")[1] if repo else None}
    sec.update({k: v for k, v in env.items() if v})
    return sec
REPORT = HERE / "setup_report.json"

TZ = ZoneInfo("America/Chicago")
SLOT_TIMES = [(11, 30), (18, 30)]      # US Central
LOOKAHEAD_HOURS = 96                   # fill slots up to 4 days ahead so posts keep going while the Mac is off (MAX_QUEUED still caps it)
MIN_LEAD_MIN = 60                      # don't book a slot that starts in under an hour
KEEP_MEDIA_DAYS = 2                    # delete hosted video this long after it posts
BUFFER_API = "https://api.buffer.com"
MAX_QUEUED = 9                         # Buffer free plan holds 10 queued posts per channel; keep 1 spare


class BufferFull(Exception):
    pass


def log(msg):
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def load_json(p, default):
    try:
        return json.loads(pathlib.Path(p).read_text())
    except Exception:
        return default


# ---------------------------------------------------------------- slots
def upcoming_slots(now_utc):
    now_local = now_utc.astimezone(TZ)
    out = []
    for d in range(0, 4):
        day = (now_local + dt.timedelta(days=d)).date()
        for h, m in SLOT_TIMES:
            s = dt.datetime(day.year, day.month, day.day, h, m, tzinfo=TZ)
            if s - now_local >= dt.timedelta(minutes=MIN_LEAD_MIN) and \
               s - now_local <= dt.timedelta(hours=LOOKAHEAD_HOURS):
                out.append(s.astimezone(dt.timezone.utc))
    return out


def iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


# ---------------------------------------------------------------- GitHub
class GitHub:
    def __init__(self, user, repo, token, branch="main"):
        self.base = f"https://api.github.com/repos/{user}/{repo}"
        self.pages = f"https://{user.lower()}.github.io/{repo}/"
        self.branch = branch
        self.h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}

    def _req(self, method, path, **kw):
        for attempt in range(3):
            r = requests.request(method, self.base + path, headers=self.h, timeout=300, **kw)
            if r.status_code != 401 or attempt == 2:
                break
            # GitHub sometimes rejects a valid token on large uploads; check it and retry
            ok = requests.get(self.base, headers=self.h, timeout=30).status_code == 200
            log(f"   GitHub said 'Bad credentials' (token still valid: {ok}) - retrying in 30s...")
            time.sleep(30)
        if r.status_code >= 300:
            raise RuntimeError(f"GitHub {method} {path} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.text else {}

    def commit(self, add=None, delete=None, message="update"):
        """add: {repo_path: local_file}, delete: [repo_path]"""
        ref = self._req("GET", f"/git/ref/heads/{self.branch}")
        head = ref["object"]["sha"]
        base_tree = self._req("GET", f"/git/commits/{head}")["tree"]["sha"]
        entries = []
        for rp, lf in (add or {}).items():
            data = pathlib.Path(lf).read_bytes() if lf else b""
            blob = self._req("POST", "/git/blobs",
                             json={"content": base64.b64encode(data).decode(), "encoding": "base64"})
            entries.append({"path": rp, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        for rp in (delete or []):
            entries.append({"path": rp, "mode": "100644", "type": "blob", "sha": None})
        tree = self._req("POST", "/git/trees", json={"base_tree": base_tree, "tree": entries})
        c = self._req("POST", "/git/commits", json={"message": message, "tree": tree["sha"], "parents": [head]})
        self._req("PATCH", f"/git/refs/heads/{self.branch}", json={"sha": c["sha"]})

    def check(self):
        r = requests.get(self.base, headers=self.h, timeout=30)
        if r.status_code == 401:
            raise PermissionError("GitHub token was rejected (Bad credentials). Run poster/setup_posting.command "
                                  "and paste a new token when it asks.")
        if r.status_code != 200:
            raise RuntimeError(f"GitHub repo check failed: {r.status_code} {r.text[:200]}")

    def exists(self, rp):
        r = requests.get(self.base + f"/contents/{rp}", headers=self.h, timeout=30)
        return r.status_code == 200

    def wait_public(self, rp, timeout_s=900):
        url = self.pages + rp
        t0 = time.time()
        while time.time() - t0 < timeout_s:
            try:
                r = requests.head(url, timeout=30, allow_redirects=False)
                if r.status_code == 200 and "video" in r.headers.get("content-type", ""):
                    return url
            except requests.RequestException:
                pass
            time.sleep(20)
        raise RuntimeError(f"Video never became public at {url}")


def shrink_for_upload(mp4):
    """Make a smaller copy for hosting (Instagram/YouTube recompress anyway)."""
    web = mp4.with_name(mp4.stem + ".web.mp4")
    if web.exists() and web.stat().st_mtime >= mp4.stat().st_mtime:
        return web
    try:
        import imageio_ffmpeg
        ff = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        ff = shutil.which("ffmpeg") or "ffmpeg"
    subprocess.run([ff, "-v", "error", "-y", "-i", str(mp4), "-c:v", "libx264", "-preset", "veryfast",
                    "-crf", "26", "-maxrate", "3000k", "-bufsize", "6000k", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(web)], check=True)
    return web


# ---------------------------------------------------------------- Buffer
CREATE = """
mutation($input: CreatePostInput!) {
  createPost(input: $input) {
    __typename
    ... on PostActionSuccess { post { id dueAt status } }
    ... on MutationError { message }
  }
}"""


def buffer_create(key, inp):
    r = requests.post(BUFFER_API, json={"query": CREATE, "variables": {"input": inp}},
                      headers={"Authorization": f"Bearer {key}"}, timeout=120)
    data = r.json()
    if data.get("errors"):
        raise RuntimeError(f"Buffer error: {json.dumps(data['errors'])[:500]}")
    res = data["data"]["createPost"]
    if res["__typename"] == "PostLimitReachedError":
        raise BufferFull(res.get("message") or "Buffer queue limit reached")
    if res["__typename"] != "PostActionSuccess":
        raise RuntimeError(f"Buffer refused the post ({res['__typename']}): {res.get('message')}")
    return res["post"]


TAGLINE = "🧠 Be the smart one in your group. Follow for 2 facts a day, under a minute."
SAVE_LINE = "🔖 Save this so you can drop it on your friends later."
PLATFORMS = ("instagram", "youtube", "tiktok")
YT_SEPARATE = os.environ.get("YT_SEPARATE", "1") != "0"  # separate no-gameplay cut for YouTube
# 7-day test (Muse review, Dec 22): every platform gets the full-screen cut (no gameplay) for slots
# before this date (US Central). Compare median plays with the split-screen median (136) after it.
FULLSCREEN_TEST_UNTIL = dt.date.fromisoformat(os.environ.get("FULLSCREEN_TEST_UNTIL", "2027-01-02"))


def find_pack(name):
    for d in (USED, QUEUE):
        p = d / f"{name}.json"
        if p.exists():
            return json.loads(p.read_text())
    return None


def build_caption(pack, platform):
    """Per-platform text: hook, search keywords, tagline and at most 5 hashtags (IG/TikTok cap)."""
    import re
    hook = pack["caption"].split("\n\n")[0].strip()
    tags = pack.get("hashtags") or re.findall(r"#\w+", pack["caption"])
    tags = [t if t.startswith("#") else "#" + t for t in tags]
    tags = [t for t in tags if t.lower() != "#shorts"][:5]
    kw = pack.get("search_keywords") or []
    parts = [hook]
    if pack.get("comment_prompt"):
        parts.append("💬 " + pack["comment_prompt"])
    if platform in ("instagram", "tiktok"):
        parts.append(SAVE_LINE)
    if platform == "youtube":
        if kw:
            parts.append("In this Short: " + ", ".join(kw) + ".")
        parts += [TAGLINE, " ".join(tags[:5])]
    else:
        parts.append(TAGLINE)
        if kw:
            parts.append("Topics: " + ", ".join(kw))
        parts.append(" ".join(tags))
    return "\n\n".join(p for p in parts if p)


def platform_metadata(pack, platform):
    title = pack["youtube_title"][:100]
    if platform == "instagram":
        return {"instagram": {"type": "reel", "shouldShareToFeed": True}}
    if platform == "youtube":
        return {"youtube": {"title": title, "type": "short", "categoryId": "27", "privacy": "public",
                            "madeForKids": False, "notifySubscribers": True, "embeddable": True,
                            "license": "youtube"}}
    if platform == "tiktok":
        return {"tiktok": {"title": title.replace("#Shorts", "").strip()[:90]}}
    return None


def create_one(key, ch, pack, video_url, slot):
    inp = {
        "channelId": ch["id"],
        "text": build_caption(pack, ch["service"]),
        "schedulingType": "automatic",
        "mode": "customScheduled",
        "dueAt": iso(slot),
        "needsApproval": False,
        "assets": [{"video": {"url": video_url, "metadata": {"thumbnailOffset": 1500,
                                                             "title": pack["youtube_title"][:100]}}}],
    }
    md = platform_metadata(pack, ch["service"])
    if md:
        inp["metadata"] = md
    # Pin the two-choice question as the first comment on Instagram (a paid Buffer feature: if the
    # plan refuses it, post without it for the rest of this run; FIRST_COMMENT=0 turns it off).
    if ch["service"] == "instagram" and pack.get("comment_prompt") and FIRST_COMMENT["on"]:
        inp["metadata"]["instagram"]["firstComment"] = pack["comment_prompt"]
        try:
            post = buffer_create(key, inp)
            log(f"   scheduled on {ch['service']} for {slot.astimezone(TZ):%a %b %d %I:%M %p} CT "
                f"with first comment (post {post['id']})")
            return post["id"]
        except BufferFull:
            raise
        except Exception as e:
            log(f"   Buffer refused the first comment ({str(e)[:160]}) - posting without it")
            FIRST_COMMENT["on"] = False
            del inp["metadata"]["instagram"]["firstComment"]
    post = buffer_create(key, inp)
    log(f"   scheduled on {ch['service']} for {slot.astimezone(TZ):%a %b %d %I:%M %p} CT (post {post['id']})")
    return post["id"]


FIRST_COMMENT = {"on": os.environ.get("FIRST_COMMENT", "1") != "0"}


def schedule_posts(key, channels, pack, video_url, slot, urls=None):
    out = {}
    for ch in channels:
        if ch["service"] not in PLATFORMS:
            continue
        # Buffer lets this YouTube channel take only 1 post a day: use the evening slot for it.
        if ch["service"] == "youtube" and slot.astimezone(TZ).hour < 12:
            continue
        try:
            out[ch["service"]] = create_one(key, ch, pack, (urls or {}).get(ch["service"], video_url), slot)
        except BufferFull:
            raise
        except Exception as e:
            if not out and ch is channels[-1]:
                raise
            log(f"   {ch['service']} post failed: {e}")
    if not out:
        raise RuntimeError("no platform accepted the post")
    return out


SCHEDULE_CSV = HERE / "schedule_log.csv"


def write_schedule_csv(state):
    """Planned/scheduled/posted list for every platform (open in Numbers/Excel)."""
    import csv
    now = dt.datetime.now(dt.timezone.utc)
    rows = []
    for b in sorted(state["booked"], key=lambda b: b["slot"]):
        slot = dt.datetime.fromisoformat(b["slot"].replace("Z", "+00:00"))
        status = "Posted (time passed)" if slot <= now else "Scheduled"
        title = (find_pack(b["pack"]) or {}).get("youtube_title", "")
        for plat, pid in b.get("post_ids", {}).items():
            rows.append([slot.astimezone(TZ).strftime("%Y-%m-%d %I:%M %p"),
                         slot.astimezone(ZoneInfo("Asia/Karachi")).strftime("%Y-%m-%d %I:%M %p"),
                         plat.capitalize(), b["pack"], title, status, pid, b.get("url", "")])
    for p in sorted(QUEUE.glob("*.json")):
        title = json.loads(p.read_text()).get("youtube_title", "")
        rows.append(["", "", "All", p.stem, title, "Planned (in queue)", "", ""])
    with open(SCHEDULE_CSV, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Slot (US Central)", "Slot (Pakistan)", "Platform", "Script", "Title", "Status",
                    "Buffer post ID", "Video link"])
        w.writerows(rows)


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    secrets = load_secrets()
    report = load_json(REPORT, {})
    if not secrets.get("buffer_api_key") or not secrets.get("github_token"):
        sys.exit("Keys missing - set the BUFFER_API_KEY secret (cloud) or run poster/setup_posting.command (Mac).")
    import buffer_tools
    state0 = load_json(STATE, {"booked": []})
    key = secrets["buffer_api_key"]
    orgs = report.get("buffer", {}).get("organizations", [])
    channels = report.get("buffer", {}).get("channels", [])
    last_sync = state0.get("last_sync")
    sync_due = not last_sync or (dt.datetime.now(dt.timezone.utc) -
                                 dt.datetime.fromisoformat(last_sync)) > dt.timedelta(hours=6)
    if sync_due or buffer_tools.JOBS.exists():
        try:
            channels, orgs = buffer_tools.refresh_channels(key, log)
        except Exception as e:
            log(f"(could not refresh Buffer channels: {e})")
    channels = [c for c in channels if c["service"] in PLATFORMS]
    if buffer_tools.JOBS.exists():
        log("Running one-off jobs from jobs.json...")
        buffer_tools.run_jobs(key, state0, channels, find_pack, build_caption, platform_metadata,
                              lambda ch, pack, url, slot: create_one(key, ch, pack, url, slot), log)
        STATE.write_text(json.dumps(state0, indent=2))
    if sync_due:
        try:
            buffer_tools.save_insights(key, orgs, state0, log)
        except Exception as e:
            log(f"(could not read insights: {e})")
        state0["last_sync"] = dt.datetime.now(dt.timezone.utc).isoformat()
        STATE.write_text(json.dumps(state0, indent=2))
    gh = GitHub(secrets["github_user"], secrets["github_repo"], secrets["github_token"],
                report.get("github", {}).get("default_branch", "main"))

    for d in (QUEUE, USED, FAILED, MADE):
        d.mkdir(parents=True, exist_ok=True)
    state = load_json(STATE, {"booked": []})
    booked = {b["slot"] for b in state["booked"]}
    now = dt.datetime.now(dt.timezone.utc)

    # 1. clean up hosted videos that have already posted
    old = [b for b in state["booked"] if b.get("repo_path") and not b.get("cleaned")
           and dt.datetime.fromisoformat(b["slot"].replace("Z", "+00:00")) < now - dt.timedelta(days=KEEP_MEDIA_DAYS)]
    if old and not args.dry_run:
        try:
            gh.commit(delete=[b["repo_path"] for b in old], message="clean up posted videos")
            for b in old:
                b["cleaned"] = True
                for f in (MADE / f"{b['pack']}.mp4", MADE / f"{b['pack']}.web.mp4"):
                    try:
                        f.unlink()
                    except OSError:
                        pass
            log(f"Cleaned {len(old)} old video(s) from GitHub.")
        except Exception as e:
            log(f"Cleanup skipped: {e}")

    try:
        gh.check()
    except Exception as e:
        log(f"STOPPED: {e}")
        return

    # 2. fill open slots (but never overfill Buffer's queue)
    waiting = [b for b in state["booked"]
               if dt.datetime.fromisoformat(b["slot"].replace("Z", "+00:00")) > now]
    if len(waiting) >= MAX_QUEUED:
        log(f"Buffer queue is full ({len(waiting)} posts waiting per channel) - pausing until some go out.")
        STATE.write_text(json.dumps(state, indent=2))
        return
    # Guard against double-booking (e.g. the Mac copy of the autopilot still running):
    # skip slots that already have a post in Buffer, and topics whose hook is already scheduled or sent.
    taken_slots, taken_text = set(), ""
    try:
        for o in orgs:
            for p in buffer_tools.list_posts(key, o["id"], ["scheduled", "sent", "sending"]):
                if p.get("dueAt"):
                    taken_slots.add(iso(dt.datetime.fromisoformat(p["dueAt"].replace("Z", "+00:00"))))
                taken_text += (p.get("text") or "") + "\n"
    except Exception as e:
        log(f"(could not check Buffer for existing posts: {e})")
    open_slots = [s for s in upcoming_slots(now) if iso(s) not in booked and iso(s) not in taken_slots
                  ][:MAX_QUEUED - len(waiting)]
    packs = []
    for pp in sorted(QUEUE.glob("*.json")):
        hook = json.loads(pp.read_text())["caption"].split("\n\n")[0].strip()
        if hook and hook in taken_text:
            log(f"{pp.stem} is already in Buffer (posted from elsewhere) - marking it used.")
            if not args.dry_run:
                shutil.move(str(pp), USED / pp.name)
            continue
        packs.append(pp)
    log(f"Open slots: {len(open_slots)} | topic packs waiting: {len(packs)}")
    if not open_slots:
        log("Nothing to do - upcoming slots are already booked.")
    for slot in open_slots:
        if not packs:
            log("Queue is empty - waiting for new topic packs.")
            break
        pack_path = packs.pop(0)
        pack = json.loads(pack_path.read_text())
        # date-bound packs (e.g. a meteor shower) carry "post_by": skip them once that date has passed
        while pack.get("post_by") and slot.astimezone(TZ).date() > dt.date.fromisoformat(pack["post_by"]):
            log(f"{pack_path.stem} had to post by {pack['post_by']} - too late, moving it to queue/failed.")
            if not args.dry_run:
                shutil.move(str(pack_path), FAILED / pack_path.name)
            if not packs:
                pack = None
                break
            pack_path = packs.pop(0)
            pack = json.loads(pack_path.read_text())
        if pack is None:
            log("Queue is empty - waiting for new topic packs.")
            break
        name = pack_path.stem
        log(f"Slot {slot.astimezone(TZ):%a %b %d %I:%M %p} CT <- {name}: {pack['youtube_title']}")
        if args.dry_run:
            continue
        try:
            mp4 = (ROOT / pack["video"]) if pack.get("video") else (MADE / f"{name}.mp4")
            raw = mp4.with_name(mp4.stem + ".raw.mp4")
            fullscreen = slot.astimezone(TZ).date() < FULLSCREEN_TEST_UNTIL
            if not mp4.exists():
                log(f"   making video ({'full-screen test' if fullscreen else 'split screen'}, 5-15 min)...")
                env = {**os.environ, "KEEP_RAW": "1"}
                if fullscreen:
                    env["NO_GAMEPLAY"] = "1"
                subprocess.run(["bash", str(ROOT / "make_video.sh"), str(pack_path), str(mp4)], check=True,
                               env=env)
            # YouTube gets its own cut (full-screen story, no gameplay) so it isn't an exact
            # copy of the TikTok/Instagram upload.
            yt_mp4 = mp4.with_name(mp4.stem + ".yt.mp4")
            if YT_SEPARATE and not fullscreen and not yt_mp4.exists() and raw.exists():
                log("   making the YouTube cut...")
                try:
                    subprocess.run(["bash", str(ROOT / "make_video.sh"), str(pack_path), str(yt_mp4)], check=True,
                                   env={**os.environ, "NO_GAMEPLAY": "1", "RAW_IN": str(raw)})
                except subprocess.CalledProcessError as e:
                    log(f"   YouTube cut failed ({e}); YouTube gets the normal video")
            raw.unlink(missing_ok=True)
            if not gh.exists(".nojekyll"):
                gh.commit(add={".nojekyll": None}, message="serve files as-is")
            repo_path = f"v/{name}.mp4"
            web = shrink_for_upload(mp4)
            log(f"   uploading to GitHub ({web.stat().st_size/1e6:.1f} MB)...")
            for attempt in range(3):
                try:
                    gh.commit(add={repo_path: web}, message=f"add {name}")
                    break
                except requests.RequestException as e:
                    if attempt == 2:
                        raise
                    log(f"   upload interrupted ({e.__class__.__name__}), retrying in {30*(attempt+1)}s...")
                    time.sleep(30 * (attempt + 1))
            url = gh.wait_public(repo_path)
            log(f"   public at {url}")
            urls = {}
            if yt_mp4.exists():
                yt_path = f"v/{name}.yt.mp4"
                gh.commit(add={yt_path: shrink_for_upload(yt_mp4)}, message=f"add {name} (YouTube cut)")
                urls["youtube"] = gh.wait_public(yt_path)
                log(f"   YouTube cut public at {urls['youtube']}")
            ids = schedule_posts(secrets["buffer_api_key"], channels, pack, url, slot, urls)
            state["booked"].append({"slot": iso(slot), "pack": name, "repo_path": repo_path,
                                    "url": url, "post_ids": ids,
                                    "layout": "full" if fullscreen else "split"})
            STATE.write_text(json.dumps(state, indent=2))
            shutil.move(str(pack_path), USED / pack_path.name)
        except BufferFull as e:
            log(f"   Buffer queue is full ({e}) - pausing; this video will be scheduled once posts go out.")
            break
        except subprocess.CalledProcessError as e:
            if e.returncode == 3:
                log("   Pixabay is temporarily blocking searches - pausing until the next check (not counted as a failure).")
                break
            tries = state.setdefault("tries", {})
            tries[name] = tries.get(name, 0) + 1
            if tries[name] >= 3:
                log(f"   FAILED 3 times, moving to queue/failed: {e}")
                shutil.move(str(pack_path), FAILED / pack_path.name)
            else:
                log(f"   failed (try {tries[name]} of 3), will retry next check: {e}")
            STATE.write_text(json.dumps(state, indent=2))
            break
        except Exception as e:
            tries = state.setdefault("tries", {})
            tries[name] = tries.get(name, 0) + 1
            if tries[name] >= 3:
                log(f"   FAILED 3 times, moving to queue/failed: {e}")
                shutil.move(str(pack_path), FAILED / pack_path.name)
            else:
                log(f"   failed (try {tries[name]} of 3), will retry next check: {e}")
            STATE.write_text(json.dumps(state, indent=2))
            break  # don't hammer the footage sites; try again on the next check
    STATE.write_text(json.dumps(state, indent=2))
    try:
        write_schedule_csv(state)
    except Exception as e:
        log(f"(schedule log not updated: {e})")


if __name__ == "__main__":
    main()
