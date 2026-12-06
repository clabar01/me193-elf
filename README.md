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
board/deploy_board.sh                       # board at arduino@airfour.local
```

On another network, put the board's SSH target in `board/.board` (not in git):
`echo arduino@10.247.137.88 > board/.board`. Delete the file to go back to `airfour.local`;
`BOARD=...` on the command line beats both. The deploy and llama scripts read it.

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
  - `turn_to(angle)` turns the elf on its servo, 0 to 180 (90 is straight ahead).
  - `sweep()` looks around: 0, then 180, then back to 90.
  - `reply(topic, text, include)` publishes; `include: ["yaw"]` appends the yaw (the
    validator puts a `get_yaw` before it if the model left that out).
  - `refuse(reason)` publishes "Sorry, <reason>".
- **Compact output:** the model writes `[{"skill":"matrix_text","text":"Hi"}]` and the
  validator fills in the rest: a closing reply if there is none, topic `ME193/q/ceci/reply`,
  text `I am done` (`My yaw is` with yaw), include `[]`. The full form would be 37-39
  tokens, about 2 s more per command on the board.
- **Validator:** text at most 40 characters; topics only letters, numbers, `/ _ -`;
  unknown skills or bad arguments, or a refusal mixed with other steps, become one refusal.
  An angle outside 0..180 becomes the refusal "I can only look from 0 to 180".
  It also checks the plan against the command:
  - **Only your words:** text must come from the command, so the elf never shows or
    sends words it made up.
  - **Only named topics:** a reply goes elsewhere only to a topic the command names
    (`topic fred`), and every named topic must be valid and actually get a reply.
- **Fast paths (no LLM):** exactly `/status`; `stop` cancels the running plan, drops
  queued commands, clears the matrix and stops the servo where it is; `/servo_test`
  runs the servo vs. yaw test below.
- **Topic `plan`:** every LLM command publishes `{"command", "raw", "plan", "timing"}`.
  `timing` splits the time into `prompt_ms` (reading the prompt), `predict_ms`
  (writing the plan) and `overhead_ms`, with token counts. The app log has the same split.

### The servo

A micro servo turns the elf: signal on D9, power on 5V, ground on GND (the MPU-6050
stays on the header I2C pins). The sketch drives it with the `Servo` library:

- **Centered at boot:** it goes to 90° before the gyro calibration (so the move can't
  spoil the bias), which is also the position to attach the horn in. Its starting
  position is unknown, so it creeps there with short bursts of pulses instead of jumping.
- **Not driven while idle:** 300 ms after reaching its target it is detached, and the
  next move re-attaches it at the same angle. This core makes the servo pulses in
  software and they jitter when the board is busy, so a held servo quivers; idle, it
  can't, and its buzz can't disturb the yaw. `servo_done` means "arrived and released".
- **Smooth:** 3° every 33 ms (90°/s), so the elf doesn't wobble; 0 to 180 takes 2 s.
  The sketch tells Python when it arrives (`servo_done`), and the plan waits for that.
- **Clamped** to 0..180 in the sketch too, whatever Python sends.

Commanded angle vs. measured yaw, for the writeup:

```bash
python tools/servo_yaw_test.py                # -> results/servo_yaw.csv, about 15 s
```

The elf turns 90, 0, 90, 180, 90; at each stop it settles 1.5 s, averages the yaw for
0.5 s and publishes a row. The tool fits `yaw_change = gain x commanded_change`
(gain near +1 or -1 means the IMU follows the servo) and writes the error per step.
It warns if the IMU barely turned, which means the elf isn't on the horn.

### Speed on the board

AirFour reads 16 tok/s and writes 10.4 tok/s with Qwen 0.5B (Llama 1B: 6.9 and 3.9), so:

- **Static prompt:** the system prompt plus 15 example turns is 692 tokens with Qwen's
  template (about 700 with Llama's). It never changes and the command comes last, so
  `cache_prompt` means each command reads only its own ~11 tokens. That's well over the
  ~400 target: the servo skills needed 5 more examples, and a 418-token version (before
  the servo) already scored worse and broke Fred's pattern on Llama. The extra length
  costs only at warm-up. No live state goes in the prompt; `get_yaw` reads the yaw when
  the plan runs. Qwen is sensitive to the examples: reordering them moves its score by
  about 2 tests either way.
- **Template asked once:** the chat template is fetched from the server once and reused,
  so the prefix stays byte-identical. Llama 3.2's template contains today's date.
- **Always running, warmed at start:** `llama-server` runs all the time as a user service
  (`board/llama/`). At startup the app sends one dummy command, retrying every 10 s, so
  the first real command doesn't pay for the whole prompt (43 s with Qwen).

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

# on the board itself, through a tunnel to its llama-server:
ssh -f -N -L 18081:172.17.0.1:8081 $BOARD
python tools/run_tests.py --url http://127.0.0.1:18081 --label board-qwen2.5-0.5b
```

`tests/commands.yaml` has 41 commands with the plans they should produce (easy,
multi-step, yaw, out-of-scope, nonsense, too long, bad topic, turn, out-of-range turn). `run_tests.py` writes
`results/<label>.csv` with pass/fail, why, the read/write time split and token counts,
plus a board-time estimate when you give `--board-rates`.

### Results (41 commands, `results/*.csv`)

| | Qwen 0.5B, board | Llama 1B, board | Qwen 0.5B, Mac | Llama 1B, Mac |
| --- | --- | --- | --- | --- |
| Passed | 31/41 | 31/41 | 31/41 | 33/41 |
| Passed without the command checks | 30 | 27 | 30 | 29 |
| Turn commands (7) / out-of-range turns (3) | 7 / 2 | 5 / 2 | 7 / 2 | 5 / 2 |
| Median per command | 3.2 s (read 1.0 + write 2.2) | 7.4 s (read 2.6 + write 4.6) | 0.11 s | 0.12 s |
| Slowest command | 5.8 s | 15.2 s | 0.18 s | 0.26 s |
| Warm-up (whole prompt, once) | 43 s (692 tokens) | ~100 s (estimate) | 0.1 s | 0.2 s |

Per command the board reads a median of 10-11 new tokens (the rest is cached) and
writes 14-18. Both models miss "spin around 360 degrees" (they sweep instead of
refusing). Llama also refuses two of the combined turn commands.
