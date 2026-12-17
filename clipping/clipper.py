#!/usr/bin/env python3
"""Cloud clipper for Seeza's clipping campaigns.

  make  - find new streams for each enabled campaign, transcribe them, let Gemini pick the
          best moments, cut each into a vertical 1080x1920 clip with a hook and burned-in
          captions, and add it to the posting queue (clipping/queue/).
  post  - fill open posting slots (campaign post_times_utc, up to lookahead_hours ahead) by
          hosting the next queued clip on GitHub Pages and scheduling it in Buffer.
  clean - delete hosted copies of clips whose posts went out more than a day ago.

Env: GEMINI_API_KEY (make), BUFFER_API_KEY (post), GITHUB_TOKEN + GITHUB_REPOSITORY (post/clean,
set automatically in GitHub Actions). WHISPER_MODEL (default base.en).
Run locally with --review-dir DIR to also copy finished clips somewhere you can watch them.
"""
import argparse
import datetime as dt
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET

import requests

HERE = pathlib.Path(__file__).resolve().parent
QUEUE = HERE / "queue"
WORK = HERE / "work"
STATE_FILE = HERE / "state.json"
CAMPAIGNS_FILE = HERE / "campaigns.json"
ASSETS = HERE / "assets"
BUFFER_API = "https://api.buffer.com"
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-latest")
W, H = 1080, 1920
UTC = dt.timezone.utc


def log(m):
    print(f"{dt.datetime.now(UTC):%Y-%m-%d %H:%M:%S} UTC  {m}", flush=True)


def now():
    return dt.datetime.now(UTC)


def iso(t):
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"vods": {}, "queue": [], "posted": []}


def save_state(s):
    STATE_FILE.write_text(json.dumps(s, indent=1, ensure_ascii=False) + "\n")


def campaigns(only=None):
    cs = json.loads(CAMPAIGNS_FILE.read_text())["campaigns"]
    return [c for c in cs if (c["id"] == only if only else c.get("enabled"))]


def ytdlp(*args, capture=True):
    cmd = [sys.executable, "-m", "yt_dlp", "--no-update", "--no-warnings", *args]
    r = subprocess.run(cmd, capture_output=capture, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"yt-dlp failed: {(r.stderr or '')[-800:]}")
    return r.stdout


def ffmpeg_bin():
    return shutil.which("ffmpeg") or "ffmpeg"


# ------------------------------------------------------------------ finding new streams
def discover(c):
    out = []
    cutoff = now() - dt.timedelta(days=c.get("max_vod_age_days", 30))
    for src in c["sources"]:
        pat = re.compile(src.get("title_must_match") or ".")
        try:
            if src["type"] == "twitch":
                url = f"https://www.twitch.tv/{src['channel']}/videos?filter=archives&sort=time"
                lines = []
                for attempt in range(3):  # Twitch sometimes answers with an empty list
                    lines = [ln for ln in ytdlp("--flat-playlist", "--print", "%(id)s\t%(title)s", url).splitlines() if ln.strip()]
                    if lines:
                        break
                    time.sleep(20)
                log(f"[{c['id']}] {src['channel']}: {len(lines)} past stream(s) listed")
                for ln in lines[:15]:
                    vid, _, title = ln.partition("\t")
                    vid = vid.lstrip("v")
                    if pat.search(title):
                        out.append({"id": f"twitch-{vid}", "url": f"https://www.twitch.tv/videos/{vid}", "title": title})
            elif src["type"] == "youtube":
                feed = f"https://www.youtube.com/feeds/videos.xml?channel_id={src['channel_id']}"
                xml = urllib.request.urlopen(urllib.request.Request(feed, headers={"User-Agent": "Mozilla/5.0"}), timeout=30).read()
                ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
                for e in ET.fromstring(xml).findall("a:entry", ns):
                    title = e.findtext("a:title", "", ns)
                    pub = dt.datetime.fromisoformat(e.findtext("a:published", "", ns))
                    vid = e.findtext("yt:videoId", "", ns)
                    if pat.search(title) and pub >= cutoff:
                        out.append({"id": f"yt-{vid}", "url": f"https://www.youtube.com/watch?v={vid}", "title": title})
        except Exception as e:  # one bad source should not stop the others
            log(f"[{c['id']}] could not list {src}: {e}")
    return out


def vod_info(url):
    return json.loads(ytdlp("-J", url))


# ------------------------------------------------------------------ transcript
def transcribe(audio, cache):
    if cache.exists():
        return json.loads(cache.read_text())
    from faster_whisper import WhisperModel
    model_name = os.environ.get("WHISPER_MODEL", "base.en")
    log(f"transcribing with {model_name} ...")
    t0 = time.time()
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    segs, _ = model.transcribe(str(audio), vad_filter=True, word_timestamps=True, beam_size=1)
    out = []
    for s in segs:
        out.append({"s": round(s.start, 2), "e": round(s.end, 2), "t": s.text.strip(),
                    "w": [[round(w.start, 2), round(w.end, 2), w.word.strip()] for w in (s.words or [])]})
    cache.write_text(json.dumps(out))
    log(f"transcribed {len(out)} segments in {time.time() - t0:.0f}s")
    return out


def mmss(x):
    x = int(x)
    return f"{x // 3600:d}:{x % 3600 // 60:02d}:{x % 60:02d}"


def secs(v):
    if isinstance(v, (int, float)):
        return float(v)
    parts = [float(p) for p in str(v).strip().split(":")]
    t = 0.0
    for p in parts:
        t = t * 60 + p
    return t


# ------------------------------------------------------------------ picking moments
def gemini(prompt):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4}}
    for attempt in range(4):
        r = requests.post(url, json=body, headers={"x-goog-api-key": key}, timeout=300)
        if r.status_code in (429, 500, 503) and attempt < 3:
            time.sleep(30 * (attempt + 1))
            continue
        r.raise_for_status()
        txt = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(txt)


def pick_moments(c, info, segs):
    lo, hi = c["clip_seconds"]
    lines = "\n".join(f"[{mmss(s['s'])}] {s['t']}" for s in segs if s["t"])
    prompt = f"""You pick moments from a livestream for short vertical clips (Instagram Reels / TikTok).
Stream title: {info.get('title')}
Streamer/channel: {info.get('uploader') or info.get('channel')}
Campaign brief: {c['what_to_look_for']}

Below is the timestamped transcript (h:mm:ss). Pick up to {c['clips_per_stream'] + 4} standalone moments that
would make people stop scrolling: a funny line, a big reaction, a chaotic event, a quotable quote.
Each clip must be {lo} to {hi} seconds long, start a second or two before the setup, and end right after the payoff.
Do not pick moments that overlap. Skip dead air, ads, menus, "be right back", sponsor reads and anything that
could make the streamer look bad.

Return JSON: a list of objects with keys
 start (h:mm:ss), end (h:mm:ss),
 score (1-10, how likely it is to go viral),
 hook (on-screen hook text, {c.get('hook_style', 'short, all caps, 3 to 6 words')}),
 title (one-line post title, plain English, may include one emoji),
 question (a short question for the caption that invites comments),
 why (one short sentence).

TRANSCRIPT:
{lines}
"""
    res = gemini(prompt)
    if isinstance(res, dict):
        res = next((v for v in res.values() if isinstance(v, list)), [])
    out = []
    for m in res:
        try:
            s, e = secs(m["start"]), secs(m["end"])
        except Exception:
            continue
        if e - s < lo:
            e = s + lo
        if e - s > hi:
            e = s + hi
        if float(m.get("score", 0)) < c.get("min_score", 0):
            continue
        if any(s < o["e"] and e > o["s"] for o in out):
            continue
        out.append({**m, "s": s, "e": e})
    out.sort(key=lambda m: -float(m.get("score", 0)))
    return out[: c["clips_per_stream"]]


# ------------------------------------------------------------------ rendering
def font(size):
    from PIL import ImageFont
    for f in [ASSETS / "font.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/Library/Fonts/Arial Bold.ttf"]:
        if pathlib.Path(f).exists():
            return ImageFont.truetype(str(f), size)
    return ImageFont.load_default(size)


def text_png(text, path, size, box=False, max_w=W - 120):
    from PIL import Image, ImageDraw
    f = font(size)
    d0 = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    words, lines, cur = text.split(), [], ""
    for wd in words:
        trial = (cur + " " + wd).strip()
        if d0.textlength(trial, font=f) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = wd
    if cur:
        lines.append(cur)
    lh = int(size * 1.2)
    img = Image.new("RGBA", (W, lh * len(lines) + 40), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for i, ln in enumerate(lines):
        tw = d.textlength(ln, font=f)
        x, y = (W - tw) / 2, 20 + i * lh
        if box:
            d.rounded_rectangle([x - 24, y - 10, x + tw + 24, y + lh - 4], 18, fill=(255, 255, 255, 240))
            d.text((x, y), ln, font=f, fill=(10, 10, 10, 255))
        else:
            d.text((x, y), ln, font=f, fill=(255, 255, 255, 255), stroke_width=max(4, size // 12), stroke_fill=(0, 0, 0, 255))
    img.save(path)
    return img.size[1]


def caption_chunks(segs, s, e):
    words = [w for sg in segs if sg["e"] >= s and sg["s"] <= e for w in sg["w"] if w[0] >= s - 0.05 and w[1] <= e + 0.05]
    chunks, cur = [], []
    for w in words:
        cur.append(w)
        if len(cur) >= 3 or w[2].endswith((".", "?", "!", ",")) or (cur and w[1] - cur[0][0] > 1.3):
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    out = []
    for i, ch in enumerate(chunks):
        a = ch[0][0] - s
        b = (chunks[i + 1][0][0] - s) if i + 1 < len(chunks) else ch[-1][1] - s + 0.3
        txt = " ".join(x[2] for x in ch).strip().upper()
        txt = re.sub(r"[^\w' ?!.,%$-]", "", txt)
        if txt:
            out.append((max(0, a), max(a + 0.2, min(b, ch[-1][1] - s + 0.6)), txt))
    return out


def render(c, raw, segs, m, out_mp4, tmp):
    dur = m["e"] - m["s"]
    hook_png = tmp / "hook.png"
    text_png(m["hook"].upper(), hook_png, 78, box=True)
    inputs = ["-i", str(raw), "-loop", "1", "-t", f"{dur:.2f}", "-i", str(hook_png)]
    caps = caption_chunks(segs, m["s"], m["e"])
    for i, (_, _, txt) in enumerate(caps):
        p = tmp / f"cap{i:03d}.png"
        text_png(txt, p, 84)
        inputs += ["-loop", "1", "-t", f"{dur:.2f}", "-i", str(p)]
    wm = (HERE.parent / c["watermark"]) if c.get("watermark") else None
    if wm and wm.exists():
        inputs += ["-loop", "1", "-t", f"{dur:.2f}", "-i", str(wm)]
    fg_h = int(W * 9 / 16) // 2 * 2
    fg_y = (H - fg_h) // 2 - 80
    f = [f"[0:v]split=2[bgsrc][fgsrc]",
         f"[bgsrc]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},gblur=sigma=28,eq=brightness=-0.18[bg]",
         f"[fgsrc]scale={W}:{fg_h}:force_original_aspect_ratio=decrease,pad={W}:{fg_h}:(ow-iw)/2:(oh-ih)/2[fg]",
         f"[bg][fg]overlay=0:{fg_y}[v0]",
         f"[v0][1:v]overlay=0:{max(60, fg_y - 360)}[v1]"]
    last = "v1"
    for i, (a, b, _) in enumerate(caps):
        nxt = f"c{i}"
        f.append(f"[{last}][{i + 2}:v]overlay=0:{fg_y + fg_h + 70}:enable='between(t,{a:.2f},{b:.2f})'[{nxt}]")
        last = nxt
    if wm and wm.exists():
        idx = len(caps) + 2
        f.append(f"[{idx}:v]scale=260:-1[wm]")
        f.append(f"[{last}][wm]overlay=W-w-40:{fg_y + 20}[wmo]")
        last = "wmo"
    f.append(f"[{last}]format=yuv420p[vout]")
    cmd = [ffmpeg_bin(), "-v", "error", "-y", *inputs, "-filter_complex", ";".join(f),
           "-map", "[vout]", "-map", "0:a?", "-t", f"{dur:.2f}", "-r", "30",
           "-c:v", "libx264", "-preset", "medium", "-crf", "21", "-c:a", "aac", "-b:a", "160k",
           "-movflags", "+faststart", str(out_mp4)]
    subprocess.run(cmd, check=True)
    end = (HERE.parent / c["end_card"]) if c.get("end_card") else None
    if end and end.exists():
        joined = out_mp4.with_suffix(".end.mp4")
        subprocess.run([ffmpeg_bin(), "-v", "error", "-y", "-i", str(out_mp4), "-i", str(end), "-filter_complex",
                        f"[1:v]scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,fps=30,format=yuv420p,setsar=1[e];"
                        f"[0:v]setsar=1[m];[1:a]aformat=sample_rates=48000:channel_layouts=stereo[ea];"
                        f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo[ma];[m][ma][e][ea]concat=n=2:v=1:a=1[v][a]",
                        "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-crf", "21", "-c:a", "aac",
                        "-movflags", "+faststart", str(joined)], check=True)
        joined.replace(out_mp4)


def slug(t):
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")[:40] or "clip"


def make(args):
    state = load_state()
    QUEUE.mkdir(exist_ok=True)
    WORK.mkdir(exist_ok=True)
    made = 0
    for c in campaigns(args.campaign):
        done = state["vods"].setdefault(c["id"], {})
        queued = sum(1 for q in state["queue"] if q["campaign"] == c["id"])
        if queued >= args.max_queue and not args.campaign:
            log(f"[{c['id']}] {queued} clips already queued, skipping new streams this run")
            continue
        vods = [v for v in discover(c) if v["id"] not in done]
        log(f"[{c['id']}] {len(vods)} new stream(s) to clip")
        for v in vods[: args.max_vods]:
            try:
                made += process_vod(c, v, state, args)
                done[v["id"]] = {"at": iso(now()), "title": v["title"]}
            except Exception as e:
                log(f"[{c['id']}] {v['id']} failed: {e}")
                fails = state.setdefault("fails", {})
                fails[v["id"]] = fails.get(v["id"], 0) + 1
                if fails[v["id"]] >= 3 and "still live" not in str(e):
                    done[v["id"]] = {"at": iso(now()), "title": v["title"], "gave_up": str(e)[:200]}
            save_state(state)
    log(f"made {made} clip(s)")


def process_vod(c, v, state, args):
    info = vod_info(v["url"])
    up = info.get("timestamp") or 0
    if up and dt.datetime.fromtimestamp(up, UTC) < now() - dt.timedelta(days=c.get("max_vod_age_days", 30)):
        log(f"[{c['id']}] {v['id']} is too old, skipping")
        return 0
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise RuntimeError("still live, will try again next run")
    wd = WORK / v["id"]
    wd.mkdir(parents=True, exist_ok=True)
    audio = next(iter(wd.glob("audio.*")), None)
    if not audio:
        log(f"[{c['id']}] downloading audio of '{v['title']}' ({info.get('duration', 0) / 3600:.1f} h)")
        ytdlp("-f", "ba/Audio_Only/worst", "-o", str(wd / "audio.%(ext)s"), v["url"], capture=True)
        audio = next(iter(wd.glob("audio.*")))
    segs = transcribe(audio, wd / "transcript.json")
    moments = pick_moments(c, info, segs)
    log(f"[{c['id']}] picked {len(moments)} moment(s)")
    n = 0
    for i, m in enumerate(moments):
        name = f"{dt.date.today():%Y%m%d}-{c['id']}-{v['id'].split('-')[-1]}-{i + 1:02d}-{slug(m['hook'])}"
        out = QUEUE / f"{name}.mp4"
        if out.exists():
            continue
        tmp = wd / f"m{i:02d}"
        tmp.mkdir(exist_ok=True)
        raw = tmp / "raw.mp4"
        try:
            ytdlp("-f", "bv*[height<=1080]+ba/b[height<=1080]/b", "--download-sections", f"*{m['s']:.2f}-{m['e']:.2f}",
                  "--force-keyframes-at-cuts", "--merge-output-format", "mp4", "-o", str(raw), v["url"])
            render(c, raw, segs, m, out, tmp)
        except Exception as e:
            log(f"   moment {i + 1} failed: {e}")
            continue
        hook_line = m.get("title") or m["hook"].capitalize()
        cap = c["caption_template"].format(hook_line=hook_line, question=m.get("question", ""), title=hook_line).strip()
        meta = {"title": hook_line, "hook": m["hook"], "why": m.get("why"), "score": m.get("score"),
                "source": v["url"], "start": mmss(m["s"]), "end": mmss(m["e"]),
                "captions": {"instagram": cap, "tiktok": cap, "youtube": cap, "default": cap}}
        out.with_suffix(".json").write_text(json.dumps(meta, indent=1, ensure_ascii=False))
        state["queue"].append({"name": name, "campaign": c["id"], "score": m.get("score"), "added": iso(now())})
        if args.review_dir:
            rd = pathlib.Path(args.review_dir).expanduser()
            rd.mkdir(parents=True, exist_ok=True)
            shutil.copy2(out, rd / out.name)
            shutil.copy2(out.with_suffix(".json"), rd / f"{name}.json")
        log(f"   + {name} ({m['e'] - m['s']:.0f}s, score {m.get('score')}): {m['hook']}")
        n += 1
        shutil.rmtree(tmp, ignore_errors=True)
    if not args.keep_work:
        for p in wd.glob("audio.*"):
            p.unlink()
    return n


# ------------------------------------------------------------------ posting
def gql(query, variables=None):
    r = requests.post(BUFFER_API, json={"query": query, "variables": variables or {}},
                      headers={"Authorization": f"Bearer {os.environ['BUFFER_API_KEY']}"}, timeout=120)
    d = r.json()
    if d.get("errors"):
        raise RuntimeError(json.dumps(d["errors"])[:500])
    return d["data"]


def buffer_channels():
    orgs = gql("query { account { organizations { id name } } }")["account"]["organizations"]
    out = []
    for o in orgs:
        out += gql("query { channels(input: {organizationId: %s}) { id name service } }" % json.dumps(o["id"]))["channels"]
    return out


class GitHub:
    def __init__(self):
        self.repo = os.environ["GITHUB_REPOSITORY"]
        owner, name = self.repo.split("/")
        self.base = f"https://api.github.com/repos/{self.repo}"
        self.pages = f"https://{owner.lower()}.github.io/{name}/"
        self.h = {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json"}

    def _req(self, method, path, **kw):
        r = requests.request(method, self.base + path, headers=self.h, timeout=300, **kw)
        if r.status_code >= 300:
            raise RuntimeError(f"GitHub {method} {path} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.text else {}

    def commit(self, add=None, delete=None, message="update"):
        import base64
        head = self._req("GET", "/git/ref/heads/main")["object"]["sha"]
        tree = self._req("GET", f"/git/commits/{head}")["tree"]["sha"]
        entries = []
        for rp, lf in (add or {}).items():
            blob = self._req("POST", "/git/blobs", json={"content": base64.b64encode(pathlib.Path(lf).read_bytes()).decode(), "encoding": "base64"})
            entries.append({"path": rp, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        for rp in delete or []:
            entries.append({"path": rp, "mode": "100644", "type": "blob", "sha": None})
        t = self._req("POST", "/git/trees", json={"base_tree": tree, "tree": entries})
        cm = self._req("POST", "/git/commits", json={"message": message, "tree": t["sha"], "parents": [head]})
        self._req("PATCH", "/git/refs/heads/main", json={"sha": cm["sha"]})

    def wait_public(self, rp, timeout_s=900):
        url = self.pages + rp
        t0 = time.time()
        while time.time() - t0 < timeout_s:
            try:
                r = requests.head(url, timeout=30)
                if r.status_code == 200 and "video" in r.headers.get("content-type", ""):
                    return url
            except requests.RequestException:
                pass
            time.sleep(20)
        raise RuntimeError(f"{url} never became public (is GitHub Pages on?)")


CREATE = """mutation($input: CreatePostInput!) { createPost(input: $input) { __typename
  ... on PostActionSuccess { post { id dueAt status } } ... on MutationError { message } } }"""


def slots(c, booked):
    t0 = now() + dt.timedelta(minutes=30)
    end = now() + dt.timedelta(hours=c.get("lookahead_hours", 48))
    out = []
    day = t0.date()
    while dt.datetime.combine(day, dt.time(0), UTC) <= end:
        for hm in c["post_times_utc"]:
            h, mi = map(int, hm.split(":"))
            s = dt.datetime.combine(day, dt.time(h, mi), UTC)
            if t0 <= s <= end and iso(s) not in booked:
                out.append(s)
        day += dt.timedelta(days=1)
    return sorted(out)


def post(args):
    state = load_state()
    if not os.environ.get("BUFFER_API_KEY"):
        log("BUFFER_API_KEY is not set: nothing scheduled")
        return
    chans = buffer_channels()
    gh = GitHub()
    for c in campaigns(args.campaign):
        targets = {}
        for svc, want in c["buffer_channels"].items():
            wants = [w.lower() for w in ([want] if isinstance(want, str) else want)]  # a name or id, or a list of them
            ch = next((x for x in chans if x["service"] == svc and (x["name"].lower() in wants or x["id"].lower() in wants)), None)
            if ch:
                targets[svc] = ch
            else:
                log(f"[{c['id']}] no {svc} channel matching {want} in Buffer (have: {', '.join(x['service'] + ':' + x['name'] + ' (' + x['id'] + ')' for x in chans)})")
        log(f"[{c['id']}] posting to: {', '.join(svc + ':' + ch['name'] for svc, ch in targets.items()) or 'nothing'}")
        if not targets:
            log(f"[{c['id']}] no Buffer channels found, clips stay queued")
            continue
        booked = {p["dueAt"] for p in state["posted"] if p["campaign"] == c["id"]}
        free = slots(c, booked)
        q = sorted([x for x in state["queue"] if x["campaign"] == c["id"]], key=lambda x: (-float(x.get("score") or 0), x["added"]))
        log(f"[{c['id']}] {len(q)} queued, {len(free)} open slot(s)")
        for when, item in zip(free, q):
            mp4 = QUEUE / f"{item['name']}.mp4"
            meta = json.loads(mp4.with_suffix(".json").read_text())
            if args.dry_run:
                log(f"   would schedule {item['name']} at {iso(when)} on {', '.join(targets)}")
                continue
            rp = f"v/clips/{item['name']}.mp4"
            gh.commit(add={rp: mp4}, message=f"clip: host {item['name']}")
            url = gh.wait_public(rp)
            results = {}
            for svc, ch in targets.items():
                inp = {"channelId": ch["id"], "text": meta["captions"].get(svc, meta["captions"]["default"])[:2200],
                       "schedulingType": "notification" if svc == "instagram" and c.get("instagram_mode") == "notification" else "automatic",
                       "mode": "customScheduled", "dueAt": iso(when), "assets": [{"video": {"url": url}}]}
                if svc == "instagram":
                    inp["metadata"] = {"instagram": {"type": "reel", "shouldShareToFeed": True}}
                if svc == "youtube":
                    inp["metadata"] = {"youtube": {"title": meta["title"][:100], "categoryId": "20", "privacy": "public",
                                                   "madeForKids": False, "notifySubscribers": True, "type": "short"}}
                try:
                    res = gql(CREATE, {"input": inp})["createPost"]
                    results[svc] = res.get("post", {}).get("id") or f"error: {res.get('message')}"
                except Exception as e:
                    results[svc] = f"error: {e}"
                log(f"   {item['name']} -> {svc} {ch['name']} at {iso(when)}: {results[svc]}")
            if any(not str(v).startswith("error") for v in results.values()):
                state["queue"].remove(item)
                state["posted"].append({"name": item["name"], "campaign": c["id"], "dueAt": iso(when), "hosted": rp,
                                        "posts": results, "title": meta["title"]})
                mp4.unlink()
                mp4.with_suffix(".json").unlink()
            save_state(state)


GET_POST = """query($input: PostInput!) { post(input: $input) { id text dueAt status channelService
  assets { source type ... on VideoAsset { video { title } } } } }"""


def copy(args):
    """Copy clips already booked on one platform to other platforms (--to tiktok,youtube).
    TikTok copies go out at the same time as the original; YouTube copies are spread one per day
    (Buffer allows one YouTube post a day) at the campaign's last post time."""
    state = load_state()
    if not os.environ.get("BUFFER_API_KEY"):
        log("BUFFER_API_KEY is not set: nothing copied")
        return
    want = [x.strip() for x in (args.to or "").split(",") if x.strip()]
    chans = buffer_channels()
    for c in campaigns(args.campaign):
        targets = {}
        for svc in want:
            names = c.get("copy_channels", {}).get(svc) or c["buffer_channels"].get(svc)
            names = [n.lower() for n in ([names] if isinstance(names, str) else (names or []))]
            ch = next((x for x in chans if x["service"] == svc and (not names or x["name"].lower() in names or x["id"].lower() in names)), None)
            if ch:
                targets[svc] = ch
            else:
                log(f"[{c['id']}] no {svc} channel to copy to")
        log(f"[{c['id']}] copying to: {', '.join(s + ':' + ch['name'] for s, ch in targets.items()) or 'nothing'}")
        yt_time = c["post_times_utc"][-1]
        yt_taken = {p.get("copies", {}).get("youtube") for p in state["posted"]}
        for p in sorted([p for p in state["posted"] if p["campaign"] == c["id"]], key=lambda p: p["dueAt"]):
            due = dt.datetime.fromisoformat(p["dueAt"].replace("Z", "+00:00"))
            if due < now() + dt.timedelta(minutes=20):
                continue
            src_svc, src_id = next(((k, v) for k, v in p["posts"].items() if not str(v).startswith("error")), (None, None))
            if not src_id:
                continue
            orig = gql(GET_POST, {"input": {"id": src_id}})["post"]
            video = next((a["source"] for a in orig["assets"] if a.get("type", "").lower() == "video"), None)
            if not video:
                log(f"   {p['name']}: original {src_svc} post has no video, skipping")
                continue
            for svc, ch in targets.items():
                if svc in p["posts"]:
                    continue
                when = due
                if svc == "youtube":
                    day = due.date()
                    h, mi = map(int, yt_time.split(":"))
                    while iso(dt.datetime.combine(day, dt.time(h, mi), UTC)) in yt_taken:
                        day += dt.timedelta(days=1)
                    when = dt.datetime.combine(day, dt.time(h, mi), UTC)
                    yt_taken.add(iso(when))
                inp = {"channelId": ch["id"], "text": orig["text"][:2200], "schedulingType": "automatic",
                       "mode": "customScheduled", "dueAt": iso(when), "assets": [{"video": {"url": video}}]}
                if svc == "youtube":
                    inp["metadata"] = {"youtube": {"title": p["title"][:100], "categoryId": "20", "privacy": "public",
                                                   "madeForKids": False, "notifySubscribers": True, "type": "short"}}
                if args.dry_run:
                    log(f"   would copy {p['name']} -> {svc} at {iso(when)} ({video[:80]})")
                    continue
                try:
                    res = gql(CREATE, {"input": inp})["createPost"]
                    pid = res.get("post", {}).get("id") or f"error: {res.get('message')}"
                except Exception as e:
                    pid = f"error: {e}"
                log(f"   {p['name']} -> {svc} {ch['name']} at {iso(when)}: {pid}")
                if not str(pid).startswith("error"):
                    p["posts"][svc] = pid
                    p.setdefault("copies", {})[svc] = iso(when)
                save_state(state)


def clean(args):
    state = load_state()
    gone = [p for p in state["posted"] if p.get("hosted") and dt.datetime.fromisoformat(p["dueAt"].replace("Z", "+00:00")) < now() - dt.timedelta(hours=24)]
    if gone and not args.dry_run:
        GitHub().commit(delete=[p["hosted"] for p in gone], message="clip: remove hosted clips that have posted")
        for p in gone:
            p["hosted"] = None
        save_state(state)
    state["posted"] = state["posted"][-500:]
    save_state(state)
    log(f"removed {len(gone)} hosted clip(s)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["make", "post", "clean", "copy"])
    ap.add_argument("--campaign", help="only this campaign id (also runs it when disabled)")
    ap.add_argument("--max-vods", type=int, default=2, help="streams to clip per campaign per run")
    ap.add_argument("--max-queue", type=int, default=16, help="skip new streams while this many clips wait")
    ap.add_argument("--review-dir", help="also copy finished clips here")
    ap.add_argument("--keep-work", action="store_true")
    ap.add_argument("--to", help="copy: platforms to copy booked clips to, e.g. tiktok,youtube")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    {"make": make, "post": post, "clean": clean, "copy": copy}[a.cmd](a)


if __name__ == "__main__":
    main()
