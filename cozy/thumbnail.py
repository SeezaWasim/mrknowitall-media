"""Ember and Snowfall thumbnails, "Storybook" style (Seeza picked it on 2026-12-18).

A 1280x720 JPEG: the best frame of the video, warm grade, a dark fade at the bottom, a big italic serif
headline at the bottom left, a gold caps subline, and a small "EMBER & SNOWFALL" mark at the top left.

  best_frame(video, candidates, work)    -> path of the best-looking frame (scene matches score higher)
  words_for(theme, scene)                -> (headline, subline)
  make_thumbnail(frame, out, headline, subline)

Fonts are in cozy/fonts (SIL Open Font License, see the OFL files there).
"""
import pathlib
import re
import subprocess

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageStat

FONTS = pathlib.Path(__file__).resolve().parent / "fonts"
W, H = 1280, 720
CREAM = (255, 240, 214)
GOLD = (255, 196, 120)

# Words on the thumbnail for each theme: {scene} is the scene name used in the title.
WORDS = {
    "christmas": ("Christmas {scene}", "Soft Christmas Songs"),
    "christmas-study": ("Christmas Study", "Cozy Music for Focus"),
    "christmas-sleep": ("Christmas Night", "Calm Music for Sleep"),
    "study": ("Cozy {scene}", "Calm Music for Focus"),
    "sleep": ("Cozy {scene}", "Calm Music for Sleep"),
    "winter": ("Winter {scene}", "Calm Music & Snow"),
}


def words_for(theme, scene):
    head, sub = WORDS.get(theme, ("Cozy {scene}", "Calm Music"))
    scene = "Corner" if not scene else scene
    head = re.sub(r"\b(Christmas|Cozy|Winter) \1\b", r"\1", head.format(scene=scene))
    head = re.sub(r"\bWinter Snowy\b", "Snowy", head)
    return head, sub


# ---------------------------------------------------------------- picking a frame
def grab(video, t, out):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
                    "-q:v", "2", str(out)], check=True, capture_output=True, timeout=300)
    return out


def score(path):
    """Warm firelight/candle glow, medium brightness and sharp detail beat dark, neon or blurry frames."""
    img = Image.open(path).convert("RGB").resize((320, 180))
    hsv = img.convert("HSV")
    _, s, v = (c / 255 for c in ImageStat.Stat(hsv).mean)
    px = list(hsv.getdata())
    warm = sum(1 for h, ss, vv in px if 6 <= h <= 36 and ss > 60 and vv > 90) / len(px)   # amber/orange glow
    neon = sum(1 for h, ss, vv in px if 170 <= h <= 235 and ss > 120 and vv > 90) / len(px)  # purple/pink
    sharp = min(ImageStat.Stat(img.convert("L").filter(ImageFilter.FIND_EDGES)).stddev[0] / 40, 1.0)
    return (warm * 1.5 + min(s, 0.55) * 0.5 + sharp * 0.4 - abs(v - 0.42) * 1.6
            - max(0.0, s - 0.6) * 1.5 - neon * 1.5)


def best_frame(video, candidates, work):
    """candidates: list of (time_in_video, matches_title_scene). Returns (path, time)."""
    work = pathlib.Path(work)
    work.mkdir(parents=True, exist_ok=True)
    best = None
    for i, (t, match) in enumerate(candidates):
        p = work / f"cand{i}.jpg"
        try:
            grab(video, t, p)
            sc = score(p) + (0.5 if match else 0)
        except Exception:
            continue
        if not best or sc > best[0]:
            best = (sc, p, t)
    if not best:
        raise RuntimeError("Could not take any frame for the thumbnail")
    return best[1], best[2]


# ---------------------------------------------------------------- drawing
def font(name, size, weight=None):
    f = ImageFont.truetype(str(FONTS / name), size)
    if weight:
        try:
            f.set_variation_by_axes([weight])
        except Exception:
            pass
    return f


def fit(img):
    r = max(W / img.width, H / img.height)
    img = img.resize((round(img.width * r), round(img.height * r)), Image.LANCZOS)
    x, y = (img.width - W) // 2, (img.height - H) // 2
    return img.crop((x, y, x + W, y + H))


def grade(img):
    img = ImageEnhance.Color(img).enhance(1.15)
    img = ImageEnhance.Contrast(img).enhance(1.06)
    img = ImageEnhance.Brightness(img).enhance(1.05)
    return Image.blend(img, Image.new("RGB", img.size, (255, 170, 90)), 0.07)


def vignette(img, strength=0.35):
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).ellipse((-W * 0.25, -H * 0.3, W * 1.25, H * 1.3), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(160))
    return Image.composite(img, Image.blend(img, Image.new("RGB", (W, H), (8, 6, 12)), strength), mask)


def bottom_fade(img, amount=0.82, reach=0.62):
    col = Image.new("L", (1, H))
    for y in range(H):
        t = max(0.0, min(1.0, (y / H - (1 - reach)) / reach))
        col.putpixel((0, y), int(255 * amount * t ** 1.4))
    return Image.composite(Image.new("RGB", (W, H), (10, 7, 14)), img, col.resize((W, H)))


def glow_text(base, xy, text, fnt, fill, radius, glow_alpha):
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).text(xy, text, font=fnt, fill=(255, 170, 80, glow_alpha), anchor="ls")
    base.alpha_composite(layer.filter(ImageFilter.GaussianBlur(radius)))
    sh = Image.new("RGBA", base.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).text((xy[0] + 3, xy[1] + 4), text, font=fnt, fill=(0, 0, 0, 170), anchor="ls")
    base.alpha_composite(sh.filter(ImageFilter.GaussianBlur(4)))
    ImageDraw.Draw(base).text(xy, text, font=fnt, fill=fill, anchor="ls")


def shrink_to(name, text, max_w, size, weight=None):
    while size > 40:
        f = font(name, size, weight)
        if f.getlength(text) <= max_w:
            return f
        size -= 4
    return font(name, size, weight)


def split_lines(text):
    if len(text) <= 16:
        return [text]
    w = text.split()
    k = (len(w) + 1) // 2
    return [" ".join(w[:k]), " ".join(w[k:])]


def make_thumbnail(frame, out, headline, subline):
    img = grade(fit(Image.open(frame).convert("RGB")))
    base = vignette(bottom_fade(img)).convert("RGBA")
    d = ImageDraw.Draw(base)
    brand = font("Montserrat.ttf", 24, 600)
    d.text((56, 44), "EMBER & SNOWFALL", font=brand, fill=CREAM + (225,))
    d.line((56, 80, 56 + brand.getlength("EMBER & SNOWFALL"), 80), fill=GOLD + (200,), width=2)
    lines = split_lines(headline)
    f = min((shrink_to("PlayfairDisplay-Italic.ttf", ln, W - 140, 132, 600) for ln in lines), key=lambda x: x.size)
    y = H - 150
    glow_text(base, (60, y + 10), subline.upper(), font("Montserrat.ttf", 30, 600), GOLD, 10, 90)
    y -= 40
    for ln in reversed(lines):
        glow_text(base, (54, y), ln, f, CREAM, 22, 120)
        y -= int(f.size * 1.02)
    out = pathlib.Path(out)
    base.convert("RGB").save(out, "JPEG", quality=90, optimize=True)
    if out.stat().st_size > 2_000_000:   # YouTube's limit
        base.convert("RGB").save(out, "JPEG", quality=78, optimize=True)
    return out
