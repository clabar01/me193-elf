# me193-elf: final results

Every number here comes from a file in `results/` or from a run on AirFour, the Arduino
UNO Q (4-core Kryo-V2 at 2.0 GHz). The source is given under each table. Dates are
when the data was measured (December 2026).

## The model: Qwen2.5-0.5B-Instruct

From the model's `config.json` (Hugging Face, `Qwen/Qwen2.5-0.5B-Instruct`). The same
values are in the header of the GGUF file the elf runs
(`qwen2.5-0.5b-instruct-q4_k_m.gguf`, read 2026-12-07):

| | config.json | GGUF key | value |
| --- | --- | --- | --- |
| Layers | `num_hidden_layers` | `qwen2.block_count` | 24 |
| Hidden size | `hidden_size` | `qwen2.embedding_length` | 896 |
| Attention heads | `num_attention_heads` | `qwen2.attention.head_count` | 14 |
| KV heads (grouped-query attention, 7 query heads per KV head) | `num_key_value_heads` | `qwen2.attention.head_count_kv` | 2 |
| Vocabulary | `vocab_size` | `tokenizer.ggml.tokens` (length) | 151,936 |
| FFN size | `intermediate_size` | `qwen2.feed_forward_length` | 4,864 |
| Context | `max_position_embeddings` | `qwen2.context_length` | 32,768 |

So each head is 896 / 14 = 64 wide. `tie_word_embeddings` is true. llama-bench counts
630 M parameters for this file, because the GGUF stores the output matrix separately
(151,936 x 896 = 136 M on top of the 494 M).

## LLM speed on the board (llama-bench)

`llama-bench -p 512 -n 128 -t 4 -r 3` on AirFour, llama.cpp build 0570c9701 (12993),
CPU backend, run 2026-12-07 (`results/llama_bench.md`). It agrees with the rates measured on 2026-12-04 and used
throughout (16 / 10.4 and 6.9 / 3.9 tok/s).

| model | size | params | reading the prompt (pp512) | writing (tg128) |
| --- | --- | --- | --- | --- |
| Qwen2.5-0.5B-Instruct Q4_K_M | 463 MiB | 630 M | 16.33 ± 0.06 tok/s | 10.57 ± 0.11 tok/s |
| Llama-3.2-1B-Instruct Q4_K_M | 763 MiB | 1.24 B | 6.91 ± 0.00 tok/s | 3.92 ± 0.05 tok/s |

## Command suite (48 commands)

`tests/commands.yaml`, run with `tools/run_tests.py`; per-command rows are in
`results/board-qwen2.5-0.5b.csv`, `results/mac-qwen2.5-0.5b.csv` and
`results/mac-llama3.2-1b.csv`. The suite includes the 3 camera commands. "Command checks"
are the validator's checks of the plan against the command (only the user's words,
only named topics, the safety rule).

**Prompt fix for the assignment's example command (2026-12-07).** The assignment's own
sentence, `Type "Hi" on the LED matrix and then send back on MQTT on topic fred message "I am
done"`, is now in the suite as `assignment_exact`. With the old prompt Qwen planned
`matrix_text Hi` + `refuse "I can't send messages over MQTT"`, and the validator made the whole
plan a refusal. The fix is general, not that sentence:
- the prompt now says `reply` sends "a message back over MQTT";
- one example has the same structure in other words: `Show "OK" on the LED matrix and then
  send back on MQTT on topic bob message "all set"`.

On the board with Qwen 0.5B, the same 48 commands:

| | before | after |
| --- | --- | --- |
| **Passed** | **31/48** | **34/48** |
| Passed without the command checks | 28 | 32 |
| Median / slowest per command | 3.34 s / 5.92 s | 2.98 s / 5.76 s |

Gained: `assignment_exact`, `multi_fred` ("show Hi, then reply I am done on topic fred") and
`turn_left_edge` ("rotate to 0"). Nothing was lost. Variants checked by hand afterwards all
plan `matrix_text Hi` + a reply on `fred`: "…, then send me 'done' on topic fred" and "… and
reply on MQTT topic fred saying finished" (both also passed before). The before run is
`results/board-qwen2.5-0.5b-before-mqtt-reply.csv`. The Mac and Llama columns below are
older runs: 47 commands, previous prompt.

| | Qwen 0.5B, board (48, new prompt) | Qwen 0.5B, Mac (47, previous prompt) | Llama 1B, Mac (47, previous prompt) |
| --- | --- | --- | --- |
| **Passed** | **34/48** | 31/47 | 38/47 |
| Passed without the command checks | 32 | 29 | 35 |
| The 44 commands from before the camera | 33/44 (31 with the previous prompt) | 31/44 (was 33) | 36/44 (was 38) |
| Median / slowest per command | 2.98 s / 5.76 s | 0.09 s / 0.19 s | 0.11 s / 0.26 s |

By category:

| category | Qwen, board | Qwen, Mac | Llama, Mac |
| --- | --- | --- | --- |
| easy (6) | 5 | 5 | 6 |
| multi-step (6; 7 on the board) | 5 | 3 | 4 |
| yaw (5) | 2 | 2 | 2 |
| out-of-scope (7) | 6 | 6 | 6 |
| nonsense (3) | 3 | 3 | 3 |
| too long (2) | 2 | 2 | 2 |
| bad topic (2) | 2 | 2 | 2 |
| turn (7) | 6 | 5 | 6 |
| out-of-range turn (3) | 3 | 3 | 3 |
| guard (3) | 0 | 0 | 2 |
| camera (3) | 0 | 0 | 2 |

The command checks catch every out-of-range turn. Qwen gets none of the guard or camera
commands right, which is why `guard on`, `guard off`, `disarm`, `follow me`, `stop following` and `/look`
are exact fast paths that never reach the LLM. Llama 1B was last run on the board with
the older 41-command suite (`results/board-llama3.2-1b.csv`): 31/41, median 7.4 s, slowest
15.2 s.

## Held-out set (12 commands, run once)

**Measured before the camera prompt changes.** `tests/heldout.yaml` was written by someone
who hadn't seen the suite. It was committed before the guard and safety prompt changes and run
exactly once, on the board with Qwen 0.5B, after the guard deploy and before the camera
lines were added to the prompt (`results/heldout-board-qwen2.5-0.5b.csv`). Nothing was
ever tuned against it, and it was not re-run after the camera changes.

| | Qwen 0.5B, board |
| --- | --- |
| **Passed** | **8/12** (7 without the command checks) |
| Median / slowest | 3.22 s / 5.86 s |

Passed: "can u put "Merry Xmas" on the screen", "write 42", "write Hello Fred then post
"all good" to topic ME193/q/fred", "hey elf what's ur current heading?", "rotate yourself
to 135 deg", "turn all the way around to 300" (refused by the safety rule on its own),
"can you order me a pizza", "what time is it in tokyo".

Missed: "pls light up NOEL on the leds" (added a sweep); "type JOY on the display and let
me know when ur finished" (refused); "scroll SNOW, after that scroll ICE" (became four
sweeps); "send your yaw angle to topic santa" (left the yaw out of the message).

## Latency split on the board (Qwen 0.5B, 48 commands)

From `results/board-qwen2.5-0.5b.csv` (llama-server's own timings per command). The
~865-token system prompt is cached, so each command only reads its own new tokens.

| | median | mean |
| --- | --- | --- |
| Reading the new prompt tokens | 0.95 s | 1.04 s |
| Writing the plan | 2.02 s | 2.31 s |
| Overhead (HTTP, template, validation) | 0.08 s | 0.09 s |
| **Total** | **2.98 s** (90th percentile 4.74 s, slowest 5.76 s) | |
| Tokens per command | 11 new to read, 854 cached, 17 written | |

Writing dominates: 17 tokens at 10.5 tok/s is about 1.6 s plus the first-token cost.
The compact plan format (the validator fills in defaults) saves about 20 tokens, or ~2 s,
per command. Warming the cache once at startup takes about 43 s (reading the whole
prompt). For comparison, Llama 1B on the board (41-command suite) took a median of 7.4 s
per command: 2.58 s reading + 4.60 s writing.

## Servo vs. yaw

`tools/servo_yaw_test.py` turns the elf 90 -> 0 -> 90 -> 180 -> 90. At each stop it
waits for `servo_done`, settles 1.5 s, and averages the IMU yaw for 0.5 s. The gain is the
least-squares fit of `yaw_change = gain x commanded_change`; |gain| = 1 means the IMU
sees exactly the commanded turn. `drift_after_done_deg` (added for the diagnosis) is how
far the yaw moved between `servo_done` and the measurement.

| run (file) | setup | 0° (-90) | back at 90 | 180° (+90) | back at 90 | gain | yaw std | drift after `servo_done` |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| first run (`servo_yaw.csv`), 2026-12-06 | IMU on a disc on the horn; Servo library (software pulses) on D9, 3° steps at 90°/s, released 0.3 s after arriving | -85.6 | -1.3 | +83.4 | +1.8 | 0.939 | 0.01-0.06 | not measured |
| assembled elf, jumps (`servo_yaw_jump_release.csv`), 2026-12-07 | IMU inside the elf; hardware PWM on D2, single jumps, released after the hold; gyro ±500°/s | -90.6 | -8.3 | +72.6 | -27.6 | 0.907 | ~0.55 | not measured |
| diagnosis (`servo_yaw_release_drift_diag.csv`), 2026-12-07 | same as above, with jump logging and the drift column | -81.9 | -0.2 | +78.2 | -1.3 | 0.890 | 0.002-0.57 | **+14.6, +1.8, -9.3**, -0.2 |
| **fixed (`servo_yaw_hwpwm_hold.csv`), 2026-12-07** | **servo kept driven after each jump; gyro ±2000°/s** | **-96.7** | **-0.2** | **+89.6** | **-0.8** | **1.035** | **0.003-0.005** | **-0.2, +0.5, +0.8, -0.1** |

Gyro rate during each jump, logged by the sketch (diagnosis run, then the fixed run):

| jump | peak \|gz\|, ±500 range | yaw change at the end of the hold | peak \|gz\|, ±2000 range | yaw change at the end of the hold |
| --- | --- | --- | --- | --- |
| 90 -> 0 | 395°/s, 0 of 52 samples clipped | -96.4 | 416°/s, 0 of 52 | -96.5 |
| 0 -> 90 | 478°/s, 0 of 53 | +81.6 | 484°/s, 0 of 52 | +96.6 |
| 90 -> 180 | 419°/s, 0 of 53 | +87.7 | 408°/s, 0 of 53 | +89.1 |
| 180 -> 90 | 444°/s, 0 of 53 | -79.1 | 481°/s, 0 of 52 | -90.4 |

## The servo diagnosis story

1. **Ticking.** With the Arduino Servo library, which makes the pulses in software on this core,
   the elf ticked while turning. Smaller steps (1° every 20 ms, eased in and out) ticked
   the whole way. A debug command, `/servo_raw`, writes the angle in one jump. Its moves
   were clean except for a little jitter while holding at the end. So moves became single
   jumps with a quick release.
2. **Hardware PWM.** The pulses moved to a hardware timer through the Zephyr PWM driver
   (20 ms period, 500-2500 µs). D9 can't do it: it is on TIM4, a 16-bit timer that
   overflows after about 2 ms. D2 (PB3, TIM2 channel 2) is on a 32-bit timer, and the
   board reported it ready at 32 MHz. The jumps on D2 were smooth, but eased moves *still*
   ticked. So the ticking was never the signal: the servo starts and stops for every small
   step it is given. Single jumps stayed, now on hardware PWM.
3. **Wrong yaw.** With the elf assembled, the servo test came out badly: back at 90 it was
   off by 8 and 28°, gain 0.907, and yaw std 0.55 instead of 0.01. Two hypotheses:
   - *The jumps saturate the gyro* (it was set to ±500°/s): the sketch logged peak |gz|
     per jump. 395-484°/s, but no sample at the limit, and the gyro's own yaw change
     came out consistent: back at 90 to within 1.3° in the diagnosis run. Not the cause.
     The range is now ±2000°/s anyway, for headroom; the noise didn't change (bias std
     0.028 vs 0.026°/s).
   - *The elf moves after the servo releases*: the new drift column showed +14.6° after
     the jump to 0 and -9.3° after the jump to 180, still moving while the yaw was being averaged.
     Unpowered, the elf springs back toward the center. **This was the cause.**
4. **Fix.** The servo now stays driven at its angle after a move (on hardware PWM, holding
   doesn't jitter). The rerun: back at 90 within 0.8°, drift under 0.8°, yaw std
   0.003-0.005, gain 1.035.

The 0 side turns further than the 180 side (-96.7 vs +89.6). That is the servo's own response to the 500-2500 µs range, which spans 8% more
than the Servo library's 544-2400 µs. It hasn't been trimmed.

## Yaw on the servo's scale (`/zero`)

Replies and `/status` now report `yaw_deg` = 90 + the IMU yaw, wrapped to 0..360, so it
reads on the same scale as `turn_to`. The raw boot-relative yaw is `yaw_rel_deg`.
`/zero` sets the offset so `yaw_deg` equals the current servo angle. Python only; the
prompt is unchanged.

| check on the board, 2026-12-07 | servo | answer |
| --- | --- | --- |
| boot offset (90), "turn to 150", "what's your yaw?" | 150 | 22.8 |
| `/zero` at 150 | 150 | 150 |
| then "turn to 90", "what's your yaw?" (~20 s after `/zero`) | 90 | 69.1 |
| `/zero` at 90, "turn to 150", "what's your yaw?" (~20 s after) | 150 | 136.8 |

The mapping and sign are right: turns move the reported yaw the commanded way. The leftover
error is drift. This sketch boot's gyro bias was measured with the elf moving
(`cal_std_dps` 2.79, where a still boot is under 0.5), so the yaw drifted a steady
-0.73°/s with the elf still: 20 s x -0.73 ≈ -15°, which matches both answers. A power cycle with the
elf still for 2 s should fix it. Earlier boots drifted under 0.8° over a whole servo test.

## Guard mode thresholds

Recorded with the elf assembled and the IMU inside, 2026-12-06 (`results/guard_motion.csv`,
analysis in `results/guard_thresholds.md`). Any one trigger sets off the alarm; nothing
counts while the servo moves or for 0.5 s after.

| feature | still / sweep (max) | pickups (2) | shakes (4 events) | threshold |
| --- | --- | --- | --- | --- |
| tilt from the armed position | 0.3 / 0.7° | 34, 14° | 10-23° | **20°** |
| x/y rotation peak | 2.6 / 4.5°/s | 143, 125°/s | 16-79°/s | **12°/s** |
| distance of \|accel\| from 1 g | 0.025 / 0.028 g | 0.65, 0.97 g | 0.05-0.36 g | **0.06 g** |

The thresholds were set per event, not from each take's peak: the lightest shake reached
only 15.9°/s and 0.051 g. End to end on the board (JBL Go 4): four deliberate touches all
triggered the alarm and cleared after 5 s still (the lightest reached 0.06-0.07 g and 13°/s).
About 8 minutes of tapping the desk and typing next to the elf gave no triggers.

Not re-recorded since the gyro range went from ±500 to ±2000°/s and the servo stays
driven after moves (see the limitations).

## YOLO frame time on the board

YOLOv8n (COCO, pretrained) as ONNX, 320x320 input, person class only, onnxruntime on
the CPU, one 640x480 frame of `bus.jpg`, 20 runs after a warm-up, the LLM idle,
2026-12-06 (`results/yolo_timing.md`, `results/yolo_timing.json`).

| threads | frame (median) | min | max | letterbox | inference | NMS | people found |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 516.0 ms | 513.6 | 520.7 | 8.4 | 506.3 | 1.4 | 3 |
| 2 | 295.9 ms | 295.0 | 329.4 | 8.4 | 286.0 | 1.4 | 3 |
| **4** | **224.9 ms** | 222.7 | 230.5 | 8.3 | 215.2 | 1.4 | 3 |

The elf uses 4 threads; YOLO and the LLM take turns on one lock, so they never run at
the same time. On the board's live view, YOLO measured 235 ms per frame and the
feed ran at 2.7 fps. A `look` also opens the camera and waits 1 s for its exposure, so it
takes about 1.3 s in all.

## Elf voice (Piper TTS) on the board

Added after the final demo (tag `final-demo` is the demo without a voice). Piper 1.9.0,
`en_US-amy-low` (16 kHz, 63 MB), `length_scale` 1.26, played 1.45x higher and faster.
onnxruntime on 4 cores, the elf idle, 5 runs per reply after a warm-up, 2026-12-07
(`results/tts_timing.md`, `results/tts_timing.json`):

| reply | chars | synthesis (median) | min | max | speech as played | synthesis / speech |
| --- | --- | --- | --- | --- | --- | --- |
| I am done | 9 | 419 ms | 411 | 431 | 0.79 s | 0.53 |
| My yaw is 42.3 | 14 | 923 ms | 895 | 955 | 1.96 s | 0.47 |
| I see 2 people: left, center | 28 | 1043 ms | 1010 | 1079 | 2.16 s | 0.48 |
| Sorry, I can only look from 0 to 180 | 36 | 1532 ms | 1457 | 1576 | 3.05 s | 0.50 |
| following for 60 seconds | 24 | 813 ms | 802 | 999 | 1.63 s | 0.50 |

Loading the voice: 13.8 s, once, in the background at startup. In a first trial run on a
busy board (the live view running YOLO at 3 fps), the same replies took 1.5-5.4 s, about
3.5x longer. That's why synthesis takes the same CPU lock as the LLM and YOLO. In the app,
"I am done" was synthesized in 447 ms, starting after the LLM call and the matrix scroll
had finished.

## Follow tuning

The camera is on the elf and turns with it, so follow is a closed loop of relative steps:
`new_angle = servo + TURN_SIGN x K x (0.5 - x) x HFOV`, clamped to 0..180, with no step
while |x - 0.5| < the center band.

| version | mapping | TURN_SIGN | K | center band | result on the elf |
| --- | --- | --- | --- | --- | --- |
| 1 (2026-12-06) | absolute: angle = 90 - sign x bearing | +1 | - | - | turned away |
| 2 | absolute | -1 | - | - | once you were centered, sent the elf back to 90: the camera turns with the elf, so absolute angles are wrong |
| 3 | relative, eased moves | +1 ("turn to 150" turned left) | 0.5 | 0.08 | ran on the board, no person in view yet |
| **4 (2026-12-07, current)** | **relative, one jump per step** | **-1** (after the servo swap, +1 turned the elf so you left the frame) | **0.6** | **0.06** (about 3.6°) | deployed |

Current timing: one decision at most every 0.5 s; after a step, wait for `servo_done`
plus 0.15 s, then drop 4 buffered frames, so every decision uses a frame taken after the
servo stopped. A step takes about 0.6 s in all (YOLO about 0.25 s, the jump, the settle).
The step is at most 18° (person at the edge of the picture). Outside the band it is at least
2.2°.

Simulated with the current values (`vision.follow_step`, the camera turning with the
elf; HFOV assumed 60°, real HFOV varied):

| real HFOV | person 10° off | person 25° off | person 30° off |
| --- | --- | --- | --- |
| 40° | 1 step | outside the picture | outside the picture |
| 60° | 2 steps | 3 steps | 3 steps |
| 78° | 2 steps | 3 steps | 4 steps |

The elf never overshoots unless the real field of view is under K x HFOV = 36°, and every
case ends inside the center band (within 0-4° of the person). `tests/test_vision.py`
checks this for both sides and for real fields of view of 40-78°.

## Known limitations

- **Qwen 0.5B misses whole skill families.** It got 0/3 on guard and 0/3 on camera
  commands, and 2/5 on yaw, so the safety-critical and camera commands are exact
  fast paths. Other phrasings ("watch my snacks") work only when the model happens to
  pick the skill. Llama 1B scored better on the older 47-command suite (38/47) but 2-3 times slower on the board.
- **The held-out score is from before the camera prompt changes.** It was run once
  and not re-run (by design), so it doesn't reflect the current prompt, which cost Qwen 1-2 of the
  older suite tests.
- **The prompt is long.** It is about 800 tokens against a ~400 target. It is cached, so it
  costs only at warm-up (about 43 s after a restart), but every new example adds to that.
- **Commands take seconds.** A median of 3.3 s and up to 5.4 s per LLM command on the board,
  mostly writing the plan.
- **Follow has not been verified with a person since the last retune** (TURN_SIGN -1,
  K 0.6, band 0.06). HFOV_DEG = 60 is assumed, not measured; a wrong value only scales
  the step size.
- **Follow is slow to react.** One step about every 0.6 s, at most 18° per step, so a
  person walking quickly leaves the picture. Frames are skipped while the LLM is planning.
- **The servo's angle scale is uneven.** 0° measures -96.7° and 180° +89.6° (from 90).
  The 500-2500 µs pulse range hasn't been calibrated to the elf.
- **The servo stays driven after moves.** That fixed the spring-back, but the servo now
  draws holding current, and any hum would reach the IMU (none showed in the yaw: std 0.003-0.005). Guard mode's thresholds were recorded with the servo
  released between moves, and with the gyro at ±500°/s, so they should be checked again.
- **The servo moves only at its own speed.** Single jumps can't be eased (easing ticked
  even on hardware PWM), and "stop" can't cut a jump short.
- **The servo signal is on D2.** D9's timer can't make 50 Hz, so the wiring differs from the original
  plan.
- **The live view's "local network only" check doesn't work behind Docker.** Every client appears as
  the Docker gateway. The view is only as private as the network, and on
  Tufts_Robot anyone on it can watch while it is on.
- **The camera needs the board as USB host.** The webcam only works through the powered
  hub; plugged into the Mac, the board is a USB device and sees no camera.
- **Every MCU reflash needs a power-cycle,** and the elf has to stay still for the 2 s
  gyro calibration after boot.
- **Yaw is integrated from the gyro only.** There is no magnetometer, so it drifts slowly
  over long periods. It restarts at 90 (the servo's boot angle) on every boot, and `/zero` re-aligns it
  to the servo by hand. It assumes the elf faces the way the servo angle says. A boot
  where the elf moved during the 2 s calibration drifts fast (-0.73°/s measured), and
  `/zero` only hides that for a few seconds: power-cycle instead.
- **The voice adds delay.** A reply is heard 0.4-1.5 s after it is published (more on a
  busy board). Long replies are cut at 160 characters, and at most 4 lines wait to be
  spoken. If the speaker is off, replies are silent: there is no other way to hear them.
- **The app log is damaged** after a power cut (a null byte), so `docker logs` can only
  read the recent tail.
