# me193-elf

ME193 final project: an AI elf running on an Arduino Uno Q. It listens for MQTT commands and responds using a small local LLM.

## Overview

- **Hardware:** Arduino Uno Q
- **Messaging:** MQTT, for sending commands to the elf
- **Brain:** A small on-device LLM (GGUF model)

## Setup

1. Create a virtual environment: `python3 -m venv .venv && source .venv/bin/activate`
2. Put the GGUF model file in `models/`. Model files are not tracked in git.


## Stage 0: plumbing (no LLM yet)

Board app `me193_elf` in `board/` (App Lab layout: `app.yaml`, `python/`, `sketch/`).

- **MQTT:** `test.mosquitto.org`, WebSockets on port 8080, a unique client ID per run.
  Topics under `ME193/q/ceci/`:

  | Topic | From | Contents |
  | --- | --- | --- |
  | `cmd` | Mac | plain text commands |
  | `reply` | elf | `I am done` after a "hi" command |
  | `status` | elf | JSON status: retained heartbeat every 10 s, and the answer to `/status`. Last Will (retained): `offline` |

- **Commands:** a message containing `hi` (any case, plain substring) scrolls "Hi" on
  the LED matrix, then publishes `I am done` to `reply`. Exactly `/status` publishes
  `{"type", "state", "uptime_s", "last_command", "yaw_deg", "yaw_total_deg",
  "gyro_bias_dps", "cal_std_dps", "client_id", "ts"}` to `status`. Anything else is ignored.
- **Yaw:** the sketch reads the MPU-6050 (I2C 0x68, or 0x69) at 100 Hz and integrates
  the sensor's Z gyro, starting at 0, minus a bias measured over the first 2 s after
  boot. **Keep the board still while it starts.**

Deploy (does not change the board's default app):

```bash
board/deploy_board.sh                       # BOARD=arduino@<ip> if airfour.local fails
```

Test from the Mac:

```bash
pip install -r requirements.txt
python tools/send.py hi
python tools/send.py /status
python tools/send.py --listen               # just watch reply + status
```

This is a public broker: anyone can read these topics or send the elf a command.
