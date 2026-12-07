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
  - `guard(mode)` turns guard mode `on` or `off` (below).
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
- **Safety rule:** a command that contains an angle outside 0 to 180, or the phrase
  "spin around", is refused ("I can only look from 0 to 180") whatever plan the model
  made. The validator checks the command itself first, so a model that gets it wrong can't
  turn the elf. A number counts as an angle if it has a degree unit (`45 deg`, `45 degrees`,
  `45°`) or the command has a turning word (turn, rotate, face, spin, look, point,
  swivel, pivot, angle, heading). That errs on the safe side: "show 200 and turn to 90"
  is refused too. Numbers inside words and topics (`ME193`) don't count. Numbers written
  as words ("three hundred") get past this check, but `turn_to`'s own 0..180 check still
  refuses them.
- **Fast paths (no LLM):** exactly `/status`; `stop` cancels the running plan, drops
  queued commands, clears the matrix and stops the servo where it is; `guard on` arms
  guard mode, and `disarm` or `guard off` turns it off at once; `/servo_test` runs the servo vs. yaw test below; `/record` and
  `/sweep` are for recording guard data.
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

First run (`results/servo_yaw.csv`, IMU on the disc on the horn): 0° measured -85.6°
and 180° measured +83.4° (commanded -90 and +90 from center): gain 0.94, so the
disc turns about 6% less than commanded (or the gyro under-reads). Back at 90 it was
within 1.8° each time.

### Guard mode

The MPU-6050 sits on a disc on the servo horn. Armed (`guard on`, or any `guard(on)`
plan such as "guard the desk"), the elf watches for being picked up, tilted or shaken:

- **Arming and disarming skip the LLM:** exactly `guard on`, `guard off` and `disarm`
  (any case, a trailing `.` or `!` is fine) are fast paths, handled the moment they
  arrive. They are safety-critical. Turning the alarm off must never wait seconds
  for a plan, or depend on the model getting it right. And the 0.5B Qwen
  doesn't reliably pick `guard` (0/3 on the suite's guard tests on the Mac,
  where it turns "turn on guard mode" into `turn_to`). The prompt keeps a single guard
  example, so other phrasings ("watch my snacks, then show ON DUTY") still work when
  the model gets them.

- **Data:** besides the yaw, the sketch sends Python the accel x/y/z (g) and the x/y
  gyro (deg/s) at 20 Hz (`imu_motion`). Each message is a 50 ms average plus the peak
  x/y rotation and the peak distance of |accel| from 1 g over its five 100 Hz samples,
  so a short shake isn't lost between messages. It also says whether the servo is
  being driven.
- **Servo turning is not an alarm:** turning about the vertical axis doesn't change
  which way gravity points for the sensor, but starting and stopping wobbles the disc.
  So `guard.py` ignores everything while the servo moves and for 0.5 s after.
- **Triggers** (any one): tilt more than 20° from where it was when armed; |accel|
  more than `ADEV_G` from 1 g; x/y rotation faster than `GXY_DPS`. The thresholds are
  set from recorded data (below): 20 deg, 0.06 g, 12 deg/s.
- **Alarm:** "PUT ME DOWN" scrolls on the matrix, the JBL plays a siren and
  "Hey! Put me down!" (`board/python/sounds/alarm.wav`, made by `tools/make_sounds.py`),
  and a timestamped alert goes to `ME193/q/ceci/alert`:
  `{"event": "triggered", "reason": "tilted 34 deg", "naughty_count": 3, "audio": ..., "ts", "time"}`.
  Both repeat until `disarm` or `guard off`, or until the elf has been back in place
  and still for 5 s (a `cleared` alert). Then it stays armed.
- **Speaker:** played with `pw-play` through the board's PipeWire, the same way as the
  finger lock, which also paired the JBL and keeps it connected (`board/speaker/` there).
  If no Bluetooth speaker is connected, the alarm skips the sound. The alert's `audio`
  field says so, and so does a reply when guard turns on.
- **`naughty_count`:** every trigger, in `/status`, kept in `data/guard.json` on the
  board across restarts.
- `stop` doesn't touch guard mode, and the alarm scrolls over whatever a plan is showing.

Setting the thresholds (appends to `results/guard_motion.csv`, the data for the writeup):

```bash
python tools/guard_record.py still  --seconds 10          # hands off
python tools/guard_record.py sweep  --seconds 12 --sweep  # the elf sweeps by itself
python tools/guard_record.py pickup --seconds 20          # pick it up and put it down, ~3 times
python tools/guard_record.py shake  --seconds 15          # shake it, a few times
python tools/guard_thresholds.py --md results/guard_thresholds.md
```

`guard_thresholds.py` computes what the guard would see for every take, and puts each
threshold half-way (on a log scale) between the largest normal value (still, sweep)
and the smallest value from the kind of event it separates best. It then checks that
every pickup and shake take would be caught.

**Recorded thresholds (elf assembled, IMU inside, 2026-12-06):**

| feature | still / sweep (max) | pickups (2) | shakes (4 events) | threshold |
| --- | --- | --- | --- | --- |
| tilt from armed position | 0.3 / 0.7 deg | 34, 14 deg | 10-23 deg | 20 deg |
| x/y rotation peak | 2.6 / 4.5 deg/s | 143, 125 deg/s | 16-79 deg/s | 12 deg/s |
| distance of \|accel\| from 1 g | 0.025 / 0.028 g | 0.65, 0.97 g | 0.05-0.36 g | 0.06 g |

The servo barely shakes the elf: the 0.5 s after each sweep stop peaked at 2.6 deg/s
and 0.024 g. The thresholds are not the half-way values the script prints, because those
are computed from each take's peak. Within the shake take, the lightest shake reached
only 15.9 deg/s and 0.051 g, so the rotation threshold sits between it and normal (12
deg/s, 2.7x the sweep). One pickup tilted only 14 deg, under the requested 20, but
rotation and jolt caught it. Replaying the takes through `guard.py` gives no triggers on
still or sweep, and a trigger at the first event of each pickup and shake take.

**End-to-end test on the board (2026-12-06, JBL Go 4):** four deliberate touches each
triggered the alarm (siren and voice from the Go 4, "PUT ME DOWN", a `triggered` alert)
and each cleared after 5 s still. The lightest touches only reached 0.06-0.07 g and
13 deg/s, so the thresholds catch even gentle handling. Then about 8 minutes of tapping the
desk next to the elf and typing beside it, without touching the elf, gave no triggers.
The thresholds stayed as above. If an everyday bump ever does set it off, raise
`GXY_DPS` first.

**Demo setup:** keep the speaker off the surface the elf stands on, so the siren can't
shake the elf. Otherwise the vibration could keep it from counting as still, or set off a
new alarm.

### Speed on the board

AirFour reads 16 tok/s and writes 10.4 tok/s with Qwen 0.5B (Llama 1B: 6.9 and 3.9), so:

- **Static prompt:** the system prompt plus 16 example turns is about 745 tokens with
  Qwen's template and 753 with Llama's (692 before guard mode). It never changes and the command comes last, so
  `cache_prompt` means each command reads only its own ~11 tokens. That's well over the
  ~400 target: the servo skills needed 5 more examples and guard mode 1, and a 418-token version (before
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
python tests/test_guard.py                    # guard logic and speaker lookup, offline
llama-server -m models/qwen2.5-0.5b-instruct-q4_k_m.gguf --port 8081 -np 1 &
python tools/run_tests.py --label qwen2.5-0.5b --board-rates 16,10.4
python tools/run_tests.py --label llama3.2-1b  --board-rates 6.9,3.9   # after restarting with Llama

# on the board itself, through a tunnel to its llama-server:
ssh -f -N -L 18081:172.17.0.1:8081 $BOARD
python tools/run_tests.py --url http://127.0.0.1:18081 --label board-qwen2.5-0.5b
```

`tests/commands.yaml` has 44 commands with the plans they should produce (easy,
multi-step, yaw, out-of-scope, nonsense, too long, bad topic, turn, out-of-range turn, guard). `run_tests.py` writes
`results/<label>.csv` with pass/fail, why, the read/write time split and token counts,
plus a board-time estimate when you give `--board-rates`.

**Held-out set:** `tests/heldout.yaml` has 12 commands that Ceci wrote without looking at
the suite. It was committed before any later prompt change. Nothing is ever tuned
against it: it runs once, on the board with Qwen, and its score is reported separately.

### Results (44 commands, `results/*.csv`)

| | Qwen 0.5B, board | Qwen 0.5B, Mac | Llama 1B, Mac |
| --- | --- | --- | --- |
| Passed | 32/44 | 33/44 | 38/44 |
| Passed without the command checks | 29 | 30 | 33 |
| Turn (7) / out-of-range turns (3) / guard (3) | 6 / 3 / 0 | 6 / 3 / 0 | 6 / 3 / 2 |
| Median per command | 3.0 s (read 0.9 + write 2.0) | 0.11 s | 0.12 s |
| Slowest command | 5.0 s | 0.22 s | 0.26 s |

Per command the board reads a median of 10 new tokens (the other ~735 are cached) and
writes 18. The command checks (the safety rule among them) now catch every
out-of-range turn. Qwen answers all three guard phrasings with a refusal, which is why
`guard on`, `guard off` and `disarm` are exact fast paths (see Guard mode).
`results/board-llama3.2-1b.csv` is the older 41-command run (31/41, median 7.4 s, slowest
15.2 s, warm-up ~100 s); Llama was not re-run on the board.

### Held-out set (12 commands, run once)

`tests/heldout.yaml` holds 12 commands written by someone who hadn't seen the suite.
They were committed before the guard and safety prompt changes and run exactly once, on the
board with Qwen 0.5B, after the final deploy. Nothing was tuned against them.

| | Qwen 0.5B, board |
| --- | --- |
| Passed | **8/12** (7 without the command checks) |
| Median / slowest | 3.2 s / 5.9 s |

Misses: "pls light up NOEL on the leds" added a sweep; "type JOY on the display and let me
know when ur finished" was refused; "scroll SNOW, after that scroll ICE" became four sweeps;
"send your yaw angle to topic santa" left the yaw out of the message. All three refusal
commands passed (including "turn all the way around to 300", which the safety rule refuses
on its own), and so did both turns and the heading question.
