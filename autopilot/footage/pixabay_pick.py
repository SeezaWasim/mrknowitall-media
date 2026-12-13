"""Pick relevant Pixabay clips for a topic pack, one per keyword, in narration order.

Why: MoneyPrinterTurbo's own Pixabay search only keeps vertical 1080x1920 clips and
never checks tags, so most relevant (horizontal) footage is thrown away. Our story
area is a 1080x1080 square, so horizontal clips work fine.

Usage: python pixabay_pick.py PACK.json OUT_LIST.txt
Writes one local clip path per line (same order as the pack's keywords).
"""
import json
import pathlib
import re
import sys
import time
import tomllib

import requests

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
CACHE = HERE / "cache"
CONFIG = ROOT / "MoneyPrinterTurbo" / "config.toml"
UA = "MrKnowItAll-shorts/1.0 (personal video tool)"
SEARCH_CACHE = HERE / "search_cache"
PAUSE = 2.5          # seconds between Pixabay requests


class Blocked(Exception):
    pass
STOP = {"a", "an", "the", "of", "in", "on", "and", "with", "to", "for", "at", "from", "by", "close", "up"}
MIN_SECONDS = 4


def words(text):
    return [w for w in re.findall(r"[a-z]+", text.lower()) if w not in STOP]


def stem(w):
    for suf in ("ies", "es", "s"):
        if len(w) > 4 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


def score(keyword, hit, rank):
    kw = [stem(w) for w in words(keyword)]
    if not kw:
        return 0.0
    tags = hit.get("tags", "").lower()
    tag_words = {stem(w) for w in re.findall(r"[a-z]+", tags)}
    overlap = sum(1 for w in kw if w in tag_words) / len(kw)
    phrase = 0.4 if keyword.lower() in tags else 0.0
    popularity = 0.2 * (1 - rank / 50)
    return overlap + phrase + popularity


def search(key, query, session):
    """Search Pixabay videos. Results are cached for 24h (Pixabay asks for this) to keep requests low."""
    import hashlib
    SEARCH_CACHE.mkdir(parents=True, exist_ok=True)
    cache = SEARCH_CACHE / (hashlib.md5(query.lower().encode()).hexdigest() + ".json")
    if cache.exists() and time.time() - cache.stat().st_mtime < 86400:
        return json.loads(cache.read_text())
    params = {"key": key, "q": query, "per_page": 50, "safesearch": "true", "video_type": "film"}
    r = session.get("https://pixabay.com/api/videos/", timeout=30, params=params)
    if r.status_code == 429:
        time.sleep(60)
        r = session.get("https://pixabay.com/api/videos/", timeout=30, params=params)
    if r.status_code == 403:
        raise Blocked("Pixabay refused the request (403). Its security check is temporarily blocking this connection.")
    if r.status_code != 200:
        raise RuntimeError(f"Pixabay error {r.status_code}")      # (key never printed)
    hits = r.json().get("hits", [])
    cache.write_text(json.dumps(hits))
    time.sleep(PAUSE)
    return hits


def best_rendition(hit):
    vids = hit.get("videos", {})
    for name in ("large", "medium"):
        v = vids.get(name) or {}
        if v.get("url") and v.get("height", 0) >= 720 and v.get("size", 0) < 40_000_000:
            return v
    for name in ("medium", "large", "small"):
        v = vids.get(name) or {}
        if v.get("url"):
            return v
    return None


def download(session, hit, rend):
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"pixabay-{hit['id']}-{rend.get('height', 0)}.mp4"
    if path.exists() and path.stat().st_size > 10_000:
        return path
    with session.get(rend["url"], stream=True, timeout=120) as r:
        r.raise_for_status()
        tmp = path.with_suffix(".part")
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                f.write(chunk)
        tmp.rename(path)
    return path


def prune_cache(days=14):
    if not CACHE.exists():
        return
    cutoff = time.time() - days * 86400
    for p in CACHE.glob("*.mp4"):
        if p.stat().st_mtime < cutoff:
            try:
                p.unlink()
            except OSError:
                pass


def main():
    pack_path, out_path = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    pack = json.loads(pack_path.read_text())
    import os
    key = os.environ.get("PIXABAY_API_KEY") or (
        tomllib.loads(CONFIG.read_text()).get("app", {}).get("pixabay_api_keys") or [None])[0]
    if not key:
        sys.exit("No Pixabay key in MoneyPrinterTurbo/config.toml")
    s = requests.Session()
    s.headers["User-Agent"] = UA
    used, chosen = set(), []
    for kw in pack["keywords"]:
        pick = None
        # try the full keyword, then its last word (e.g. "octopus tentacles" -> "tentacles")
        queries = [kw] + ([words(kw)[-1]] if len(words(kw)) > 1 else [])
        for q in queries:
            try:
                hits = search(key, q, s)
            except Blocked as e:
                print(f"   {e}")
                print("PIXABAY_BLOCKED - stopping now so the block can clear; will try again later.")
                sys.exit(3)
            except Exception as e:
                print(f"   search failed for '{q}': {e}")
                continue
            ranked = sorted(
                ((score(kw, h, i), h) for i, h in enumerate(hits)
                 if h.get("duration", 0) >= MIN_SECONDS and h["id"] not in used),
                key=lambda x: -x[0])
            if ranked and ranked[0][0] >= 0.6:
                sc, hit = ranked[0]
                rend = best_rendition(hit)
                if rend:
                    try:
                        path = download(s, hit, rend)
                        pick = path
                        used.add(hit["id"])
                        print(f"   '{kw}' -> #{hit['id']} [{hit['tags']}] score {sc:.2f}")
                        break
                    except Exception as e:
                        print(f"   download failed for #{hit['id']}: {e.__class__.__name__}")
        if pick is None:
            if chosen:
                print(f"   '{kw}' -> no good match, holding previous clip")
                pick = chosen[-1]
            else:
                print(f"   '{kw}' -> no good match")
                continue
        chosen.append(pick)
    if len(set(chosen)) < 3:
        sys.exit("Too few relevant clips found on Pixabay")
    out_path.write_text("\n".join(str(p) for p in chosen))
    prune_cache()
    print(f"PICKED {len(chosen)} clips ({len(set(chosen))} unique)")


if __name__ == "__main__":
    main()
