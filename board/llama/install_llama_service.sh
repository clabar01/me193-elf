#!/usr/bin/env bash
# Install and start llama-server on AirFour as a user service that runs all
# the time (boot included: lingering is on for user arduino).
#
#   board/llama/install_llama_service.sh [qwen|llama]     (default qwen)
#
# Needs ~/llama.cpp/build/bin/llama-server to exist (it doesn't build it) and
# the GGUF in ~/models on the board. Run it again to switch models.
# Logs:  ssh arduino@airfour.local journalctl --user -u me193-llama -f
set -euo pipefail
BOARD=${BOARD:-arduino@airfour.local}
cd "$(dirname "$0")"
case "${1:-qwen}" in
  qwen)  MODEL=qwen2.5-0.5b-instruct-q4_k_m.gguf ;;
  llama) MODEL=Llama-3.2-1B-Instruct-Q4_K_M.gguf ;;
  *) echo "usage: $0 [qwen|llama]" >&2; exit 2 ;;
esac

ssh "$BOARD" "test -x ~/llama.cpp/build/bin/llama-server" \
  || { echo "no ~/llama.cpp/build/bin/llama-server on the board yet (still compiling?)" >&2; exit 1; }
ssh "$BOARD" "test -f ~/models/$MODEL" \
  || { echo "~/models/$MODEL is missing on the board" >&2; exit 1; }

ssh "$BOARD" "mkdir -p ~/.config/systemd/user/me193-llama.service.d"
scp -q llama-server.service "$BOARD:.config/systemd/user/me193-llama.service"
ssh "$BOARD" "printf '[Service]\nEnvironment=ELF_MODEL=%%h/models/$MODEL\n' > ~/.config/systemd/user/me193-llama.service.d/model.conf
  systemctl --user daemon-reload && systemctl --user enable me193-llama && systemctl --user restart me193-llama"

echo "waiting for llama-server ($MODEL) to load..."
for _ in $(seq 60); do
  if ssh "$BOARD" "curl -sf http://172.17.0.1:8081/health" >/dev/null 2>&1; then
    echo "llama-server is up on 172.17.0.1:8081 with $MODEL"
    echo "(restart the elf app, or wait for its warm-up retry, to cache the prompt)"
    exit 0
  fi
  sleep 2
done
echo "llama-server didn't answer within 2 min; see: journalctl --user -u me193-llama" >&2
exit 1
