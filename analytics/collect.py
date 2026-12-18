"""Pull post analytics from every Buffer account we use into analytics/<name>.json.

Each account's API key comes from an environment variable (GitHub secret). Accounts whose key
is missing are skipped. No keys are written to disk. Used by the daily report to Stella.

    python analytics/collect.py
"""
import datetime as dt
import json
import os
import pathlib
import sys

import requests

HERE = pathlib.Path(__file__).resolve().parent
API = "https://api.buffer.com"

# name -> env var holding that Buffer account's API key
ACCOUNTS = {
    "ember-and-snowfall": "COZY_BUFFER_API_KEY",
    "lauren-hamden-clips": "CLIPPING_BUFFER_API_KEY",
    "mr-know-it-all": "BUFFER_API_KEY",
    "grace-haven": "GRACE_BUFFER_API_KEY",
}

NODE = "id channelId channelService status text dueAt sentAt externalLink metrics { type value unit }"


def gql(key, query, variables=None):
    r = requests.post(API, json={"query": query, "variables": variables or {}},
                      headers={"Authorization": f"Bearer {key}"}, timeout=90)
    data = r.json()
    if data.get("errors"):
        raise RuntimeError(json.dumps(data["errors"])[:600])
    return data["data"]


def posts_query(key):
    """Query.posts' shape isn't fixed in our notes, so read it from the schema (same as autopilot)."""
    q = gql(key, """query { __type(name: "Query") { fields { name args { name }
                     type { name kind ofType { name kind ofType { name kind } } } } } }""")
    f = next(x for x in q["__type"]["fields"] if x["name"] == "posts")
    t = f["type"]
    while t.get("ofType") and not t.get("name"):
        t = t["ofType"]
    rt = gql(key, 'query($n: String!) { __type(name: $n) { fields { name } } }', {"n": t["name"]})["__type"]
    names = {x["name"] for x in (rt or {}).get("fields") or []}
    args = {a["name"] for a in f["args"]}
    first = ", first: 100" if "first" in args else ""
    if "edges" in names:
        return ("query($input: PostsInput!) { posts(input: $input%s) { edges { node { %s } } } }" % (first, NODE),
                lambda d: [e["node"] for e in d["edges"]])
    if "nodes" in names:
        return ("query($input: PostsInput!) { posts(input: $input%s) { nodes { %s } } }" % (first, NODE),
                lambda d: d["nodes"])
    return ("query($input: PostsInput!) { posts(input: $input%s) { %s } }" % (first, NODE), lambda d: d)


def collect(name, key):
    orgs = gql(key, "query { account { organizations { id name } } }")["account"]["organizations"]
    query, pick = posts_query(key)
    channels, posts, scheduled = [], [], 0
    for o in orgs:
        for c in gql(key, "query { channels(input: {organizationId: %s}) { id name displayName service } }"
                     % json.dumps(o["id"]))["channels"]:
            channels.append({"id": c["id"], "name": c.get("displayName") or c["name"], "service": c["service"]})
        for p in pick(gql(key, query, {"input": {"organizationId": o["id"], "filter": {"status": ["sent"]}}})["posts"]):
            posts.append({"service": p["channelService"], "channelId": p["channelId"], "sentAt": p.get("sentAt"),
                          "link": p.get("externalLink"), "text_start": (p.get("text") or "")[:80],
                          "metrics": {m["type"]: m["value"] for m in (p.get("metrics") or [])}})
        scheduled += len(pick(gql(key, query, {"input": {"organizationId": o["id"],
                                                          "filter": {"status": ["scheduled"]}}})["posts"]))
    posts.sort(key=lambda p: p["sentAt"] or "", reverse=True)
    out = {"account": name, "updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "channels": channels, "scheduled_posts": scheduled, "posts": posts}
    (HERE / f"{name}.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
    print(f"{name}: {len(channels)} channel(s), {len(posts)} sent post(s), {scheduled} scheduled")


# Public profiles read straight from the platforms with yt-dlp (no login). Covers accounts that
# aren't in any Buffer account (JK Stone Studio) and adds subscriber counts for YouTube channels.
PUBLIC = {
    "youtube-ember-and-snowfall": "https://www.youtube.com/@EmberandSnowfall/videos",
    "youtube-mr-know-it-all": "https://www.youtube.com/@Mr.KnowItAll-j2x/shorts",
    "tiktok-jk-stone-studio": "https://www.tiktok.com/@jk.stone.studio",
}


def collect_public():
    import subprocess
    out = {"updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "profiles": {}}
    for name, url in PUBLIC.items():
        try:
            r = subprocess.run(["yt-dlp", "-J", "--flat-playlist", "--playlist-items", "1-30", url],
                               capture_output=True, text=True, timeout=180)
            d = json.loads(r.stdout or "{}")
            if not d:
                raise RuntimeError((r.stderr or "no output").strip()[-300:])
            vids = [{"title": e.get("title"), "views": e.get("view_count"), "url": e.get("url")}
                    for e in d.get("entries") or []]
            out["profiles"][name] = {"url": url, "followers": d.get("channel_follower_count"),
                                     "videos_listed": len(vids),
                                     "views_listed": sum(v["views"] or 0 for v in vids), "videos": vids}
            print(f"{name}: {len(vids)} video(s), followers {d.get('channel_follower_count')}")
        except Exception as e:
            out["profiles"][name] = {"url": url, "error": str(e)[:300]}
            print(f"{name}: could not read ({str(e)[:120]})")
    (HERE / "public.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))


def main():
    failed = 0
    collect_public()
    for name, env in ACCOUNTS.items():
        key = os.environ.get(env)
        if not key:
            print(f"{name}: {env} not set here, skipped")
            continue
        try:
            collect(name, key)
        except Exception as e:  # keep going so one bad key doesn't hide the others
            failed += 1
            print(f"{name}: FAILED {e}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
