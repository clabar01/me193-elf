#!/usr/bin/env bash
# Deploy the board app (board/) to AirFour as ~/ArduinoApps/me193_elf and start it.
#
#   board/deploy_board.sh
#   echo arduino@<board IP> > board/.board            # other network: see board/board_host.sh
#
# Copies app.yaml, python/ (with sounds/ and the YOLO model, models/yolov8n-320.onnx,
# made by tools/export_yolo.py) and sketch/. 'app start' fails while another app runs, so
# the running app is stopped first. This never changes the board's default app; to
# make the elf start at boot (done 2026-12-04):
#   ssh $BOARD arduino-app-cli properties set default ~/ArduinoApps/me193_elf
# 'app start' recompiles and reflashes the MCU (a few minutes), so power-cycle the
# board afterwards before trusting it, keeping it still for the 2 s gyro calibration.
set -euo pipefail
cd "$(dirname "$0")/.."

case "${1:-}" in
  "") ;;
  -h | --help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) echo "unknown option: $1 (use --help)" >&2; exit 2 ;;
esac

source board/board_host.sh
APP="ArduinoApps/me193_elf"

echo "board: $BOARD"
echo "copying board/app.yaml, python/, sketch/ to $BOARD:$APP/"
ssh "$BOARD" "mkdir -p $APP/python $APP/sketch"
scp -q board/app.yaml "$BOARD:$APP/"
scp -q board/python/*.py board/python/requirements.txt "$BOARD:$APP/python/"
ssh "$BOARD" "mkdir -p $APP/python/sounds"
scp -q board/python/sounds/*.wav "$BOARD:$APP/python/sounds/"
[[ -f board/python/models/yolov8n-320.onnx ]] || { echo "no board/python/models/yolov8n-320.onnx: run tools/export_yolo.py first" >&2; exit 1; }
ssh "$BOARD" "mkdir -p $APP/python/models"
scp -q board/python/models/yolov8n-320.onnx "$BOARD:$APP/python/models/"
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
