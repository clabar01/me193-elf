#!/usr/bin/env bash
# Deploy the board app (board/) to AirFour as ~/ArduinoApps/me193_elf and start it.
#
#   board/deploy_board.sh
#   board/deploy_board.sh --python     # Python only: ~15 s, no sketch compile or reflash
#   echo arduino@<board IP> > board/.board            # other network: see board/board_host.sh
#
# Copies app.yaml, python/ (with sounds/, the YOLO model, models/yolov8n-320.onnx,
# made by tools/export_yolo.py, and the Piper voice, models/piper/en_US-amy-low.onnx
# and .onnx.json, from huggingface.co/rhasspy/piper-voices, copied only when its
# size on the board differs) and sketch/. 'app start' fails while another app runs, so
# the running app is stopped first. This never changes the board's default app; to
# make the elf start at boot (done 2026-12-04):
#   ssh $BOARD arduino-app-cli properties set default ~/ArduinoApps/me193_elf
# 'app start' recompiles and reflashes the MCU (a few minutes), so power-cycle the
# board afterwards before trusting it, keeping it still for the 2 s gyro calibration.
# --python copies only python/ (with sounds/ and models/) and restarts the app's
# container: the sketch keeps running (no reflash, no power cycle, the yaw carries
# on). A changed requirements.txt is installed when the container restarts, so
# --python covers it (piper-tts was added that way). Use the full deploy when sketch/
# or app.yaml changed, or when me193_elf isn't the app that is running.
set -euo pipefail
cd "$(dirname "$0")/.."

PY_ONLY=0
case "${1:-}" in
  "") ;;
  --python) PY_ONLY=1 ;;
  -h | --help) sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) echo "unknown option: $1 (use --help)" >&2; exit 2 ;;
esac

source board/board_host.sh
APP="ArduinoApps/me193_elf"
VOICE=board/python/models/piper/en_US-amy-low.onnx

copy_voice() {   # 63 MB: only when the board's copy is missing or a different size
  [[ -f $VOICE && -f $VOICE.json ]] || { echo "no $VOICE(.json): download them from huggingface.co/rhasspy/piper-voices (en/en_US/amy/low)" >&2; exit 1; }
  ssh "$BOARD" "mkdir -p $APP/python/models/piper"
  local f
  for f in "$VOICE" "$VOICE.json"; do
    if [[ "$(ssh "$BOARD" "stat -c %s $APP/python/models/piper/$(basename "$f") 2>/dev/null")" != "$(stat -f %z "$f")" ]]; then
      echo "copying $(basename "$f")"
      scp -q "$f" "$BOARD:$APP/python/models/piper/"
    fi
  done
}

echo "board: $BOARD"
if [[ $PY_ONLY == 1 ]]; then
  [[ -n "$(ssh "$BOARD" "docker ps -q -f name=^me193_elf-main-1\$")" ]] \
    || { echo "me193_elf isn't running: use the full deploy" >&2; exit 1; }
  echo "copying board/python/ to $BOARD:$APP/python/ (Python only)"
  scp -q board/python/*.py board/python/requirements.txt "$BOARD:$APP/python/"
  ssh "$BOARD" "mkdir -p $APP/python/sounds $APP/python/models"
  scp -q board/python/sounds/*.wav "$BOARD:$APP/python/sounds/"
  [[ -f board/python/models/yolov8n-320.onnx ]] && scp -q board/python/models/yolov8n-320.onnx "$BOARD:$APP/python/models/"
  copy_voice
  ssh "$BOARD" "docker restart me193_elf-main-1" >/dev/null
  echo "app restarted (sketch untouched, no power cycle needed)"
  exit 0
fi
echo "copying board/app.yaml, python/, sketch/ to $BOARD:$APP/"
ssh "$BOARD" "mkdir -p $APP/python $APP/sketch"
scp -q board/app.yaml "$BOARD:$APP/"
scp -q board/python/*.py board/python/requirements.txt "$BOARD:$APP/python/"
ssh "$BOARD" "mkdir -p $APP/python/sounds"
scp -q board/python/sounds/*.wav "$BOARD:$APP/python/sounds/"
[[ -f board/python/models/yolov8n-320.onnx ]] || { echo "no board/python/models/yolov8n-320.onnx: run tools/export_yolo.py first" >&2; exit 1; }
ssh "$BOARD" "mkdir -p $APP/python/models"
scp -q board/python/models/yolov8n-320.onnx "$BOARD:$APP/python/models/"
copy_voice
scp -q board/sketch/sketch.ino board/sketch/sketch.yaml "$BOARD:$APP/sketch/"

# Stop whatever app is running (including an old me193_elf), but never touch the default setting.
running=$(ssh "$BOARD" "arduino-app-cli app ps 2>/dev/null" | awk '$2 == "running" {print $1}' | sed 's/^user://')
for app in $running; do
  echo "stopping running app $app"
  ssh "$BOARD" "timeout -k 5 120 arduino-app-cli app stop ~/ArduinoApps/$app"
done
echo "starting me193_elf (compiles and flashes the sketch: a few minutes)"
ssh "$BOARD" "timeout -k 5 420 arduino-app-cli app start ~/$APP"
default=$(ssh "$BOARD" 'arduino-app-cli properties get default' 2>&1)
echo "$default"
echo
echo ">>> The MCU was reflashed: POWER-CYCLE THE BOARD before trusting it."
if [[ "$default" != *"/me193_elf)"* ]]; then
  echo ">>> me193_elf is NOT the default app: after the power cycle, run"
  echo ">>> 'arduino-app-cli app start ~/$APP' on the board."
fi
