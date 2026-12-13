"""Overlay Mr. Know It All on a video and make him "talk" with the narration.

Usage:
  python talking_mascot.py --video in.mp4 --out out.mp4 --frames ./mascot --layout split|full
The mouth opens/closes with the voice loudness; he also bobs and bounces.
"""
import argparse
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image


def find_ffmpeg(explicit=None):
    if explicit:
        return explicit
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg") or "ffmpeg"


def probe(ffmpeg, path):
    """Return (width, height, fps, duration) using ffmpeg's own output."""
    r = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, text=True)
    info = r.stderr
    import re
    m = re.search(r"Stream.*Video.* (\d{2,5})x(\d{2,5})", info)
    w, h = int(m.group(1)), int(m.group(2))
    f = re.search(r"(\d+(?:\.\d+)?) fps", info)
    fps = float(f.group(1)) if f else 30.0
    d = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", info)
    dur = int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3))
    return w, h, fps, dur


def loudness_per_frame(ffmpeg, path, fps, n_frames, sr=16000):
    raw = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
        capture_output=True, check=True,
    ).stdout
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    hop = sr / fps
    win = int(hop * 1.5)
    lv = np.zeros(n_frames, dtype=np.float32)
    for i in range(n_frames):
        c = int(i * hop + hop / 2)
        seg = a[max(0, c - win // 2): c + win // 2]
        lv[i] = math.sqrt(float(np.mean(seg ** 2))) if seg.size else 0.0
    ref = np.percentile(lv[lv > 0], 95) if np.any(lv > 0) else 1.0
    lv = np.clip(lv / max(ref, 1e-6), 0, 1.2)
    # attack/release smoothing
    out = np.zeros_like(lv)
    v = 0.0
    for i, x in enumerate(lv):
        v = v + (x - v) * (0.75 if x > v else 0.35)
        out[i] = v
    return out


def mouth_states(level, min_hold=2):
    states = np.where(level < 0.15, 0, np.where(level < 0.5, 1, 2))
    # hold each state a couple of frames so the mouth doesn't flicker
    out = states.copy()
    cur, held = out[0], 0
    for i in range(len(out)):
        if states[i] != cur and held >= min_hold:
            cur, held = states[i], 0
        out[i] = cur
        held += 1
    return out


def load_mascot(frames_dir, height):
    names = ["mascot_closed.png", "mascot_half.png", "mascot_open.png"]
    imgs = [Image.open(Path(frames_dir) / n).convert("RGBA") for n in names]
    bbox = imgs[0].getbbox()
    for im in imgs[1:]:
        b = im.getbbox()
        bbox = (min(bbox[0], b[0]), min(bbox[1], b[1]), max(bbox[2], b[2]), max(bbox[3], b[3]))
    imgs = [im.crop(bbox) for im in imgs]
    w = int(imgs[0].width * height / imgs[0].height)
    return [im.resize((w, height), Image.LANCZOS) for im in imgs]


def paste(frame, sprite, x, y):
    """Alpha-blend an RGBA PIL sprite onto an HxWx3 uint8 frame at (x, y)."""
    s = np.asarray(sprite, dtype=np.float32)
    H, W = frame.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(W, x + s.shape[1]), min(H, y + s.shape[0])
    if x1 <= x0 or y1 <= y0:
        return
    sub = s[y0 - y: y1 - y, x0 - x: x1 - x]
    a = sub[..., 3:4] / 255.0
    region = frame[y0:y1, x0:x1].astype(np.float32)
    frame[y0:y1, x0:x1] = (sub[..., :3] * a + region * (1 - a)).astype(np.uint8)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--video", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--frames", required=True)
    p.add_argument("--layout", choices=["split", "full"], default="split")
    p.add_argument("--ffmpeg", default=None)
    args = p.parse_args()

    ffmpeg = find_ffmpeg(args.ffmpeg)
    W, H, fps, dur = probe(ffmpeg, args.video)
    n = int(round(dur * fps))
    level = loudness_per_frame(ffmpeg, args.video, fps, n)
    states = mouth_states(level)

    m_h = int(H * (0.21 if args.layout == "split" else 0.22))
    sprites = load_mascot(args.frames, m_h)
    m_w = sprites[0].width
    if args.layout == "split":
        # gameplay is on top and captions sit just under the middle line,
        # so Mr. Know It All presents from the bottom-left of the story half
        base_x, base_y = int(W * 0.03), H - m_h - int(H * 0.04)
    else:
        base_x, base_y = int(W * 0.03), H - m_h - int(H * 0.06)

    dec = subprocess.Popen(
        [ffmpeg, "-v", "error", "-i", args.video, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        stdout=subprocess.PIPE,
    )
    enc = subprocess.Popen(
        [ffmpeg, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
         "-r", f"{fps}", "-i", "-", "-i", args.video, "-map", "0:v", "-map", "1:a?",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
         "-c:a", "copy", "-shortest", args.out],
        stdin=subprocess.PIPE,
    )
    fsize = W * H * 3
    i = 0
    while True:
        buf = dec.stdout.read(fsize)
        if len(buf) < fsize:
            break
        frame = np.frombuffer(buf, dtype=np.uint8).reshape(H, W, 3).copy()
        k = min(i, n - 1)
        t = i / fps
        lv = float(level[k])
        sprite = sprites[int(states[k])]
        # motion: gentle idle bob + bounce and squash when talking loudly
        bob = math.sin(t * 2 * math.pi * 0.7) * H * 0.003
        bounce = -lv * H * 0.008
        scale = 1.0 + 0.035 * lv
        angle = math.sin(t * 2 * math.pi * 0.45) * 2.0 + lv * 1.5
        sw, sh = int(m_w * scale), int(m_h * scale)
        spr = sprite.resize((sw, sh), Image.BILINEAR).rotate(angle, resample=Image.BICUBIC, expand=True)
        x = base_x - (spr.width - m_w) // 2
        y = int(base_y + bob + bounce) - (spr.height - m_h)
        paste(frame, spr, x, y)
        enc.stdin.write(frame.tobytes())
        i += 1
    enc.stdin.close()
    dec.wait()
    enc.wait()
    if enc.returncode != 0:
        sys.exit("ffmpeg encoding failed")
    print(f"Mascot added: {args.out} ({i} frames)")


if __name__ == "__main__":
    main()
