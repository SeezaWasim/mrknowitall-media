"""Grace Haven daily product poster.

Each run picks the next in-season product from thegracehavengifts.com and schedules one image post
per Buffer channel (Instagram, Facebook, TikTok) at 7:00 PM US Central, filling up to DAYS_AHEAD days.
Runs on GitHub Actions; needs the GRACE_BUFFER_API_KEY secret (the separate Grace Haven Buffer account).
"""
import datetime as dt
import json
import os
import pathlib
import re
import sys
from zoneinfo import ZoneInfo

import requests

HERE = pathlib.Path(__file__).resolve().parent
STATE = HERE / "state.json"
STORE = "https://thegracehavengifts.com"
API = "https://api.buffer.com"
TZ = ZoneInfo("America/Chicago")
POST_TIME = (19, 0)            # 7:00 PM US Central = 6:00 AM Pakistan
DAYS_AHEAD = 3                 # free Buffer plan holds 10 queued posts per channel
REPEAT_AFTER_DAYS = 45         # don't post the same product again sooner than this
SERVICES = {"instagram", "facebook", "tiktok"}
# Products named after brands we don't own the rights to are never promoted.
BLOCKED_WORDS = ["marvel", "doctor strange", "thor", "spider", "batman", "disney", "star wars", "pokemon"]
DRY = "--dry-run" in sys.argv


def log(m):
    print(f"{dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC  {m}", flush=True)


def gql(key, query, variables=None):
    r = requests.post(API, json={"query": query, "variables": variables or {}},
                      headers={"Authorization": f"Bearer {key}"}, timeout=90)
    d = r.json()
    if d.get("errors"):
        raise RuntimeError(json.dumps(d["errors"])[:500])
    return d["data"]


def channels(key):
    orgs = gql(key, "query { account { organizations { id name } } }")["account"]["organizations"]
    out = []
    for o in orgs:
        for c in gql(key, "query { channels(input: {organizationId: %s}) { id name service } }"
                     % json.dumps(o["id"]))["channels"]:
            if c["service"] in SERVICES:
                out.append(c)
    return out


def products():
    out, page = [], 1
    while True:
        r = requests.get(f"{STORE}/products.json", params={"limit": 250, "page": page}, timeout=60,
                         headers={"User-Agent": "GraceHavenSocial/1.0"})
        r.raise_for_status()
        batch = r.json()["products"]
        out += batch
        if len(batch) < 250:
            return out
        page += 1


def in_season(p, day):
    tags = " ".join(t.lower() for t in p.get("tags", [])) + " " + p["title"].lower()
    md = (day.month, day.day)
    if "halloween" in tags:
        return (9, 15) <= md <= (10, 31)
    if "thanksgiving" in tags:
        return (10, 20) <= md <= (11, 27)
    if any(w in tags for w in ("christmas", "nativity", "advent", "o holy night", "bethlehem", "ornament")):
        return (11, 1) <= md <= (12, 25)
    if any(w in tags for w in ("autumn", "fall-gift", "pumpkin", "harvest")):
        return (9, 1) <= md <= (11, 27)
    return True


def allowed(p):
    t = (p["title"] + " " + p.get("vendor", "")).lower()
    return p.get("images") and not any(re.search(r"\b" + re.escape(w) + r"\b", t) for w in BLOCKED_WORDS)


def is_seasonal(p):
    tags = " ".join(t.lower() for t in p.get("tags", [])) + " " + p["title"].lower()
    return any(w in tags for w in ("christmas", "nativity", "advent", "holy night", "bethlehem", "ornament"))


FAITH_TAGS = {"christian-gift", "faith-inspired", "christian-lifestyle", "christian-christmas"}


def is_faith(p):
    return bool(FAITH_TAGS & {t.lower() for t in p.get("tags", [])})


def pick(prods, state, day):
    recent = {h for h, d in state["posted"].items()
              if (day - dt.date.fromisoformat(d)).days < REPEAT_AFTER_DAYS}
    pool = [p for p in prods if allowed(p) and in_season(p, day) and p["handle"] not in recent]
    if not pool:
        return None
    # In the run-up to a holiday, alternate holiday and everyday products.
    seasonal = [p for p in pool if is_seasonal(p)]
    if seasonal and day.toordinal() % 2 == 0:
        pool = seasonal
    else:
        # The store leads with Christian gifts: two days in three, post a faith product.
        faith = [p for p in pool if is_faith(p)]
        if faith and day.toordinal() % 3 != 0:
            pool = faith
    # least recently posted first, then newest products first
    pool.sort(key=lambda p: (state["posted"].get(p["handle"], "0000"), p.get("published_at") or ""), reverse=False)
    never = [p for p in pool if p["handle"] not in state["posted"]]
    if never:
        never.sort(key=lambda p: p.get("published_at") or "", reverse=True)
        return never[0]
    return pool[0]


def hashtags(p):
    tags = {t.lower() for t in p.get("tags", [])}
    out = ["#thegracehavengifts"]
    if tags & {"christian-gift", "faith-inspired", "christian-lifestyle"}:
        out += ["#faithgifts", "#christianapparel"]
    if tags & {"christmas-gift", "christian-christmas", "holiday-gift"}:
        out.append("#christmasgifts")
    kind = (p.get("product_type") or "").lower()
    for k, h in (("mug", "#coffeemug"), ("hoodie", "#hoodie"), ("sweatshirt", "#sweatshirt"),
                 ("t-shirt", "#graphictee"), ("tote", "#totebag"), ("journal", "#journaling"),
                 ("ornament", "#christmasornament"), ("cushion", "#homedecor"), ("decor", "#homedecor"),
                 ("phone", "#phonecase"), ("kids", "#kidsfashion"), ("tank", "#workoutwear")):
        if k in kind:
            out.append(h)
            break
    out.append("#giftideas")
    return " ".join(dict.fromkeys(out))[:200]


def caption(p, service):
    name, _, detail = p["title"].partition("|")
    name, detail = name.strip(), detail.strip()
    price = min(float(v["price"]) for v in p["variants"])
    url = f"{STORE}/products/{p['handle']}"
    line1 = f"{name} ✨" + (f"\n{detail}" if detail else "")
    shop = f"Shop it: {url}" if service == "facebook" else "Tap the link in our bio to shop."
    ask = PROMPTS[sum(map(ord, p["handle"])) % len(PROMPTS)]
    return "\n\n".join([line1, f"Made to order, from ${price:.2f}. A thoughtful gift for someone you love 🤍",
                        "💬 " + ask, shop, hashtags(p)])


# A question in every caption: comments are the signal the algorithms reward most.
PROMPTS = ["Who would you gift this to? Tag them 👇", "Which color would you pick? 👇",
           "Would you keep this or gift it? Comment below 👇", "Tag someone who needs this 🤍"]


def metadata(service, p):
    if service == "instagram":
        return {"instagram": {"type": "post", "shouldShareToFeed": True}}
    if service == "facebook":
        return {"facebook": {"type": "post"}}
    if service == "tiktok":
        return {"tiktok": {"title": p["title"].split("|")[0].strip()[:90], "isBrandOrganic": True}}
    return None


CREATE = """mutation($input: CreatePostInput!) { createPost(input: $input) { __typename
  ... on PostActionSuccess { post { id dueAt } } ... on MutationError { message } } }"""


def schedule(key, ch, p, when):
    imgs = [i["src"] for i in p["images"]][: (4 if ch["service"] != "facebook" else 1)]
    inp = {"channelId": ch["id"], "text": caption(p, ch["service"]), "schedulingType": "automatic",
           "mode": "customScheduled", "dueAt": when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
           "assets": [{"image": {"url": u, "metadata": {"altText": p["title"][:200]}}} for u in imgs]}
    md = metadata(ch["service"], p)
    if md:
        inp["metadata"] = md
    res = gql(key, CREATE, {"input": inp})["createPost"]
    if res["__typename"] != "PostActionSuccess":
        raise RuntimeError(f"{res['__typename']}: {res.get('message')}")
    return res["post"]["id"]


def delete_post(key, pid):
    # The Buffer API's exact delete shape isn't documented where this repo can read it; try both forms.
    for q in ('mutation { deletePost(input: {id: %s}) { __typename } }',
              'mutation { deletePost(id: %s) { __typename } }'):
        try:
            gql(key, q % json.dumps(pid))
            return True
        except Exception as e:
            err = e
    log(f"   could not delete Buffer post {pid}: {err}")
    return False


def drop_removed(key, state, prods, now):
    """Delete queued posts for products that are no longer on the storefront (drafted, unpublished or renamed)."""
    live = {p["handle"] for p in prods if allowed(p)}
    for day, slot in sorted(state["slots"].items()):
        if dt.date.fromisoformat(day) < now.date() or slot["product"] in live:
            continue
        log(f"{day}: {slot['product']} is no longer in the store - removing its queued posts")
        ok = all([delete_post(key, pid) for pid in slot.get("post_ids", {}).values()]) if not DRY else True
        if ok:
            state["slots"].pop(day)
            state["posted"].pop(slot["product"], None)
            STATE.write_text(json.dumps(state, indent=2, sort_keys=True))


def main():
    key = os.environ.get("GRACE_BUFFER_API_KEY")
    if not key:
        sys.exit("Add the GRACE_BUFFER_API_KEY secret (Grace Haven's own Buffer account).")
    state = json.loads(STATE.read_text()) if STATE.exists() else {"posted": {}, "slots": {}}
    chans = channels(key)
    log(f"Buffer channels: {', '.join(c['service'] + ':' + c['name'] for c in chans) or 'none'}")
    if not chans:
        sys.exit("No Instagram, Facebook or TikTok channel is connected in the Grace Haven Buffer account.")
    prods = products()
    log(f"{len(prods)} products in the store")
    now = dt.datetime.now(TZ)
    drop_removed(key, state, prods, now)
    for d in range(0, DAYS_AHEAD + 1):
        day = (now + dt.timedelta(days=d)).date()
        when = dt.datetime(day.year, day.month, day.day, *POST_TIME, tzinfo=TZ)
        if when - now < dt.timedelta(hours=1) or day.isoformat() in state["slots"]:
            continue
        p = pick(prods, state, day)
        if not p:
            log("No eligible product left - skipping.")
            break
        log(f"{day} 7:00 PM CT <- {p['title']}")
        if DRY:
            state["posted"][p["handle"]] = day.isoformat()
            continue
        ids = {}
        for ch in chans:
            try:
                ids[ch["service"]] = schedule(key, ch, p, when)
                log(f"   scheduled on {ch['service']}")
            except Exception as e:
                log(f"   {ch['service']} failed: {e}")
        if ids:
            state["posted"][p["handle"]] = day.isoformat()
            state["slots"][day.isoformat()] = {"product": p["handle"], "post_ids": ids}
            STATE.write_text(json.dumps(state, indent=2, sort_keys=True))
        if "PostLimitReached" in json.dumps(ids) or not ids:
            break


if __name__ == "__main__":
    main()
