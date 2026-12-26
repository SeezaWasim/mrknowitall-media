"""Buffer helpers used by the autopilot on every run.

- refresh_channels(): re-reads your Buffer channels (picks up TikTok etc.) into setup_report.json
- save_insights():    pulls metrics for sent posts into poster/insights.json (no keys inside)
- run_jobs():         one-off jobs Claude drops into poster/jobs.json, e.g.
                      {"retag": true, "tiktok_backfill": true}
                      {"swap_video": ["<pack name>", ...]} after replacing v/<pack name>.mp4
"""
import datetime as dt
import json
import pathlib
import time

import requests

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
REPORT = HERE / "setup_report.json"
INSIGHTS = HERE / "insights.json"
JOBS = HERE / "jobs.json"
API = "https://api.buffer.com"


def gql(key, query, variables=None):
    r = requests.post(API, json={"query": query, "variables": variables or {}},
                      headers={"Authorization": f"Bearer {key}"}, timeout=90)
    data = r.json()
    if data.get("errors"):
        raise RuntimeError(json.dumps(data["errors"])[:600])
    return data["data"]


# ------------------------------------------------------------------ channels
def refresh_channels(key, log):
    report = json.loads(REPORT.read_text()) if REPORT.exists() else {}
    orgs = gql(key, "query { account { organizations { id name } } }")["account"]["organizations"]
    chans = []
    for o in orgs:
        c = gql(key, "query { channels(input: {organizationId: %s}) { id name displayName service isQueuePaused } }"
                % json.dumps(o["id"]))["channels"]
        for ch in c:
            ch["organizationId"] = o["id"]
            chans.append(ch)
    old = {c["service"] for c in report.get("buffer", {}).get("channels", [])}
    new = {c["service"] for c in chans}
    if new - old:
        log(f"New Buffer channel(s) found: {', '.join(sorted(new - old))}")
    report.setdefault("buffer", {})["organizations"] = orgs
    report["buffer"]["channels"] = chans
    REPORT.write_text(json.dumps(report, indent=2))
    return chans, orgs


# ------------------------------------------------------------------ posts / insights
def _posts_query(key):
    """Work out the shape of Query.posts at runtime (its return type isn't in our saved schema)."""
    q = gql(key, """query { __type(name: "Query") { fields { name args { name }
                     type { name kind ofType { name kind ofType { name kind } } } } } }""")
    f = next(x for x in q["__type"]["fields"] if x["name"] == "posts")
    t = f["type"]
    while t.get("ofType") and not t.get("name"):
        t = t["ofType"]
    rt = gql(key, 'query($n: String!) { __type(name: $n) { fields { name } } }', {"n": t["name"]})["__type"]
    names = {x["name"] for x in (rt or {}).get("fields") or []}
    args = {a["name"] for a in f["args"]}
    node = "id channelId channelService status text dueAt sentAt externalLink metrics { type value unit }"
    first = ", first: 100" if "first" in args else ""
    if "edges" in names:
        sel = "edges { node { %s } }" % node
        pick = lambda d: [e["node"] for e in d["edges"]]
    elif "nodes" in names:
        sel = "nodes { %s }" % node
        pick = lambda d: d["nodes"]
    else:
        sel = node
        pick = lambda d: d
    return ("query($input: PostsInput!) { posts(input: $input%s) { %s } }" % (first, sel)), pick


def list_posts(key, org_id, statuses):
    query, pick = _posts_query(key)
    d = gql(key, query, {"input": {"organizationId": org_id, "filter": {"status": statuses}}})
    return pick(d["posts"])


def save_insights(key, orgs, state, log):
    posts = []
    for o in orgs:
        posts += list_posts(key, o["id"], ["sent"])
    by_id = {}
    for b in state.get("booked", []):
        for plat, pid in b.get("post_ids", {}).items():
            by_id[pid] = b["pack"]
    rows = []
    for p in posts:
        m = {x["type"]: x["value"] for x in (p.get("metrics") or [])}
        rows.append({"pack": by_id.get(p["id"], "?"), "service": p["channelService"], "sentAt": p.get("sentAt"),
                     "link": p.get("externalLink"), "metrics": m, "text_start": (p.get("text") or "")[:80]})
    INSIGHTS.write_text(json.dumps({"updated": dt.datetime.now(dt.timezone.utc).isoformat(), "posts": rows}, indent=2))
    log(f"Insights saved for {len(rows)} sent post(s).")


# ------------------------------------------------------------------ edits
EDIT = """mutation($input: EditPostInput!) { editPost(input: $input) {
  __typename ... on PostActionSuccess { post { id } } ... on MutationError { message } } }"""


def edit_post(key, inp):
    res = gql(key, EDIT, {"input": inp})["editPost"]
    if res["__typename"] != "PostActionSuccess":
        raise RuntimeError(f"{res['__typename']}: {res.get('message')}")


def swap_video(key, state_row, pack, metadata, log):
    """Point an already scheduled post at the replaced v/<name>.mp4. Same post, same slot, no new post."""
    local = ROOT.parent / state_row["repo_path"]
    size = str(local.stat().st_size)
    url = f"{state_row['url']}?v={size}"          # new address, so nobody serves a cached old copy
    for _ in range(30):                            # wait until GitHub Pages serves the new file
        r = requests.head(url, timeout=30, headers={"Accept-Encoding": "identity"})
        if r.status_code == 200 and r.headers.get("content-length") == size:
            break
        time.sleep(20)
    else:
        raise RuntimeError(f"{url} is not serving the new file yet")
    failed = []
    for plat, pid in state_row.get("post_ids", {}).items():
        inp = {"id": pid, "assets": [{"video": {"url": url, "metadata": {
            "thumbnailOffset": 1500, "title": pack["youtube_title"][:100]}}}]}
        md = metadata(pack, plat)
        if md:
            inp["metadata"] = md
        try:
            edit_post(key, inp)
            log(f"   new video set on {plat} for {state_row['pack']} (post {pid})")
        except Exception as e:
            log(f"   could not swap the {plat} video for {state_row['pack']}: {e}")
            failed.append(plat)
    if failed:
        raise RuntimeError(f"not swapped on {', '.join(failed)}")


def run_jobs(key, state, channels, find_pack, build_caption, platform_metadata, create_post, log):
    """Run one-off jobs from jobs.json, then mark it done."""
    if not JOBS.exists():
        return
    jobs = json.loads(JOBS.read_text())
    now = dt.datetime.now(dt.timezone.utc)
    future = [b for b in state["booked"]
              if dt.datetime.fromisoformat(b["slot"].replace("Z", "+00:00")) > now + dt.timedelta(minutes=10)]
    by_service = {c["service"]: c for c in channels}

    if jobs.get("retag"):
        for b in future:
            pack = find_pack(b["pack"])
            if not pack:
                continue
            for plat, pid in b.get("post_ids", {}).items():
                try:
                    inp = {"id": pid, "text": build_caption(pack, plat)}
                    md = platform_metadata(pack, plat)
                    if md:
                        inp["metadata"] = md
                    edit_post(key, inp)
                    log(f"   updated caption on {plat} for {b['pack']}")
                except Exception as e:
                    log(f"   could not update {plat} post for {b['pack']}: {e}")

    if jobs.get("tiktok_backfill") and "tiktok" in by_service:
        for b in future:
            if "tiktok" in b.get("post_ids", {}) or not b.get("url"):
                continue
            pack = find_pack(b["pack"])
            if not pack:
                continue
            try:
                slot = dt.datetime.fromisoformat(b["slot"].replace("Z", "+00:00"))
                b["post_ids"]["tiktok"] = create_post(by_service["tiktok"], pack, b["url"], slot)
            except Exception as e:
                log(f"   could not add TikTok post for {b['pack']}: {e}")

    retry = []
    for name in jobs.get("swap_video", []):
        row = next((b for b in future if b["pack"] == name), None)
        if not row:
            log(f"   swap_video: {name} is no longer waiting to post - skipped")
            continue
        try:
            swap_video(key, row, find_pack(name), platform_metadata, log)
        except Exception as e:
            log(f"   swap_video: {name} will be tried again next run: {e}")
            retry.append(name)
    if retry:
        JOBS.write_text(json.dumps({"swap_video": retry}, indent=2))
        return

    JOBS.rename(HERE / f"jobs_done_{now:%Y%m%d-%H%M}.json")
