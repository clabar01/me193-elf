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
board/deploy_board.sh --python              # Python change only: ~20 s, no sketch reflash
```

The full deploy recompiles and reflashes the sketch (a few minutes, then power-cycle the
board). `--python` copies only `board/python/` and restarts the app's container, and
the sketch keeps running. It needs the full deploy when the sketch, `app.yaml` or
`requirements.txt` changed.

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
  - `sweep()` looks around: jumps to 0, then 180 (a short pause at each), then back to 90.
  - `guard(mode)` turns guard mode `on` or `off` (below).
  - `look()` counts the people the webcam sees and says where they are (below).
  - `follow(mode)` turns the elf toward the nearest person, once a second, for 60 s.
  - `reply(topic, text, include)` publishes; `include: ["yaw"]` appends the yaw (the
    validator puts a `get_yaw` before it if the model left that out), and every reply
    after a `look` gets `"people"` ("I see 2 people: left, center"), which the model
    never has to write.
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
  guard mode, and `disarm` or `guard off` turns it off at once; `follow me` and
  `stop following` start and end follow mode; `/look` runs one look; `/snapshot` saves
  a debug picture on the board (below); `/zero` re-aligns the reported yaw to the
  servo's angle (below); `/servo_test`
  runs the servo vs. yaw test below; `/servo_raw <angle>` jumps the servo there in one
  write (no easing or steps), to tell ticking from the stepping apart from the signal; `/record` and `/sweep` are for recording guard data.
- **Topic `plan`:** every LLM command publishes `{"command", "raw", "plan", "timing"}`.
  `timing` splits the time into `prompt_ms` (reading the prompt), `predict_ms`
  (writing the plan) and `overhead_ms`, with token counts. The app log has the same split.

### The servo

A micro servo turns the elf: signal on D9, power on 5V, ground on GND (the MPU-6050
stays on the header I2C pins). The sketch drives it with the `Servo` library:

- **Centered at boot:** it goes to 90° before the gyro calibration (so the move can't
  spoil the bias), which is also the position to attach the horn in. Its starting
  position is unknown, so it creeps there with short bursts of pulses instead of jumping.
- **Hardware PWM on D2 (the servo signal wire goes on D2, not D9):** the pulses come
  from the STM32's timer through the Zephyr PWM driver, not the Servo library: a 20 ms
  (50 Hz) period with the pulse width set directly, 500-2500 µs for 0-180°. The
  board's devicetree lists the hardware PWM pins (`pwm-pin-gpios` / `pwms` in the UNO Q
  overlay). D9 is TIM4, a 16-bit timer with prescaler 4 (32 MHz), which overflows
  after about 2 ms, so it can't make a 20 ms period. D2 is PB3 = TIM2 channel 2, and
  TIM2 is 32-bit. D20/D21 are on TIM2 too, but they are the IMU's SDA/SCL. At boot
  the sketch reports `servo: hardware PWM D2 TIM2_CH2 ready, 32000000 cycles/s ...,
  pwm_set ok` (also 10 s later and on every `/servo_raw`).
- **Every move is one jump:** `turn_to`, sweep and follow steps write the target once,
  and the servo gets there at its own speed. The sketch holds it 0.15 s + 0.25 s per
  60° of travel (0.9 s for 180°), then reports `servo_done`, and keeps driving it at
  that angle (released, the elf sprang back 10-15°; see the servo test below).
  Plans wait for that, and follow takes its next frame after it.
- **Why jumps, tested on the elf:** with the Servo library (software pulses, D9), eased
  1° steps jittered the whole way, and a `/servo_raw` jump was clean except for a
  little jitter while holding. With hardware PWM on D2 (jitter-free pulses), the jump
  was smooth, but eased moves still ticked the whole way. So the ticking isn't the signal:
  it's the servo starting and stopping for each small step (a slightly new target every
  20 ms). Easing can't be smooth with this servo, so single jumps on hardware PWM it
  is. The software-pulse jump version, on D9, is git tag `servo-jump`.
- **Sweep:** 0, pause 0.5 s, 180, pause 0.5 s, back to 90.
- **Boot:** where the servo starts is unknown, so it still creeps to 90 gently, with
  short bursts of pulses, before the gyro bias is measured.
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

With the elf assembled and single jumps that released the servo after each move,
the run was much worse (2026-12-07, `results/servo_yaw_jump_release.csv`): -90 measured -90.55 and +90 measured +72.6, back at
90 it was -8.3° and -27.6° off, gain 0.907, and the yaw std was ~0.55 instead of ~0.01.
Two causes were checked, with jump logging added to the sketch (each jump logs
`servo: jump 90->0, peak |gz| ..., N of M samples clipped, yaw change ...`) and a
`drift_after_done_deg` column in the test:

- **Gyro saturation: not the cause.** Jumps peaked at 395-484°/s at ±500°/s full scale,
  with no sample at the limit. The range is now ±2000°/s for headroom; the peaks were
  the same, and the bias noise didn't change (std 0.028 vs 0.026°/s).
- **The elf moving after the release: the cause.** Right after `servo_done` the yaw kept
  moving by +14.6° (after the jump to 0) and -9.3° (after the jump to 180, still moving
  while averaging): unpowered, the elf springs back toward the center. The servo is now
  kept driven at its angle after a move. On hardware PWM, holding doesn't jitter.

After the fix (`results/servo_yaw_hwpwm_hold.csv`): 0° measured -96.7° and 180° measured
+89.6°, back at 90 within 0.8°, drift after `servo_done` under 0.8°, yaw std 0.003-0.005,
gain 1.035. The 0 side turns further than the 180 side. That's the servo itself with the
500-2500 µs pulse range, which spans 8% more than the Servo library's 544-2400 µs.

### Yaw on the servo's scale, and `/zero`

The reported yaw uses the same scale as `turn_to`. The elf boots facing forward with
the servo at 90, so `yaw_deg` = 90 + the IMU yaw, wrapped to 0..360
(`board/python/heading.py`). "turn to 150" then "what's your yaw?" answers about 150.
The IMU yaw is CCW positive looking down, and a bigger servo angle turns the elf CCW,
so the signs agree.

- **`/status`:** `yaw_deg` (0..360, servo scale), `yaw_rel_deg` (-180..180, the raw IMU
  yaw from boot, which was `yaw_deg` before), `yaw_offset_deg` (90, or what `/zero` set)
  and `yaw_total_deg` (unwrapped IMU yaw from boot, unchanged).
- **`/zero`** (exact, no LLM, queued after any running plan so the servo has stopped)
  sets the offset so `yaw_deg` equals the servo's current angle. Use it after moving the
  elf by hand or setting it up again, with it facing the way the servo angle says. It
  replies `zeroed: yaw 90 deg (IMU 140.5 deg from boot)`, or `Can't zero: no IMU yaw
  right now`. The offset isn't saved: an app restart goes back to 90 + IMU yaw. That is
  right as long as the elf wasn't moved by hand since the sketch booted, because the
  sketch, not the app, keeps the IMU yaw.
- **On the board (2026-12-07):** `/zero` at servo 90, then "turn to 150" and "what's your
  yaw?" about 20 s later answered **136.8**. A run with the boot offset gave 22.8. The
  rest is drift. This sketch boot's gyro bias was measured while the elf moved
  (`cal_std_dps` 2.79, where a still boot is under 0.5), so the yaw drifted about -0.73°/s
  with the elf still (-0.73 x 20 s ≈ -15°). After a power cycle with the elf still for
  the first 2 s, the drift should drop back to well under a degree per minute. Then
  `/zero` keeps the answer close to the commanded angle.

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

### Camera: look and follow

The webcam is mounted on the elf and turns with it (so follow uses relative steps). It is on
the board's USB-C through a powered hub, so the board has to be the USB host: the
hub plugs into the board, and the hub's power supply powers the board. When the board
is plugged into the Mac instead, it is a USB *device* and sees no webcam (`lsusb` is
empty and `/sys/class/typec/port0/data_role` says `host [device]`).
`board/python/vision.py` does all of it, on the board:

- **Camera:** opened like the finger lock's `board_camera.py`: OpenCV on V4L2, YUYV,
  640x480, auto exposure given 1 s to settle. Unlike the lock, the exposure isn't
  locked, because a pretrained detector doesn't need to match training images. The board's own
  `/dev/video0` and `video1` are its video encoder and decoder, so the first other capture
  device that gives a frame is used (`ELF_CAMERA=/dev/videoN` forces one).
- **Model:** the pretrained COCO YOLOv8n that the minifig project started from,
  exported to ONNX at 320x320 by `tools/export_yolo.py`, run with `onnxruntime` on the
  CPU. Only the person class is kept, at a score of 0.40 or more. The letterbox and NMS
  are in numpy (the board's OpenCV has no `dnn` module), so the board needs no
  Ultralytics or torch. The checks on the Mac (`bus.jpg`, `zidane.jpg`) find the same
  people at the same places as Ultralytics. The `.onnx` file isn't in git (`models/`
  is ignored like the LLM models). `deploy_board.sh` copies it.
- **Frames stay on the board or your network:** a frame exists only in memory until it has
  been through YOLO, except for `/snapshot` (a JPEG on the board) and the live view
  below (served on the local network while it is on). Over MQTT, only the counts and boxes are published, to `ME193/q/ceci/look`:
  `{"count", "people": [{"x", "y", "w", "h", "conf", "where"}], "summary", "device", "timing"}`,
  with x and y from 0 to 1.
- **`look()`:** one frame. Each person is `left`, `center` or `right` by thirds of the
  picture, from the camera's view. That is the elf's own left and right when it faces the room at 90.
  The reply is "I see 2 people: left, center", "I see no people", or "I see nothing: my
  camera isn't working (...)".
- **`follow(on)`:** the camera is on the elf and turns with it, so a person's x in the
  picture is relative to where the elf faces now. Follow is therefore a closed loop
  of small relative steps. Up to twice a second it takes a frame, picks the biggest
  person box (probably the nearest person), and turns to
  `servo + TURN_SIGN * K * (0.5 - x) * HFOV`, clamped to 0..180. K is 0.6, so each step
  goes a bit over half way. It can't overshoot unless the camera's real field of view
  is under 36° (webcams are about 55-78°); the next frame corrects the rest.
  It doesn't move while the person is within 0.06 of the center (about 3.6°), so the
  goal is to keep you on the camera's center line. Each step is one servo jump. After
  it, follow waits for `servo_done` (sent once the jump's hold is over), plus 0.15 s,
  and throws away the buffered frames, so the next decision uses a frame taken
  after the servo stopped. A step takes about 0.6 s in all, so someone 25° off center
  is centered in about 3 steps.
  `TURN_SIGN = -1` was set on the real elf after the servo swap: with +1, a person
  on the left of the picture made the elf turn so they left the frame, so a person on
  the left (x < 0.5) now decreases the angle. (+1 had matched "turn to 150 turns left"
  with the earlier servo.) `HFOV_DEG` is 60, a typical webcam, until it is measured;
  it only sets the step size. The first version mapped x to an absolute angle
  (`90 + bearing`) as if the camera were fixed on the base, so once the elf faced you,
  you were centered and it turned back to 90.
- **When follow ends:** after 60 s, on `stop following`, `follow(off)`, `stop`, or a
  camera error. A reply says why ("stopped following (60 s are up)"). Saying `follow me`
  again restarts the 60 s.
- **Guard stays off while following:** starting to follow turns guard off (a `disarmed`
  alert), and `guard on` is refused until following ends. Frames are skipped while a
  plan runs.
- **YOLO never runs while the LLM generates:** the LLM call and a YOLO frame take turns
  on one lock. A command waits at most one frame (~0.2 s), and follow skips frames while
  the LLM is planning.
- **Live view (`/view on`, `/view off`):** a web page on the board at
  `http://airfour.local:7000/` (the reply gives the board's IP address too) with the camera
  feed at about 3 fps. The person boxes, x, the target, the no-step band and the servo
  angle are drawn on it. While following, it shows follow's own frames with its decision
  ("follow: x=0.31 step +5.7 -> 96, turning"). It is the finger lock's approach (an MJPEG
  `/stream` in an `<img>`) on a standard-library server (`board/python/view.py`) that runs
  only between `/view on` and `/view off`. While it's off, nothing answers on port 7000.
  YOLO for the view also waits for the LLM. **Local network only:** the board's
  address is private, behind the router, and the view is off unless you turn it on. The
  app also refuses non-private addresses, but Docker's port proxy makes every visitor
  appear as the Docker gateway (172.28.0.1), so that check can't tell clients apart.
  Anyone on the same Wi-Fi can watch while the view is on; on Tufts_Robot, that is
  the whole network. `app.yaml` publishes port 7000.
- **Debugging follow:** `/snapshot` takes one frame and saves it as a JPEG on the board
  only, in `~/ArduinoApps/me193_elf/snapshots/` (`latest.jpg`, plus the last 20 by
  time). The JPEG shows each person's box and x, the step follow would take and the angle (the
  biggest box is marked TARGET), the center line and the no-step band, and the
  current servo angle. Only text goes over MQTT. To copy it to the Mac, run
  `scp arduino@airfour.local:ArduinoApps/me193_elf/snapshots/latest.jpg ~/Desktop/`.
  Every follow step is also logged on the board, for example "follow: person x=0.310
  (biggest of 1), off center +0.190 -> step +5.7 deg: 90 -> 96, turning". To read the log, run
  `ssh arduino@airfour.local docker logs --tail 80 me193_elf-main-1`.
- **Qwen doesn't pick the camera skills:** it got 0 of the 3 camera tests on the Mac (Llama
  got 2), even with one `look` example and several wordings tried. So `follow me`,
  `stop following` and `/look` are exact fast paths, like the guard words.

**One YOLO frame on the board** (`tools/yolo_timing.py`, `results/yolo_timing.md`,
640x480 frame of Ultralytics' `bus.jpg`, 20 runs, the LLM idle):

| threads | frame (median) | min | max | letterbox | inference | NMS | people found |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 516.0 ms | 513.6 | 520.7 | 8.4 | 506.3 | 1.4 | 3 |
| 2 | 295.9 ms | 295.0 | 329.4 | 8.4 | 286.0 | 1.4 | 3 |
| 4 | 224.9 ms | 222.7 | 230.5 | 8.3 | 215.2 | 1.4 | 3 |

So follow uses all 4 cores, which is safe because the LLM never runs at the same time. A frame
then takes about a quarter of a second of each follow step (about 0.6 s with the jump and settle).
A `look` also opens the camera and waits 1 s for its exposure, so it takes about
1.3 s in total. Follow keeps the camera open.

### Voice

Every MQTT reply the elf sends is also spoken on the JBL, fully offline. That covers plan
replies and refusals, and the fast paths' replies ("disarmed", "following for 60 s",
"stopped"). The MQTT replies and the matrix are unchanged. `board/python/voice.py`:

- **Piper TTS** (`piper-tts` 1.9.0 in the app's venv, from `requirements.txt`, with its own
  espeak-ng phonemizer data) and the small `en_US-amy-low` voice (16 kHz, 63 MB, in
  `board/python/models/piper/`, not in git; download `en_US-amy-low.onnx` and
  `.onnx.json` from huggingface.co/rhasspy/piper-voices, `en/en_US/amy/low`).
  `deploy_board.sh` copies it when the board's copy is missing or a different size.
- **Elf voice:** Piper speaks slower (`length_scale` 1.26), and the WAV is labelled 1.45x
  its real sample rate, so PipeWire's resampler plays it 1.45x higher and faster: +6.4
  semitones at 1.15x the normal speed. sox isn't in the App Lab container, and the
  container can't apt-install, so the pitch shift is done this way instead.
- **Same audio path as the guard alarm:** `pw-play` through the host's PipeWire to the
  Bluetooth speaker (`speaker.py`). With no speaker connected, nothing is synthesized.
- **Never at the same time as the LLM:** synthesis takes `cpu_turn`, the lock the LLM
  holds while generating and YOLO holds per frame. A reply is spoken after its plan's LLM
  call has finished, and the next command's LLM call waits for at most one sentence.
  Playback doesn't hold the lock. `stop` drops lines not yet spoken; at most 4 wait.
- Replies are tidied for speech: "60 s" becomes "60 seconds", "deg" becomes "degrees",
  and a URL becomes "the link in my reply".

**Synthesis time on the board** (`tools/tts_timing.py`, `results/tts_timing.md`, the elf
idle, 5 runs after a warm-up):

| reply | synthesis (median) | speech as played |
| --- | --- | --- |
| I am done | 419 ms | 0.79 s |
| My yaw is 42.3 | 923 ms | 1.96 s |
| I see 2 people: left, center | 1043 ms | 2.16 s |
| Sorry, I can only look from 0 to 180 | 1532 ms | 3.05 s |

So synthesis takes about half as long as the speech. A reply starts about 0.4-1.5 s after it is
published, on top of the ~3.3 s LLM command. Loading the voice takes ~14 s, once, in the
background at startup. The CPU matters: with the live view on (YOLO at 3 fps), the same
replies took about 3.5x as long (1.5-5.4 s). espeak-ng was the planned fallback if Piper
had been too slow; it wasn't needed (and isn't installed).

### Holiday extras: sing and the nice list

Two fast paths in `board/python/fun.py` and `main.py`. They never reach the LLM, and
neither the prompt nor the LLM test suite changed.

- **Matching:** a leading greeting is dropped first: "hey elfie", "hi", "hey elf", and
  what speech recognition makes of "Elfie" ("elfy", "elphie", "LV", ...). Case and
  punctuation are ignored.
  - Any message with the word "sing" gets the song.
  - Any message with "nice list", "naughty", "been nice" or "been good" gets the
    nice-list flow.
  - These are checked before the LLM, so an LLM command containing those words (e.g.
    "show sing") is caught by them.
- **Sing** (e.g. "sing", "hey elfie sing for me"):
  - The JBL plays the chorus of Jingle Bells as bell tones generated in code. The song is
    public domain (Pierpont, 1857) and no audio file is shipped.
  - At the same time, "JINGLE BELLS" scrolls on the matrix and the servo dances: 70° and
    110°, three times each way, then back to 90.
  - Then the elf voice sings "Jingle bells, jingle bells, jingle all the way!", and the line
    is also published to `reply`.
  - About 12 s in all. "stop" cuts off the sound, the dance and the scroll at once.
- **Nice list** (e.g. "Hey Elfie, am I on the nice list?", "elfy have I been good this year"):
  1. The elf asks "What's your name?", out loud and on `reply`.
  2. The next command within 30 s is taken as the name, never sent to the LLM.
     A greeting and "My name is …", "I'm …" or "it's …" are dropped first. A name must be letters and
     spaces only, at most 20 characters; otherwise the elf asks again.
  3. The elf says "Hmm, let me check!" at once. That line is synthesized while it waits
     for the name, so it plays about 0.2 s after the name arrives.
  4. "SEARCHING..." scrolls during a quick wiggle (90° → 75° → 105° → 90°, done after
     0.8 s). Meanwhile the verdict's voice is synthesized in the background (~1.5 s).
     The matrix clears and the verdict plays 3 s after the name: "Yes! <Name> is on this
     year's nice list!", or, if the guard alarm went off in the last 10 minutes, "Uh oh...
     someone touched me! <Name>, you're on the naughty list!".
  - Measured on the board, name to verdict over MQTT: 3.3 s (median of 3 runs; it was ~9 s
     with the full sweep and scroll). The 3 s floor is `NICE_MIN_S` in `main.py`; without
     it the verdict would come at ~1.7 s.
  - With no name in 30 s, it says "Okay, maybe next time!".
  - While it waits, "stop" and "disarm" still act as usual; "stop" also ends the wait.
  - The 10-minute memory only covers alarms since the app last started.

### Web control panel (`web/control.html`)

A single-file page for driving the elf from a browser or phone. It connects to
test.mosquitto.org with mqtt.js (from a CDN), sends commands to `ME193/q/ceci/cmd`, and
listens on `reply`, `status`, `plan`, `alert`, `look` (and `fred`, the topic in the assignment's example command).

- **Talk:** hold the big mic button and speak, then let go to send (or tap once, speak, and
  tap again). There's also a text box.
  - Words appear as they are recognized (still-changing words in gray) and are published
    when you let go.
  - Browsers end a recognition session on their own (after a pause, or with `no-speech`).
    While the button is still held, the panel starts a new one and keeps the words so far,
    up to 30 s.
  - A speech error shows the browser's own code (`no-speech`, `not-allowed`,
    `service-not-allowed`, `network`, `aborted`, ...) and what it means.
  - **On an iPhone (or iPad) the mic is tap to talk:** tap, speak, then tap again; it also
    stops by itself when you pause.
    - iOS Safari answered the hold mode with `aborted`, so this mode starts recognition
      straight from a click handler, runs one non-continuous session (interim words still
      show) and never restarts it.
    - An `aborted` caused by its own stop is ignored. The final text is shown, then sent.
    - Every tap makes a new recognizer; reusing one caught nothing the second time on
      iOS. The button stays disabled until the previous recognizer has ended, plus
      300 ms.
    - A recognizer that never ends is aborted and discarded after 4 s, and events from
      old recognizers are ignored.
    - A hint says to turn on Dictation and to use Safari itself rather than the Home
      Screen icon.
    - **The page reloads after every recognition.** iOS Safari's recognizer only worked
      once per page load, even with a new recognizer per tap. About 1 s after a
      recognition ends (once the command has reached the broker), the panel:
      1. saves the chat, status, plans and heard text to `sessionStorage`;
      2. reloads ("getting ready…");
      3. restores everything and reconnects.
      The next tap is then a fresh first tap. In this mode the MQTT session is
      persistent (the same client ID for the tab, `clean: false`), so the broker holds
      replies sent while the page is offline and delivers them afterwards. `?reload=0`
      turns the reload off.
    - **Known gap:** test.mosquitto.org doesn't deliver messages that were on their way to
      the page as it reloaded.
      - Measured with a fake elf replying every 100 ms: replies sent 0.9–1.1 s after a
        voice command were lost (2–3 of 15 per reload). A clean MQTT disconnect first
        lost 3–4, so the page just reloads.
      - The elf's real replies mostly miss that window: quick answers come in ~0.3 s,
        and plans, LLM replies and the nice-list verdict at 3 s or later.
      - A guard alert lost that way still shows: the red banner also comes on when the
        retained status says the alarm is going.
    - A small log under the mic (tap mode, or `?debug=1`) shows every recognition event
      of every tap, with ms since the tap: `start() called`, start, audiostart,
      speechstart, result (interim/final text), error (code), end, sent, reload. It is
      kept across reloads.
    - `?mic=tap` or `?mic=hold` in the URL forces either mode on any device.
  - If the browser has no speech recognition, the button is disabled and you type instead.
- **Quick commands:** Chris's test (the assignment's example command: "write Hi on the LED
  matrix and then send me 'I am done' on topic fred."), "what's your yaw?", "turn to 150",
  "turn to 90" (face forward), `/sweep`, `/look`, "follow me", `/status`, sing, "Nice list?",
  "guard on", disarm, and stop.
- **"🎄 Things you can ask me":** a collapsible card (open on a first visit, then it
  stays the way it was left, in localStorage) with example commands in groups: matrix,
  about me, turning, eyes, guard mode, holiday fun, things the elf refuses, stop. A tap
  puts the command in the text box to tweak; it never sends. A one-line note says the
  exact commands skip the LLM and always work.
- **Shows:** replies as chat bubbles; a status panel (state, yaw, servo angle, guard,
  naughty_count, whether the LLM is warm, and how old the status is); each plan's steps,
  JSON and read/write timing; a big red banner (with a Disarm button) when guard triggers.
  There's also a connection indicator.

**On a computer:** the mic only works on `localhost` or https, so serve the repo locally:

```
cd ~/me193-elf && python3 -m http.server
```

Then open http://localhost:8000/web/control.html. Over http the page uses
`ws://test.mosquitto.org:8080`.

**On a phone:** GitHub Pages serves it at
https://clabar01.github.io/me193-elf/web/control.html. Over https the page uses
`wss://test.mosquitto.org:8081`, because browsers block plain `ws://` from https pages.
In iPhone Safari, tap Share, then Add to Home Screen, and it opens full screen like an app
(`web/manifest.webmanifest` plus the icons in `web/`). Speech recognition can be missing in
a home-screen app on some iOS versions; the page then falls back to typing, and the same
URL in Safari itself still has the mic.

Add `?prefix=ME193/q/other` to the URL to use a different topic prefix (the tests used a
throwaway prefix so nothing reached the elf).

**Privacy:** speech recognition is done by the browser, and Safari and Chrome may send
your audio to Apple or Google to transcribe it. That's unlike the elf itself, which runs the
LLM, the camera and its voice fully offline. Only the recognized text goes over MQTT, and
like every command it goes through the public test broker, which anyone can read and
write. The panel adds no new exposure: it can only send what any MQTT client already can.

### Speed on the board

AirFour reads 16 tok/s and writes 10.4 tok/s with Qwen 0.5B (Llama 1B: 6.9 and 3.9), so:

- **Static prompt:** the system prompt plus 18 example turns is about 865 tokens with
  Qwen's template (801 before the MQTT reply example, 745 before the camera, 692 before guard mode). It never changes and the command comes last, so
  `cache_prompt` means each command reads only its own ~11 tokens. That's well over the
  ~400 target: the servo skills needed 5 more examples, and guard mode and the camera 1 each, and a 418-token version (before
  the servo) already scored worse and broke the assignment's example command on Llama. The extra length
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
python tests/test_vision.py                   # camera geometry (left/center/right, angles), offline
python tests/test_voice.py                    # voice: text tidying, CPU lock, pitch, stop, offline
python tests/test_fun.py                      # sing / nice-list matching and greetings, names, verdict, melody, stoppable playback
python tests/test_heading.py                  # yaw on the servo scale (90 + IMU yaw, 0..360) and /zero
llama-server -m models/qwen2.5-0.5b-instruct-q4_k_m.gguf --port 8081 -np 1 &
python tools/run_tests.py --label qwen2.5-0.5b --board-rates 16,10.4
python tools/run_tests.py --label llama3.2-1b  --board-rates 6.9,3.9   # after restarting with Llama

# on the board itself, through a tunnel to its llama-server:
ssh -f -N -L 18081:172.17.0.1:8081 $BOARD
python tools/run_tests.py --url http://127.0.0.1:18081 --label board-qwen2.5-0.5b
```

`tests/commands.yaml` has 48 commands with the plans they should produce (easy,
multi-step, yaw, out-of-scope, nonsense, too long, bad topic, turn, out-of-range turn, guard,
camera). `run_tests.py` writes
`results/<label>.csv` with pass/fail, why, the read/write time split and token counts,
plus a board-time estimate when you give `--board-rates`.

**Held-out set:** `tests/heldout.yaml` has 12 commands that Ceci wrote without looking at
the suite. It was committed before any later prompt change. Nothing is ever tuned
against it: it runs once, on the board with Qwen, and its score is reported separately.

### Results (48 commands, `results/*.csv`)

All the final results tables, the servo diagnosis and the known limitations are collected in
[`results/SUMMARY.md`](results/SUMMARY.md).

| | Qwen 0.5B, board (48, new prompt) | Qwen 0.5B, Mac (47, previous prompt) | Llama 1B, Mac (47, previous prompt) |
| --- | --- | --- | --- |
| Passed | 34/48 (31/48 before the MQTT reply fix) | 31/47 | 38/47 |
| Passed without the command checks | 32 | 29 | 35 |
| Turn (7) / out-of-range turns (3) / guard (3) / camera (3) | 6 / 3 / 0 / 0 | 5 / 3 / 0 / 0 | 6 / 3 / 2 / 2 |
| The 44 commands from before the camera | 33/44 (31 with the previous prompt) | 31/44 (was 33) | 36/44 (was 38) |
| Median per command | 3.0 s (read 0.9 + write 2.0) | 0.09 s | 0.11 s |
| Slowest command | 5.8 s | 0.19 s | 0.26 s |

The MQTT reply fix: with the old prompt Qwen refused the assignment's own sentence (`Type
"Hi" on the LED matrix and then send back on MQTT on topic fred message "I am done"`, now
test `assignment_exact`) as "I can't send messages over MQTT". The prompt now says `reply`
sends a message back over MQTT, and one example uses the same structure in other words.
That gained `assignment_exact`, `multi_fred` and `turn_left_edge` and lost nothing
(details in `results/SUMMARY.md`).

Per command the board reads a median of 11 new tokens (the other ~854 are cached) and
writes 17. The command checks (the safety rule among them) catch every out-of-range
turn. Qwen answers the guard and camera commands with a refusal (or, for "how many
people can you see?", a look with a stray `get_yaw`), which is why the guard words,
`follow me`, `stop following` and `/look` are exact fast paths. Adding the camera lines to
the prompt cost Qwen 1-2 of the older tests (sweeps where a yaw was asked for); 8 prompt
variants (wording, example position, no example) all scored 27-33 and none got a camera
test, so the simplest one stayed. `results/board-llama3.2-1b.csv` is the older
41-command run (31/41, median 7.4 s, slowest 15.2 s, warm-up ~100 s); Llama was not
re-run on the board.

### Held-out set (12 commands, run once)

`tests/heldout.yaml` holds 12 commands written by someone who hadn't seen the suite.
They were committed before the guard and safety prompt changes and run exactly once, on the
board with Qwen 0.5B, after the guard deploy (before the camera). Nothing was tuned against them.

| | Qwen 0.5B, board |
| --- | --- |
| Passed | **8/12** (7 without the command checks) |
| Median / slowest | 3.2 s / 5.9 s |

Misses: "pls light up NOEL on the leds" added a sweep; "type JOY on the display and let me
know when ur finished" was refused; "scroll SNOW, after that scroll ICE" became four sweeps;
"send your yaw angle to topic santa" left the yaw out of the message. All three refusal
commands passed (including "turn all the way around to 300", which the safety rule refuses
on its own), and so did both turns and the heading question.
