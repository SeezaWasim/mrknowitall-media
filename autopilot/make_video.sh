#!/bin/bash
# Make one Mr. Know It All video from a topic pack.
# Usage: make_video.sh /path/to/pack.json /path/to/output.mp4
#
# Layout (1080x1920): gameplay on top (1080x840), story square below (1080x1080)
# with captions just under the middle line and Mr. Know It All bottom-left.
set -euo pipefail
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$HOME/.homebrew/bin:$PATH"
PACK="$1"; OUT="$2"
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE/MoneyPrinterTurbo"
ulimit -n 10240 || true

RAW="${RAW_IN:-${OUT%.mp4}.raw.mp4}"   # RAW_IN: reuse another render's story video
CLIPS="${OUT%.mp4}.clips.txt"

if [ -f "$RAW" ]; then
  echo ">> Reusing already-rendered story video: $RAW"
else
  # 1. Pick one relevant Pixabay clip per keyword, in narration order.
  echo ">> Picking Pixabay clips..."
  uv run python "$HERE/footage/pixabay_pick.py" "$PACK" "$CLIPS"
  MATERIALS="$(paste -sd, "$CLIPS")"
  NCLIPS="$(wc -l < "$CLIPS" | tr -d ' ')"; NCLIPS=$((NCLIPS + 1))

  NARR="$(uv run python -c 'import json,sys; print(json.load(open(sys.argv[1]))["narration"])' "$PACK")"
  # ~2.8 spoken words per second at 1.12x voice speed -> seconds per clip so each clip lines up with its part of the script
  CLIPSEC="$(uv run python -c 'import sys; w=len(sys.argv[1].split()); n=int(sys.argv[2]); print(max(2, round(w/2.8/n)))' "$NARR" "$NCLIPS")"

  # 2. Voice, captions and story video (square) from those clips, in order.
  uv run python cli.py \
    --video-script "$NARR" \
    --video-source local \
    --video-materials "$MATERIALS" \
    --video-aspect 1:1 \
    --video-concat-mode sequential \
    --video-clip-duration "$CLIPSEC" \
    --video-language en-US \
    --voice-name en-US-ChristopherNeural-Male \
    --voice-rate 1.12 \
    --bgm-type none \
    --bgm-volume 0.12 \
    --subtitle-enabled \
    --font-name BeVietnamPro-Bold.ttf \
    --font-size 78 \
    --text-fore-color "#FFFFFF" \
    --stroke-color "#000000" \
    --stroke-width 5 \
    --subtitle-display-mode word_by_word \
    --subtitle-animation pop_spring \
    --subtitle-position custom \
    --custom-position 6 \
    --stop-at video
  cp "$(ls -t storage/tasks/*/final-*.mp4 | head -1)" "$RAW"
fi

FF="$(uv run python -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')"
# The ffmpeg bundled with imageio has no drawtext filter on Linux (the cloud runner), which silently
# dropped the hook, dates and recap card. Use the installed ffmpeg when only that one can draw text.
can_draw_text() { case "$("$1" -hide_banner -filters 2>/dev/null)" in *" drawtext "*) return 0;; esac; return 1; }
if ! can_draw_text "$FF"; then
  SYSFF="$(command -v ffmpeg || true)"
  if [ -n "$SYSFF" ] && can_draw_text "$SYSFF"; then FF="$SYSFF"
  else echo "::warning::No ffmpeg with drawtext found - the hook, dates and recap card will be missing"; fi
fi
BASE="$HERE/MoneyPrinterTurbo/storage/_base_tmp.mp4"
rm -f "$BASE"

# Hook title shown big for the first 3 seconds (from the pack's "hook_text").
HOOKFILE="${OUT%.mp4}.hook.txt"
RECAPFILE="${OUT%.mp4}.recap.txt"
VSFILE="${OUT%.mp4}.vs.txt"
uv run python - "$PACK" "$HOOKFILE" "$RECAPFILE" "$VSFILE" <<'PY'
import json, sys, textwrap
pack = json.load(open(sys.argv[1]))
hook = pack.get("hook_text", "").strip().upper()
open(sys.argv[2], "w").write("\n".join(textwrap.wrap(hook, 16)) if hook else "")
# "versus": the two dates/numbers being compared (e.g. "1886 VS 1889"), shown big with the hook
open(sys.argv[4], "w").write(pack.get("versus", "").strip().upper())
# "recap_text": saveable recap card for the last 2.5 seconds (fact, number, date) + SAVE THIS
recap = [l.strip().upper() for l in pack.get("recap_text", "").split("\n") if l.strip()]
recap = [w for l in recap for w in textwrap.wrap(l, 20)]
open(sys.argv[3], "w").write("\n".join(recap + ["", "SAVE THIS"]) if recap else "")
PY
FONT="$HERE/MoneyPrinterTurbo/resource/fonts/BeVietnamPro-Bold.ttf"
HOOKF=""
if [ -s "$HOOKFILE" ]; then
  HOOKF=",drawtext=fontfile='$FONT':textfile='$HOOKFILE':fontsize=88:fontcolor=0x1A2657:line_spacing=12:box=1:boxcolor=0xFDC017:boxborderw=36:x=(w-text_w)/2:y=HOOKY:enable='lt(t,3)'"
fi
if [ -s "$VSFILE" ]; then
  HOOKF="$HOOKF,drawtext=fontfile='$FONT':textfile='$VSFILE':fontsize=110:fontcolor=0xFFFFFF:box=1:boxcolor=0xD62828:boxborderw=30:x=(w-text_w)/2:y=VSY:enable='lt(t,3)'"
fi
# split screen: hook centred in the gameplay half, or near its top when the versus line sits below it
SPLIT_HOOKY="(840-text_h)/2"; [ -s "$VSFILE" ] && SPLIT_HOOKY=90
# End card for the last 2.5 seconds: the pack's recap card ("recap_text" + SAVE THIS), centred on
# the whole frame; packs without one get the brand card (text in footage/endcard.txt).
ENDF=""
DUR="$("$FF" -i "$RAW" 2>&1 | awk -F'[:, ]+' '/Duration/{printf "%.2f", $3*3600+$4*60+$5; exit}' || true)"
if [ -s "$RECAPFILE" ] && [ -n "$DUR" ]; then
  ENDF=",drawtext=fontfile='$FONT':textfile='$RECAPFILE':fontsize=74:fontcolor=0xFFFFFF:line_spacing=18:box=1:boxcolor=0x1A2657:boxborderw=44:x=(w-text_w)/2:y=(h-text_h)/2:enable='gte(t,$(awk -v d="$DUR" 'BEGIN{printf "%.2f", d-2.5}'))'"
elif [ -s "$HERE/footage/endcard.txt" ] && [ -n "$DUR" ]; then
  ENDF=",drawtext=fontfile='$FONT':textfile='$HERE/footage/endcard.txt':fontsize=62:fontcolor=0xFFFFFF:line_spacing=14:box=1:boxcolor=0x1A2657:boxborderw=36:x=(w-text_w)/2:y=HOOKY:enable='gte(t,$(awk -v d="$DUR" 'BEGIN{printf "%.2f", d-2.5}'))'"
fi

# 3. Gameplay: a random clip (game HUD cropped off: the mission text at the bottom, the minimap and
#    the wanted stars at the edges, so nothing on top competes with the fact) from gameplay/ (or gameplay.mp4), starting at a random point.
GP=""
if [ -z "${NO_GAMEPLAY:-}" ] && [ -d "$HERE/gameplay" ]; then
  GP="$(ls "$HERE"/gameplay/*.mp4 2>/dev/null | awk 'BEGIN{srand()} {a[NR]=$0} END{if(NR) print a[int(rand()*NR)+1]}')"
fi
[ -z "$GP" ] && [ -z "${NO_GAMEPLAY:-}" ] && [ -f "$HERE/gameplay.mp4" ] && GP="$HERE/gameplay.mp4"

if [ -n "$GP" ]; then
  LAYOUT=split
  GDUR="$("$FF" -i "$GP" 2>&1 | awk -F'[:, ]+' '/Duration/{print int($3*3600+$4*60+$5); exit}' || true)"
  OFF=0; [ "${GDUR:-0}" -gt 180 ] && OFF=$(( RANDOM % (GDUR - 120) ))
  for TRY in 1 2; do
    if "$FF" -v error -y -i "$RAW" -ss "$OFF" -stream_loop -1 -i "$GP" -filter_complex \
    "[0:v]scale=1080:1080,setsar=1[story];[1:v]crop=iw:ih*0.78:0:ih*0.06,scale=1080:840:force_original_aspect_ratio=increase,crop=1080:840,setsar=1[game];[game][story]vstack=inputs=2$(H="${HOOKF//HOOKY/$SPLIT_HOOKY}"; echo "${H//VSY/840-text_h-60}")${ENDF//HOOKY/(840-text_h)/2},format=yuv420p[v]" \
    -map "[v]" -map 0:a -shortest -c:v libx264 -preset veryfast -crf 20 -c:a aac -b:a 192k "$BASE"; then break; fi
    echo "::warning::Text overlays failed - making the video without the hook, dates and recap card"; HOOKF=""; ENDF=""
  done
else
  # no gameplay: put the square story in the middle of a 9:16 frame over a blurred copy
  LAYOUT=full
  for TRY in 1 2; do
    if "$FF" -v error -y -i "$RAW" -filter_complex \
    "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=20[bg];[0:v]scale=1080:1080[fg];[bg][fg]overlay=0:420$(H="${HOOKF//HOOKY/(420-text_h)/2}"; echo "${H//VSY/500}")${ENDF//HOOKY/(420-text_h)/2},format=yuv420p[v]" \
    -map "[v]" -map 0:a -c:v libx264 -preset veryfast -crf 20 -c:a aac -b:a 192k "$BASE"; then break; fi
    echo "::warning::Text overlays failed - making the video without the hook, dates and recap card"; HOOKF=""; ENDF=""
  done
fi

[ -f "$BASE" ] || { echo "Layout step failed"; exit 1; }

# 4. Mr. Know It All talking overlay.
if [ -f "$HERE/mascot/talking_mascot.py" ]; then
  uv run python "$HERE/mascot/talking_mascot.py" --video "$BASE" --out "$OUT" \
    --frames "$HERE/mascot" --layout "$LAYOUT" --ffmpeg "$FF"
  rm -f "$BASE"
else
  mv "$BASE" "$OUT"
fi
rm -f "$CLIPS" "$HOOKFILE" "$RECAPFILE" "$VSFILE"
[ -n "${KEEP_RAW:-}" ] || rm -f "$RAW"
echo "VIDEO_DONE $OUT"
