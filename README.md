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

(Block 3 below replaced the "hi" rule with the LLM planner.)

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

## Block 3: the LLM brain

Every command except the fast paths goes to a local `llama-server`, which can only
answer with a plan of skills. `board/python/planner.py` holds the prompt, the grammar
(GBNF, no whitespace allowed) and the validator; the board app and the Mac test runner
both import it.

- **Skills:**
  - `matrix_text(text)` scrolls text on the matrix.
  - `get_yaw()` reads the yaw.
  - `reply(topic, text, include)` publishes; `include: ["yaw"]` appends the yaw.
  - `refuse(reason)` publishes "Sorry, <reason>".
- **Compact output:** the model writes `[{"skill":"matrix_text","text":"Hi"}]` and the
  validator fills in the rest: a closing reply if there is none, topic `ME193/q/ceci/reply`,
  text `I am done` (`My yaw is` with yaw), include `[]`. The full form would be 37-39
  tokens, about 2 s more per command on the board.
- **Validator:** text at most 40 characters; topics only letters, numbers, `/ _ -`;
  unknown skills or bad arguments, or a refusal mixed with other steps, become one refusal.
  It also checks the plan against the command:
  - **Only your words:** text must come from the command, so the elf never shows or
    sends words it made up.
  - **Only named topics:** a reply goes elsewhere only to a topic the command names
    (`topic fred`), and every named topic must be valid and actually get a reply.
- **Fast paths (no LLM):** exactly `/status`; `stop` cancels the running plan, drops
  queued commands and clears the matrix.
- **Topic `plan`:** every LLM command publishes `{"command", "raw", "plan", "timing"}`.
  `timing` splits the time into `prompt_ms` (reading the prompt), `predict_ms`
  (writing the plan) and `overhead_ms`, with token counts. The app log has the same split.

### Speed on the board

AirFour reads 16 tok/s and writes 10.4 tok/s with Qwen 0.5B (Llama 1B: 6.9 and 3.9), so:

- **Static prompt:** the system prompt plus 10 example turns is 485 tokens with Qwen's
  template and 507 with Llama's. It never changes and the command comes last, so
  `cache_prompt` means each command reads only its own ~10 tokens. That's over the
  ~400 target: a 418-token version scored one test worse on each model and broke Fred's
  pattern on Llama, and the extra length costs only at warm-up. No live state goes in
  the prompt; `get_yaw` reads the yaw when the plan runs.
- **Template asked once:** the chat template is fetched from the server once and reused,
  so the prefix stays byte-identical. Llama 3.2's template contains today's date.
- **Always running, warmed at start:** `llama-server` runs all the time as a user service
  (`board/llama/`). At startup the app sends one dummy command, retrying every 10 s, so
  the first real command doesn't pay for the whole prompt (about 30 s with Qwen).

Install `llama-server` on the board once `~/llama.cpp` has finished building:

```bash
board/llama/install_llama_service.sh          # Qwen 0.5B; "llama" for Llama 1B
```

It listens on `172.17.0.1:8081` (docker0). The app container reaches the board at that
address, and it can't be reached from Wi-Fi. Set `ELF_LLM_URL` to override.

### Tests

```bash
python tests/test_planner.py                  # validator, offline
llama-server -m models/qwen2.5-0.5b-instruct-q4_k_m.gguf --port 8081 -np 1 &
python tools/run_tests.py --label qwen2.5-0.5b --board-rates 16,10.4
python tools/run_tests.py --label llama3.2-1b  --board-rates 6.9,3.9   # after restarting with Llama
```

`tests/commands.yaml` has 31 commands with the plans they should produce (easy,
multi-step, yaw, out-of-scope, nonsense, too long, bad topic). `run_tests.py` writes
`results/<label>.csv` with pass/fail, why, the read/write time split and token counts,
plus a board-time estimate when you give `--board-rates`.

### Results (31 commands, `results/*.csv`)

| | Qwen 0.5B, board | Llama 1B, board | Qwen 0.5B, Mac | Llama 1B, Mac |
| --- | --- | --- | --- | --- |
| Passed | 27/31 | 26/31 | 25/31 | 26/31 |
| Passed without the command checks | 24 | 23 | 21 | 23 |
| Median per command | 2.6 s (read 0.8 + write 1.8) | 6.8 s (read 2.1 + write 4.7) | 0.09 s | 0.13 s |
| Slowest command | 5.3 s | 12.9 s | 0.2 s | 0.26 s |
| Warm-up (whole prompt, once) | 30 s (485 tokens) | ~73 s (507 tokens, estimate) | 0.1 s | 0.2 s |

Per command the board reads a median of 10 new tokens (the rest is cached) and writes 16-17.
