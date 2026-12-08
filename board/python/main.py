"""me193_elf (AirFour): MQTT commands -> local LLM plan -> LED matrix, yaw, replies.

MQTT: test.mosquitto.org over WebSockets (port 8080, unencrypted), a unique
client ID per run, topics under ME193/q/ceci:
    cmd     Mac -> elf   plain text commands
    reply   elf -> Mac   replies from the plan's reply/refuse steps, "stopped"
    plan    elf -> Mac   JSON for every LLM command: {"command", "raw", "plan",
                         "timing"} (raw = model output, plan = after validation,
                         timing = planner.ask_llm's info: prompt_ms (reading),
                         predict_ms (writing), overhead_ms, token counts)
    alert   elf -> Mac   guard mode, JSON: {"event": "armed" | "triggered" |
                         "cleared" | "disarmed", "reason", "naughty_count",
                         "audio", "ts" (Unix), "time" (ISO 8601 with time zone)}
    imu_record elf -> Mac  rows for tools/guard_record.py (see "/record")
    status  elf -> Mac   JSON (below). Retained heartbeat every HEARTBEAT_S, and
                         the answer to "/status". The Last Will is the plain
                         string "offline" (retained), also published on a clean stop.

Fast paths (answered at once, never sent to the LLM):
    exactly "/status"   -> publish the status JSON (not retained)
    "stop" (any case)   -> cancel the current plan and anything queued, clear the
                           matrix, stop the servo where it is, publish "stopped"
                           to reply. A plan still being thought about is thrown
                           away when the LLM answers.
    exactly "/servo_test" -> (queued like a command, no LLM) turn to 90, 0, 90,
                           180 and back to 90; at each stop wait SERVO_SETTLE_S,
                           average the yaw over SERVO_AVG_S and publish a JSON row
                           to servo_test: {"step", "commanded_deg", "commanded_change_deg",
                           "yaw_change_deg", "yaw_std_deg", "ts"} (changes are from
                           the first 90). tools/servo_yaw_test.py saves them as CSV.
    exactly "/zero"      -> (queued like /servo_test, no LLM) re-align the reported yaw to
                           the servo's current angle, for after the elf was moved or
                           set up: yaw_offset_deg = servo - IMU yaw, so yaw_deg = servo
                           now. Reply "zeroed: yaw <servo> deg (IMU <raw> deg from boot)".
                           Not saved: an app restart goes back to 90 + IMU yaw (right
                           unless the elf was moved by hand since the sketch booted).
    exactly "/snapshot"  -> (queued like /look, no LLM) debug: one frame with the
                           person boxes, each one's x, the angle follow would
                           command and where the servo points now drawn on it,
                           saved as a JPEG on the board only (snapshots/latest.jpg
                           and snapshots/snapshot-<time>.jpg, last 20 kept; see
                           vision.save_snapshot). Never sent over MQTT: the reply
                           is text (file name, people, x -> angle).
    "/servo_raw <0..180>" -> (queued like /servo_test, no LLM) debug: write the angle
                           to the servo in ONE jump (no easing, no steps), held
                           1 s, then released; reply when done. Tells ticking from
                           the stepping apart from ticking in the pulse signal.
    exactly "/view on", "/view off" -> start / stop the live debug view: a web page
                           on the board (view.py, port 7000, local network only)
                           with the camera feed at ~VIEW_FPS and the boxes, x,
                           target, center band and servo angle drawn on it. The
                           reply has the URL. Nothing is served while it is off.
    "guard on"           -> arm guard mode, reply "guard on" (or the no-sound note)
    "disarm", "guard off" -> guard off at once, alarm stopped, reply "disarmed"
                           These three are exact (any case, extra spaces and a
                           trailing . or ! ignored) and never reach the LLM: guard
                           mode is safety-critical, and Qwen 0.5B doesn't reliably
                           pick guard() for them. The LLM's guard skill still
                           handles other phrasings ("watch my snacks").
    exactly "/record <label> <seconds>" -> record the sketch's imu_motion messages for
                           1..60 s (label: letters, digits, _ -) and publish them to
                           imu_record: {"label", "cols", "rows"} chunks, then
                           {"done": true, "label", "n"}. Runs beside any plan, so
                           "/sweep" can run during a recording.
    exactly "/sweep"     -> (queued, no LLM) the sweep skill, for recording a normal sweep
    exactly "/look"      -> (queued, no LLM) the look skill: publish to look, reply with
                           the people
    anything with the word "sing" ("sing", "hey elfie sing for me") -> (queued like /look, no LLM)
                           the Jingle Bells chorus (fun.py, public domain) as bell
                           tones on the JBL while "JINGLE BELLS" scrolls and the servo
                           dances 70 <-> 110 (DANCE_MOVES jumps, then 90), then the
                           elf voice sings "Jingle bells, jingle bells, jingle all the
                           way!" (also published to reply). ~12 s; "stop" cuts it off.
    anything with "nice list", "naughty", "been nice" or "been good" -> the elf asks "What's your name?"
                           (reply and voice); the next command within NICE_WAIT_S is the
                           name (letters and spaces, at most 20; never the LLM). Then
                           the elf says "Hmm, let me check!" at once (rendered while it
                           waited), "SEARCHING..." scrolls during a quick wiggle (90, 75,
                           105, 90) while the verdict is synthesized, and the verdict is
                           said and published ~NICE_MIN_S after the name: nice, unless the guard
                           alarm went off in the last NICE_WINDOW_S ("naughty list").
                           No name in time: "Okay, maybe next time!". "stop" and the
                           disarm words still work while it waits (stop cancels it).
                           For both, a leading greeting ("hey elfie", "hi", "hey elf",
                           and mishearings: "elfy", "elphie", "LV") is dropped first, and
                           case and punctuation are ignored (fun.normalize). They are
                           checked before the other fast paths and the LLM, so an LLM
                           command with these words in it (e.g. "show sing") sings.
    "follow me"          -> follow mode on for FOLLOW_S (again: the 60 s restart)
    "stop following"     -> follow mode off ("stop" ends it too)
                           (follow me / stop following: exact like the guard words)
Everything else goes, one command at a time, to llama-server (ELF_LLM_URL,
/completion with a JSON schema, temperature 0, cache_prompt) for a plan
(planner.py), which is validated and then executed step by step:
    matrix_text(text)   scroll text, wait until it has scrolled off
    get_yaw()           read the yaw for later steps
    turn_to(angle)      turn the servo (and the elf), wait until it gets there
    sweep()             turn to 0, then 180, then back to 90
    guard(mode)         "on": arm guard mode (below); "off": disarm
    look()              one webcam frame through YOLO (vision.py): publish to look
                        {"count", "people": [{"x", "y", "w", "h", "conf", "where"}],
                        "summary", "device", "timing", "ts"} (no image, ever)
    follow(mode)        "on": follow mode (below) for FOLLOW_S; "off": stop it
    reply(topic, text, include)  publish text (+ " <yaw> deg" for include ["yaw"],
                        + " 2 people: left, center" for include ["people"])
    refuse(reason)      publish "Sorry, <reason>" to reply
If llama-server can't be reached the elf replies "Sorry, my brain is offline".

llama-server runs on the board itself, all the time (board/llama/), not in
this app's container. The app's container is on a Docker bridge network, so it
reaches the board at docker0's address, 172.17.0.1 (stable, unlike the bridge
each app start creates). At startup a warm-up thread sends one dummy command
(retrying every WARM_RETRY_S until llama-server answers) so the system prompt
is already in llama-server's cache when the first real command comes.
Every command logs its time split into prompt reading and plan writing.

Status JSON:
    {"type": "heartbeat" | "status",
     "state": "calibrating" | "idle" | "thinking" | "busy" | "no_imu",
     "uptime_s": <s since this app started>, "last_command": <text or null>,
     "yaw_deg": <0..360 on the servo's scale: 90 + the IMU yaw (boot = 90, turn_to 150
                 -> ~150; heading.py), moved by "/zero"; or null>,
     "yaw_rel_deg": <-180..180, the IMU yaw from boot, CCW positive looking down>,
     "yaw_offset_deg": <added to the IMU yaw: 90, or what "/zero" set>,
     "yaw_total_deg": <unwrapped IMU yaw from boot>, "gyro_bias_dps": ..., "cal_std_dps": ...,
     "i2c": {"wire": ["0x68", ...], "wire1": [...]} (null until the sketch's first scan),
     "imu_bus": "Wire" | "Wire1" | null, "imu_addr": "0x68" | null,
     "servo_deg": <last angle the servo reached, 90 after boot>,
     "naughty_count": <guard triggers, ever>,
     "guard": {"armed", "alarming", "last": {"tilt_deg", "gxy_peak_dps", "adev_peak_g"}},
     "follow": {"on", "seconds_left"},
     "camera": {"device", "count", "timing", "error", "ts"} of the last frame (null before),
     "llm": {"url": ..., "ok": <last call worked, null before the first>,
             "warm": <system prompt cached>, "last_ms": ..., "last_timing": {...}},
     "client_id": ..., "ts": <board Unix time>}
i2c lists the addresses that ACKed on each bus: Wire = header SDA/SCL pins,
Wire1 = Qwiic connector. The sketch rescans every 5 s while the IMU is missing
and uses the IMU on whichever bus it is found.
last_command is the last command before the one being answered, so "/status"
shows what was sent before it.

Guard mode (guard.py has the rules and thresholds): armed, and with the servo
not moving (and SETTLE_S after it stops), picking up, tilting or shaking the elf
triggers the alarm: "PUT ME DOWN" scrolls on the matrix again and again, the
speaker plays sounds/alarm.wav ("Hey! Put me down!") again and again (speaker.py;
skipped if no Bluetooth speaker is connected, which the alert and the guard-on
reply say), and a "triggered" alert is published. It goes on until "disarm" or
guard(off), or until the elf is set back down and still for 5 s ("cleared"
alert); then it stays armed. Every trigger counts in naughty_count, which is in
/status and kept in data/guard.json across restarts. "stop" doesn't touch guard
mode. The alarm scrolls over whatever a plan is showing.

Voice (voice.py): every reply (publish_reply: plan replies and refusals, and the
fast paths' replies) is also spoken on the JBL by Piper TTS with an elf pitch,
offline. Synthesis takes cpu_turn, so it never runs during the LLM or YOLO;
"stop" drops lines not yet spoken. MQTT replies and the matrix are unchanged.

Camera (vision.py): the webcam is mounted on the elf and turns with it. YOLO and the LLM never run at the same time: they
take turns on cpu_turn (the LLM call holds it while generating; a YOLO frame
holds it while it runs). A frame takes ~1 s for look (opening the camera
and letting exposure settle) and well under that while following (camera kept
open); the README has the measured times.

Live view (/view on): while on, a view thread takes ~VIEW_FPS YOLO frames
(only when the LLM isn't generating) and pushes them, annotated, to the page;
while following, the page shows follow's own frames with its decision instead
(no second YOLO). The camera stays open while following or viewing.

Follow mode: a closed loop of small relative steps (the camera turns with the
elf, so x is relative to where it faces now). About once a second
(FOLLOW_PERIOD_S), take a frame, pick the biggest person box and step the servo
by TURN_SIGN * FOLLOW_K * (0.5 - x) * HFOV (vision.follow_step: 0.6 of the
offset per step, none while the person is within CENTER_BAND of the center,
clamped to 0..180). Each step is one servo jump. After it, wait for servo_done
(sent after the servo is released), FOLLOW_SETTLE_S more,
and drop FOLLOW_DROP_FRAMES frames, so the next decision uses a frame taken
after the servo stopped. Every frame is published to look with "follow": true
(target, servo, step, angle), and every step is logged ("follow: person
x=0.310 (biggest of 1), off center +0.190 -> step +5.7 deg: 90 -> 96,
turning").
It ends after FOLLOW_S, on "stop following", follow(off), "stop", or a camera
error, with a reply saying why. Frames are skipped while a plan runs or the LLM
is thinking. Guard mode stays off while following: following turns guard off
(a "disarmed" alert) and guard on is refused until following ends.

Yaw comes from the sketch (Bridge.notify "imu_yaw" every 100 ms): the MCU
integrates the MPU-6050's Z gyro at 100 Hz, minus a bias it measured over the
first 2 s after boot (the board must be still then).

Environment (for testing on the laptop only; unset on the board):
    ELF_TOPIC_PREFIX   topic prefix instead of ME193/q/ceci
Environment (board and laptop):
    ELF_LLM_URL        llama-server base URL (default http://172.17.0.1:8081, the
                       board as seen from the container; http://127.0.0.1:8081
                       when testing on the laptop)
"""
import json
import os
import queue
import re
import socket
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import paho.mqtt.client as mqtt
from arduino.app_utils import App, Bridge, Logger

import fun
import guard
import heading
import planner
import view as liveview
import vision
from speaker import Speaker
from voice import ElfVoice, speakable

logger = Logger("me193_elf")

BROKER = ("test.mosquitto.org", 8080)
TOPIC_PREFIX = os.environ.get("ELF_TOPIC_PREFIX", "ME193/q/ceci")
CMD_TOPIC = f"{TOPIC_PREFIX}/cmd"
REPLY_TOPIC = f"{TOPIC_PREFIX}/reply"
STATUS_TOPIC = f"{TOPIC_PREFIX}/status"
PLAN_TOPIC = f"{TOPIC_PREFIX}/plan"
SERVO_TEST_TOPIC = f"{TOPIC_PREFIX}/servo_test"
ALERT_TOPIC = f"{TOPIC_PREFIX}/alert"
IMU_RECORD_TOPIC = f"{TOPIC_PREFIX}/imu_record"
LOOK_TOPIC = f"{TOPIC_PREFIX}/look"
planner.DEFAULT_TOPIC = REPLY_TOPIC     # same on the board; follows ELF_TOPIC_PREFIX in tests
LLM_URL = os.environ.get("ELF_LLM_URL", "http://172.17.0.1:8081")
LLM_TIMEOUT_S = 120.0
WARM_RETRY_S = 10.0
HEARTBEAT_S = 10.0
YAW_STALE_S = 2.0           # no imu_yaw for this long: yaw unknown
SCROLL_STEP_S = 0.08        # must match SCROLL_STEP_MS in the sketch
SERVO_DEG_PER_S = 240       # the sketch holds a jump 0.15 s + 0.25 s per 60 deg; timeouts only
SWEEP_PAUSE_S = 0.5         # sweep: pause at 0 and at 180 (after the servo is released)
SERVO_SETTLE_S = 1.5        # servo test: wait after arriving before measuring
SERVO_AVG_S = 0.5           # servo test: average the yaw over this long
ALARM_TEXT = "PUT ME DOWN"
ALARM_REPEAT_S = (13 + 6 * len(ALARM_TEXT)) * SCROLL_STEP_S + 0.5   # one scroll, then again
GUARD_FILE = Path(__file__).resolve().parent.parent / "data" / "guard.json"
GUARD_OFF_WORDS = ("disarm", "guard off")   # exact fast paths, see on_message
FOLLOW_S = 60.0             # follow mode stops by itself after this
FOLLOW_PERIOD_S = 0.5       # at most one frame (and maybe one turn) per this; a turn makes it longer
FOLLOW_SETTLE_S = 0.15      # after servo_done (sent after the jump's hold and release): before the next frame
VIEW_FPS = 3                # live view frames per second (each is a YOLO frame)
VIEW_PORT = liveview.PORT   # app.yaml publishes it
FOLLOW_DROP_FRAMES = 4      # after a turn, frames thrown away (taken while it moved)
DANCE_ANGLES = (70, 110)   # sing: the servo dance, back and forth
DANCE_MOVES = 6             # jumps (3 times each way), then back to 90
DANCE_GAP_S = 0.45          # pause after each jump, so the dance fills the melody
NICE_WAIT_S = 30.0          # nice list: how long the elf waits for the name
NICE_WINDOW_S = 600.0       # an alarm this recent puts you on the naughty list
NICE_WIGGLE = (75, 105, 90) # the quick "searching" wiggle (from 90)
NICE_MIN_S = 3.0            # the verdict starts no sooner than this after the name
HMM_LINE = "Hmm, let me check!"
SERVO_RAW_RE = re.compile(r"^/servo_raw (\d{1,3})$")
RECORD_RE = re.compile(r"^/record ([A-Za-z0-9_-]{1,30}) (\d{1,2})$")
RECORD_COLS = ["t", "ax", "ay", "az", "gx", "gy", "gxy_peak", "adev_peak", "moving"]
CLIENT_ID = f"me193-elf-{socket.gethostname()}-{uuid.uuid4().hex[:8]}"

START = time.monotonic()
commands = queue.Queue()
scroll_done = threading.Event()
servo_done = threading.Event()
lock = threading.Lock()
cancel_epoch = [0]          # "stop" bumps this; a plan started under an older epoch stops
elf = {
    "activity": None,       # None, "thinking" or "busy"
    "llm_ok": None,
    "llm_ms": None,
    "llm_timing": None,
    "llm_warm": False,
    "last_command": None,
    "yaw": None,            # unwrapped deg
    "imu_state": None,      # 0 calibrating, 1 tracking, 2 sensor down (from the sketch)
    "bias": None,
    "cal_std": None,
    "yaw_at": 0.0,          # monotonic time of the last imu_yaw
    "i2c": None,            # {"wire": [...], "wire1": [...]}
    "imu_bus": None,
    "imu_addr": None,
    "servo": 90,            # the sketch centers it at boot
    "yaw_offset": heading.BOOT_OFFSET_DEG,  # yaw_deg = offset + IMU yaw; "/zero" sets it
    "camera": None,         # the last frame's {device, count, timing, error, ts}
}
mqtt_up = threading.Event()


def load_count():
    try:
        return int(json.loads(GUARD_FILE.read_text())["naughty_count"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def save_count(n):
    try:
        GUARD_FILE.parent.mkdir(parents=True, exist_ok=True)
        GUARD_FILE.write_text(json.dumps({"naughty_count": n}) + "\n")
    except OSError as e:
        logger.warning(f"can't save naughty_count: {e}")


guardian = guard.Guard(count=load_count())      # used under `lock`
last_alarm = [None]         # monotonic time of the last guard trigger (this run), for the nice list
nice_wait = {"token": 0, "until": 0.0}          # waiting for a name while until > now; under `lock`
alarm_stop = threading.Event()
alarm_stop.set()                                # set = no alarm running
speaker = Speaker(log=logger.warning)
recording = {"label": None, "end": 0.0, "t0": 0.0, "rows": []}   # used under `lock`
eyes = vision.Eyes(log=logger.info)
live = liveview.LiveView(port=VIEW_PORT, log=logger.info)
view_state = {"stop": None}
cpu_turn = threading.Lock()                     # LLM generation, YOLO and the voice take turns on this
elf_voice = ElfVoice(speaker, cpu_turn, log=logger.info)    # loads Piper in the background


def publish_reply(text, topic=None):
    """Every reply: published to MQTT (as before) and also spoken on the JBL."""
    client.publish(topic or REPLY_TOPIC, text, qos=1)
    elf_voice.say(text)
follow = {"stop": threading.Event(), "thread": None, "until": 0.0, "why": None}   # under follow_lock
follow_lock = threading.Lock()


def wrap180(deg):
    return (deg + 180.0) % 360.0 - 180.0


def status_dict(kind):
    with lock:
        s = dict(elf)
        f_left = max(0.0, follow["until"] - time.monotonic()) if following() else None
        g = {"count": guardian.count, "armed": guardian.armed, "alarming": guardian.alarming,
             "last": dict(guardian.last) or None}
    fresh = time.monotonic() - s["yaw_at"] < YAW_STALE_S
    if s["activity"]:
        state = s["activity"]
    elif not fresh or s["imu_state"] == 2:
        state = "no_imu"
    elif s["imu_state"] == 0:
        state = "calibrating"
    else:
        state = "idle"
    tracking = fresh and s["imu_state"] == 1
    return {
        "type": kind,
        "state": state,
        "uptime_s": round(time.monotonic() - START, 1),
        "last_command": s["last_command"],
        "yaw_deg": heading.heading(s["yaw"], s["yaw_offset"]) if tracking else None,
        "yaw_rel_deg": round(wrap180(s["yaw"]), 1) if tracking else None,
        "yaw_offset_deg": round(s["yaw_offset"], 1),
        "yaw_total_deg": round(s["yaw"], 1) if tracking else None,
        "gyro_bias_dps": None if s["bias"] is None else round(s["bias"], 3),
        "cal_std_dps": None if s["cal_std"] is None else round(s["cal_std"], 3),
        "i2c": s["i2c"],
        "imu_bus": s["imu_bus"],
        "imu_addr": s["imu_addr"],
        "servo_deg": s["servo"],
        "naughty_count": g["count"],
        "guard": {"armed": g["armed"], "alarming": g["alarming"], "last": g["last"]},
        "follow": {"on": f_left is not None, "seconds_left": None if f_left is None else round(f_left)},
        "camera": s["camera"],
        "view": {"on": live.on, "url": view_url() if live.on else None},
        "voice": elf_voice.status(),
        "llm": {"url": LLM_URL, "ok": s["llm_ok"], "warm": s["llm_warm"],
                "last_ms": s["llm_ms"], "last_timing": s["llm_timing"]},
        "client_id": CLIENT_ID,
        "ts": round(time.time(), 3),
    }


# ---------- Bridge handlers (from the sketch) ----------

def imu_yaw(yaw, gz, bias, cal_std, state):
    with lock:
        measured = cal_std >= 0         # the sketch sends -1 until it has measured the bias
        elf.update(yaw=float(yaw), imu_state=int(state), bias=float(bias) if measured else None,
                   cal_std=float(cal_std) if measured else None, yaw_at=time.monotonic())


def imu_motion(ax, ay, az, gx, gy, gxy_peak, adev_peak, moving):
    """20 Hz from the sketch: feed guard mode and any recording. Runs on the Bridge
    thread, so it never calls Bridge itself (the alarm runs on its own thread)."""
    t = time.monotonic()
    with lock:
        event = guardian.feed(t, float(ax), float(ay), float(az), float(gxy_peak), float(adev_peak), int(moving))
        count = guardian.count
        if recording["label"] and t < recording["end"]:
            recording["rows"].append([round(t - recording["t0"], 3)] + [round(float(v), 4) for v in
                                     (ax, ay, az, gx, gy, gxy_peak, adev_peak)] + [int(moving)])
    if event and event[0] == "trigger":
        last_alarm[0] = t
        save_count(count)
        start_alarm(event[1])
    elif event and event[0] == "clear":
        end_alarm("set down and still for 5 s", "cleared")


def i2c_scan(wire, wire1, imu_bus, imu_addr):
    with lock:
        elf.update(i2c={"wire": str(wire).split(), "wire1": str(wire1).split()},
                   imu_bus=str(imu_bus) or None,
                   imu_addr=f"0x{int(imu_addr):02X}" if int(imu_addr) else None)


def on_scroll_done(*args):
    scroll_done.set()


def on_servo_done(angle):
    with lock:
        elf["servo"] = int(angle)
    servo_done.set()


def elf_status(text):
    logger.info(f"sketch: {text}")


# ---------- guard mode ----------

def publish_alert(event, reason, audio=None):
    with lock:
        count = guardian.count
    msg = {"event": event, "reason": reason, "naughty_count": count, "audio": audio,
           "ts": round(time.time(), 3), "time": datetime.now().astimezone().isoformat(timespec="seconds")}
    client.publish(ALERT_TOPIC, json.dumps(msg), qos=1)
    logger.info(f"guard {event}: {reason} (naughty_count {count}, audio {audio})")


def audio_note(found):
    return f"playing on {found['name']}" if found["connected"] else f"skipped: {found['error']}"


def start_alarm(reason):
    if not alarm_stop.is_set():
        return                                  # already alarming
    alarm_stop.clear()
    threading.Thread(target=alarm_loop, args=(reason,), daemon=True, name="alarm").start()


def alarm_loop(reason):
    """Scroll PUT ME DOWN and play the alarm, over and over, until alarm_stop.
    (Its own thread: asking PipeWire for the speaker can take a moment.)"""
    publish_alert("triggered", reason, audio_note(speaker.find(fresh=True)))
    while not alarm_stop.is_set():
        try:
            Bridge.call("scroll_text", ALARM_TEXT)
        except Exception as e:
            logger.warning(f"alarm scroll failed: {e}")
        speaker.play("alarm.wav")               # skipped (and said in the alert) if no speaker
        alarm_stop.wait(ALARM_REPEAT_S)
    try:
        Bridge.call("matrix_clear")
    except Exception as e:
        logger.warning(f"matrix_clear failed: {e}")


def end_alarm(reason, event):
    """Stop the alarm (if any) and publish the event."""
    was = not alarm_stop.is_set()
    alarm_stop.set()
    if was or event == "disarmed":
        publish_alert(event, reason)


def guard_on():
    """Arm guard mode. Returns True if the speaker is there, False if not (and
    replies so), None if refused because the elf is following."""
    if following():
        publish_reply("Not while following: say \"stop following\" first")
        return None
    with lock:
        guardian.arm()
    found = speaker.find(fresh=True)
    publish_alert("armed", "guard on", audio_note(found))
    if not found["connected"]:
        publish_reply(f"Guard on, but no sound: {found['error']}")
    return found["connected"]


def guard_on_reply():
    try:
        if guard_on():                              # else guard_on already replied
            publish_reply("guard on")
    except Exception as e:
        logger.error(f"guard on failed: {e}")


def guard_off(reason):
    with lock:
        guardian.disarm()
    end_alarm(reason, "disarmed")


def record(label, seconds):
    """Record imu_motion for `seconds`, then publish the rows to IMU_RECORD_TOPIC."""
    t0 = time.monotonic()
    with lock:
        if recording["label"] and time.monotonic() < recording["end"]:
            client.publish(IMU_RECORD_TOPIC, json.dumps({"error": "already recording"}), qos=1)
            return
        recording.update(label=label, t0=t0, end=t0 + seconds, rows=[])
    logger.info(f"recording {label!r} for {seconds} s")
    time.sleep(seconds + 0.2)
    with lock:
        rows, recording["label"] = recording["rows"], None
    for i in range(0, len(rows), 200):
        client.publish(IMU_RECORD_TOPIC, json.dumps({"label": label, "cols": RECORD_COLS,
                                                     "rows": rows[i:i + 200]}), qos=1)
    client.publish(IMU_RECORD_TOPIC, json.dumps({"done": True, "label": label, "n": len(rows)}), qos=1)
    logger.info(f"recorded {label!r}: {len(rows)} rows")


# ---------- MQTT ----------

def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
        logger.warning(f"MQTT connect refused: {reason_code}")
        return
    logger.info(f"MQTT connected to {BROKER[0]}:{BROKER[1]} (websockets) as {CLIENT_ID}")
    client.subscribe(CMD_TOPIC, qos=1)
    mqtt_up.set()
    publish_status("heartbeat", retain=True)    # replaces the retained "offline" right away


def on_disconnect(client, userdata, flags, reason_code, properties):
    if mqtt_up.is_set():
        logger.warning(f"MQTT disconnected ({reason_code}); reconnecting")
    mqtt_up.clear()


def on_message(client, userdata, msg):
    text = msg.payload.decode("utf-8", errors="replace").strip()
    if msg.retain:
        logger.info(f"ignoring retained command {text[:60]!r}")
        return
    exact = " ".join(text.rstrip(".!").lower().split())    # case, spaces, trailing . or ! ignored
    try:
        with lock:
            waiting = nice_wait["until"] > time.monotonic()
        if text == "/status":                       # fast path, even while a plan runs
            publish_status("status")
            logger.info("answered /status")
        elif waiting and exact != "stop" and exact not in GUARD_OFF_WORDS:
            take_name(text)                         # the nice list's name, never the LLM
        elif fun.is_nice_question(text):
            ask_name()
        elif fun.is_sing(text):
            commands.put("/sing")                   # runs in the worker, after any plan
            return
        elif text in ("/servo_test", "/sweep", "/look", "/snapshot", "/zero") or SERVO_RAW_RE.match(text):
            commands.put(text)                      # runs in the worker, after any plan
            return
        elif exact in GUARD_OFF_WORDS:              # safety-critical: never the LLM
            guard_off(exact)
            publish_reply("disarmed")
        elif exact in ("/view on", "/view off"):
            msg = view_on() if exact == "/view on" else view_off()
            logger.info(msg)
            publish_reply(msg)
        elif exact == "follow me":
            start_follow()
        elif exact == "stop following":
            if not stop_follow("stop following"):
                publish_reply("I wasn't following")
        elif exact == "guard on":
            threading.Thread(target=guard_on_reply, daemon=True).start()   # pw-dump: off the MQTT thread
        elif RECORD_RE.match(text):
            label, seconds = RECORD_RE.match(text).groups()
            if not 1 <= int(seconds) <= 60:
                client.publish(IMU_RECORD_TOPIC, json.dumps({"error": "seconds must be 1..60"}), qos=1)
            else:
                threading.Thread(target=record, args=(label, int(seconds)), daemon=True).start()
        elif exact == "stop":
            stop()
        else:
            commands.put(text)
            return
    except Exception as e:
        logger.error(f"fast path {text!r} failed: {e}")
    with lock:
        elf["last_command"] = text


client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=CLIENT_ID, transport="websockets")
client.will_set(STATUS_TOPIC, "offline", qos=1, retain=True)
client.on_connect = on_connect
client.on_disconnect = on_disconnect
client.on_message = on_message
client.reconnect_delay_set(1, 10)


def publish_status(kind, retain=False):
    client.publish(STATUS_TOPIC, json.dumps(status_dict(kind)), qos=1, retain=retain)


# ---------- commands ----------

def cancelled(epoch):
    return cancel_epoch[0] != epoch


def cancel_wait(seconds, epoch):
    """Sleep up to seconds; True (early) if "stop" arrived."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cancelled(epoch):
            return True
        time.sleep(0.05)
    return cancelled(epoch)


def stop():
    cancel_epoch[0] += 1
    dropped = 0
    while True:
        try:
            commands.get_nowait()
            dropped += 1
        except queue.Empty:
            break
    scroll_done.set()                       # wake a step waiting for its scroll
    for fn in ("matrix_clear", "servo_stop"):
        try:
            Bridge.call(fn)
        except Exception as e:
            logger.warning(f"{fn} failed: {e}")
    servo_done.set()
    stop_follow("stop")
    with lock:
        nice_wait["until"] = 0.0            # no longer waiting for a name
    elf_voice.clear()                       # drop replies still waiting to be spoken
    publish_reply("stopped")
    logger.info(f"stop: plan cancelled, {dropped} queued command(s) dropped")


def scroll(text, epoch):
    scroll_done.clear()
    try:
        Bridge.call("scroll_text", text)
    except Exception as e:
        logger.error(f"scroll_text failed: {e}")
        return
    # ~6 columns per letter plus the 13-column width of the matrix, and some slack.
    timeout = (13 + 6 * len(text)) * SCROLL_STEP_S + 3.0
    if not scroll_done.wait(timeout) and not cancelled(epoch):
        logger.warning(f"no scroll_done from the sketch within {timeout:.1f} s")


def turn(angle, epoch):
    """Move the servo to angle (0..180) and wait until it gets there (or "stop")."""
    angle = max(0, min(180, int(round(angle))))
    with lock:
        start = elf["servo"]
    servo_done.clear()
    try:
        Bridge.call("servo_to", angle)
    except Exception as e:
        logger.error(f"servo_to failed: {e}")
        return False
    timeout = abs(angle - start) / SERVO_DEG_PER_S + 3.0
    if not servo_done.wait(timeout) and not cancelled(epoch):
        logger.warning(f"no servo_done from the sketch within {timeout:.1f} s")
    return not cancelled(epoch)


def yaw_now():
    """Current unwrapped yaw, or None if not tracking."""
    with lock:
        fresh = time.monotonic() - elf["yaw_at"] < YAW_STALE_S and elf["imu_state"] == 1
        return elf["yaw"] if fresh else None


def mean_yaw(seconds):
    """Average the unwrapped yaw over the next `seconds` (None if no IMU)."""
    samples, end = [], time.monotonic() + seconds
    while time.monotonic() < end:
        with lock:
            fresh = time.monotonic() - elf["yaw_at"] < YAW_STALE_S and elf["imu_state"] == 1
            y = elf["yaw"]
        if fresh:
            samples.append(y)
        time.sleep(0.1)
    if not samples:
        return None, None
    m = sum(samples) / len(samples)
    return m, (sum((v - m) ** 2 for v in samples) / len(samples)) ** 0.5


def servo_test(epoch):
    """Commanded servo angle vs. measured yaw change, for the writeup."""
    ref = None
    for i, angle in enumerate((90, 0, 90, 180, 90)):
        if not turn(angle, epoch):
            logger.info("servo test stopped")
            return
        yaw_done = yaw_now()                    # right at servo_done (after the release)
        time.sleep(SERVO_SETTLE_S)
        yaw, std = mean_yaw(SERVO_AVG_S)
        if ref is None:
            ref = yaw
        row = {"step": i, "commanded_deg": angle, "commanded_change_deg": angle - 90,
               "yaw_change_deg": None if yaw is None or ref is None else round(yaw - ref, 2),
               "yaw_std_deg": None if std is None else round(std, 3),
               # drift: how much the yaw moved between servo_done and the measurement
               "drift_after_done_deg": None if yaw is None or yaw_done is None else round(yaw - yaw_done, 2),
               "ts": round(time.time(), 3)}
        client.publish(SERVO_TEST_TOPIC, json.dumps(row), qos=1)
        logger.info(f"servo test: {row}")
    client.publish(SERVO_TEST_TOPIC, json.dumps({"done": True}), qos=1)


def sweep(epoch):
    """Jump to 0, pause, jump to 180, pause, jump to 90."""
    for angle in (0, 180, 90):
        if not turn(angle, epoch):
            return
        if angle != 90 and cancel_wait(SWEEP_PAUSE_S, epoch):
            return


# ---------- holiday extras: sing and the nice list (fun.py) ----------

SING_WAVS = {"melody": Path("/tmp/elf_jingle.wav"), "line": Path("/tmp/elf_jingle_line.wav")}


def dance(epoch, done):
    """sing: jump 70 <-> 110 DANCE_MOVES times (or until done is set), then back to 90."""
    for i in range(DANCE_MOVES):
        if done.is_set() or not turn(DANCE_ANGLES[i % 2], epoch):
            break
        if cancel_wait(DANCE_GAP_S, epoch):
            return
    if not cancelled(epoch):
        turn(90, epoch)


def sing(epoch):
    """Jingle Bells: melody + scroll + dance together, then the sung line. Under ~15 s."""
    t0 = time.monotonic()
    found = speaker.find(fresh=True)
    melody_s, line_s = fun.BEAT_S * sum(b for _, b in fun.CHORUS), None
    if found["connected"]:
        try:
            melody_s = fun.write_melody_wav(SING_WAVS["melody"])     # < 1 s; always fresh
        except OSError as e:
            logger.warning(f"sing: no melody: {e}")
        try:
            line_s = elf_voice.render(fun.SING_LINE, SING_WAVS["line"])     # ~1 s, before the show starts
        except Exception as e:
            logger.warning(f"sing: no sung line: {e}")
    else:
        logger.info(f"sing: no sound ({found['error']}); scroll and dance only")
    if cancelled(epoch):
        return
    try:
        Bridge.call("scroll_text", fun.SING_MATRIX)
    except Exception as e:
        logger.warning(f"sing: scroll failed: {e}")
    done = threading.Event()
    dancer = threading.Thread(target=dance, args=(epoch, done), daemon=True, name="dance")
    dancer.start()
    t1 = time.monotonic()
    if found["connected"] and SING_WAVS["melody"].exists():
        speaker.play_file(SING_WAVS["melody"], timeout=melody_s + 5, should_stop=lambda: cancelled(epoch))
    else:
        cancel_wait(melody_s, epoch)
    done.set()
    dancer.join(timeout=10)
    if cancelled(epoch):
        logger.info("sing: stopped")
        return
    client.publish(REPLY_TOPIC, fun.SING_LINE, qos=1)       # sung below, not via publish_reply
    if line_s:
        speaker.play_file(SING_WAVS["line"], timeout=line_s + 5, should_stop=lambda: cancelled(epoch))
    logger.info(f"sing: {time.monotonic() - t0:.1f} s in all ({t1 - t0:.1f} s getting ready, "
                f"melody {melody_s:.1f} s, line {line_s or 0:.1f} s)")


NICE_WAVS = {"hmm": Path("/tmp/elf_hmm.wav"), "verdict": Path("/tmp/elf_verdict.wav")}


def render_hmm():
    """Render "Hmm, let me check!" once, while the elf waits for a name."""
    if NICE_WAVS["hmm"].exists():
        return
    try:
        elf_voice.render(speakable(HMM_LINE), NICE_WAVS["hmm"])
    except Exception as e:
        logger.info(f"nice list: hmm not pre-rendered: {e}")


def ask_name():
    """Nice list, step 1: ask, and wait NICE_WAIT_S for the name (on_message)."""
    with lock:
        nice_wait["token"] += 1
        nice_wait["until"] = time.monotonic() + NICE_WAIT_S
        token = nice_wait["token"]
    publish_reply("What's your name?")
    threading.Timer(NICE_WAIT_S, nice_timeout, args=(token,)).start()
    threading.Thread(target=render_hmm, daemon=True, name="hmm").start()


def nice_timeout(token):
    with lock:
        waiting = nice_wait["token"] == token and nice_wait["until"] > 0
        if waiting:
            nice_wait["until"] = 0.0
    if waiting:
        publish_reply("Okay, maybe next time!")


def take_name(text):
    """While waiting: this command is the name. Says "Hmm, let me check!" right away
    and queues the check, or asks again."""
    t = time.monotonic()
    name = fun.parse_name(text)
    if name is None:
        publish_reply(f"Names are letters and spaces, up to {fun.NAME_MAX}. What's your name?")
        return
    with lock:
        nice_wait["until"] = 0.0
    client.publish(REPLY_TOPIC, HMM_LINE, qos=1)
    if NICE_WAVS["hmm"].exists():               # pre-rendered: plays at once
        threading.Thread(target=speaker.play_file, args=(NICE_WAVS["hmm"],), daemon=True, name="hmm").start()
    else:
        elf_voice.say(HMM_LINE)
    commands.put(("nice", name, t))


def nice_check(name, epoch, t_name=None):
    """Nice list, step 2: the verdict is synthesized in the background while
    SEARCHING... scrolls and the elf wiggles; it plays as soon as both are done
    (and at least NICE_MIN_S after the name)."""
    t_name = t_name or time.monotonic()
    age = None if last_alarm[0] is None else time.monotonic() - last_alarm[0]
    verdict = fun.nice_verdict(name, age, NICE_WINDOW_S)
    rendered = {"s": None}

    def render():
        try:
            rendered["s"] = elf_voice.render(speakable(verdict), NICE_WAVS["verdict"])
        except Exception as e:
            logger.info(f"nice list: verdict not pre-rendered: {e}")
    synth = threading.Thread(target=render, daemon=True, name="verdict")
    synth.start()
    try:
        Bridge.call("scroll_text", "SEARCHING...")
    except Exception as e:
        logger.warning(f"nice list: scroll failed: {e}")
    for angle in NICE_WIGGLE:
        if not turn(angle, epoch):
            return
    t_wiggle = time.monotonic() - t_name
    synth.join(timeout=10)
    if cancel_wait(NICE_MIN_S - (time.monotonic() - t_name), epoch):
        return
    try:
        Bridge.call("matrix_clear")             # SEARCHING... only briefly
    except Exception as e:
        logger.warning(f"nice list: matrix_clear failed: {e}")
    client.publish(REPLY_TOPIC, verdict, qos=1)
    t_verdict = time.monotonic() - t_name
    logger.info(f"nice list: {name}: last alarm {'never' if age is None else f'{age:.0f} s ago'} -> {verdict} "
                f"(name to verdict {t_verdict:.1f} s; wiggle done at {t_wiggle:.1f} s)")
    if rendered["s"] and speaker.find()["connected"]:
        speaker.play_file(NICE_WAVS["verdict"], timeout=rendered["s"] + 5, should_stop=lambda: cancelled(epoch))
    else:
        elf_voice.say(verdict)


# ---------- camera: look and follow ----------

def camera_in_use():
    """Following or viewing: keep the camera open between frames."""
    return following() or live.on


def look_now(keep_open=None, wait_s=LLM_TIMEOUT_S, drop=1, with_frame=False):
    """One YOLO frame, never while the LLM generates. Returns vision's result,
    {"error": ...} if the camera or model failed, or None if the LLM kept the CPU
    for wait_s. with_frame: (result, frame or None) instead. keep_open None: keep
    the camera open if following or viewing."""
    if keep_open is None:
        keep_open = camera_in_use()
    got = cpu_turn.acquire(timeout=wait_s) if wait_s > 0 else cpu_turn.acquire(blocking=False)
    if not got:
        return (None, None) if with_frame else None
    frame = None
    try:
        out = eyes.look(keep_open=keep_open, drop=drop, with_frame=with_frame)
        res, frame = out if with_frame else (out, None)
    except Exception as e:                      # CameraError, a broken model, ...
        logger.warning(f"look failed: {e}")
        res = {"error": str(e)}
    finally:
        cpu_turn.release()
    res["ts"] = round(time.time(), 3)
    with lock:
        elf["camera"] = {k: res.get(k) for k in ("device", "count", "timing", "error", "ts")}
    return (res, frame) if with_frame else res


# ---------- live view ----------

def view_url():
    host = os.environ.get("HOST_IP")            # the board's LAN address (set by App Lab)
    url = f"http://{socket.gethostname() if not host else host}:{VIEW_PORT}/"
    return url


def push_view(frame, res, note=None, fps=None):
    """Annotate a frame and hand it to the page (if the view is on)."""
    if not live.on or frame is None:
        return
    with lock:
        servo = elf["servo"]
    try:
        img = vision.draw(frame, res.get("people", []), servo, note)
        f_left = max(0.0, follow["until"] - time.monotonic()) if following() else None
        live.push(vision.jpeg(img), {
            "servo_deg": servo, "summary": res.get("summary"), "count": res.get("count"),
            "follow": None if f_left is None else f"on, {f_left:.0f} s left" + (f": {note}" if note else ""),
            "yolo_ms": (res.get("timing") or {}).get("infer_ms"), "fps": fps})
    except Exception as e:
        logger.warning(f"view: frame not shown: {e}")


def view_loop(stop_ev):
    """~VIEW_FPS annotated frames while the view is on; follow supplies them while following."""
    period, times = 1.0 / VIEW_FPS, []
    try:
        while not stop_ev.is_set():
            t0 = time.monotonic()
            if not following():
                res, frame = look_now(keep_open=True, wait_s=0, with_frame=True)
                if res is not None and "error" not in res:
                    times = (times + [t0])[-10:]
                    fps = round((len(times) - 1) / (times[-1] - times[0]), 1) if len(times) > 1 else None
                    push_view(frame, res, fps=fps)
                elif res is not None:
                    live.push(b"", {"summary": f"camera error: {res['error']}"})
                    stop_ev.wait(2.0)           # don't hammer a missing camera
                del frame
            stop_ev.wait(max(0.0, period - (time.monotonic() - t0)))
    finally:
        if not following():
            eyes.close()


def view_on():
    if live.on:
        return f"view already on: {view_url()}"
    try:
        live.start()
    except OSError as e:
        return f"view failed: {e}"
    view_state["stop"] = threading.Event()
    threading.Thread(target=view_loop, args=(view_state["stop"],), daemon=True, name="view").start()
    return f"view on: {view_url()} (local network only; /view off to stop)"


def view_off():
    if not live.on:
        return "view was off"
    if view_state["stop"]:
        view_state["stop"].set()
    live.stop()
    return "view off"


def publish_look(res, **extra):
    client.publish(LOOK_TOPIC, json.dumps({**res, **extra}), qos=1)


def people_text(res):
    if res is None:
        return "nothing: the LLM kept me busy"
    if "error" in res:
        return f"nothing: my camera isn't working ({res['error']})"
    return res["summary"]


def zero_yaw():
    """/zero: make the reported yaw equal the servo's current angle (heading.py)."""
    raw = yaw_now()
    if raw is None:
        publish_reply("Can't zero: no IMU yaw right now")
        return
    with lock:
        servo = elf["servo"]
        elf["yaw_offset"] = heading.zero_offset(raw, servo)
        offset = elf["yaw_offset"]
    logger.info(f"/zero: servo {servo}, IMU yaw {raw:.1f} -> offset {offset:.1f}")
    publish_reply(f"zeroed: yaw {heading.heading(raw, offset):g} deg (IMU {wrap180(raw):.1f} deg from boot)")


def servo_raw(angle):
    """Debug: one jump to angle, no easing or steps (sketch servo_raw), then reply."""
    if not 0 <= angle <= 180:
        publish_reply("servo_raw: angle must be 0..180")
        return
    with lock:
        start = elf["servo"]
    servo_done.clear()
    t = time.monotonic()
    try:
        Bridge.call("servo_raw", angle)
    except Exception as e:
        logger.error(f"servo_raw failed: {e}")
        publish_reply(f"servo_raw failed: {e}")
        return
    ok = servo_done.wait(5.0)
    msg = (f"servo_raw: jumped {start} -> {angle} in one write"
           + (f", done after {time.monotonic() - t:.1f} s" if ok else ", no servo_done within 5 s")
           + (" (follow is on and may move it again)" if following() else ""))
    logger.info(msg)
    publish_reply(msg)


def snapshot():
    """Debug: save one annotated frame on the board (never sent anywhere), reply in text."""
    if not cpu_turn.acquire(timeout=LLM_TIMEOUT_S):
        publish_reply("snapshot: the LLM kept me busy")
        return
    try:
        res, frame = eyes.look(keep_open=camera_in_use(), with_frame=True)
        with lock:
            servo = elf["servo"]
        path = vision.save_snapshot(frame, res["people"], servo)
        del frame
    except Exception as e:                      # CameraError, disk full, ...
        logger.warning(f"snapshot failed: {e}")
        publish_reply(f"snapshot failed: {e}")
        return
    finally:
        cpu_turn.release()
    def step_text(p):
        new, step = vision.follow_step(p["x"], servo)
        return f"x={p['x']:.2f} ({p['where']}) -> step {step:+.1f} deg -> {new}"
    seen = "; ".join(step_text(p) for p in res["people"]) or "no people"
    msg = f"snapshot saved on the board: snapshots/{path.name} (also latest.jpg). {seen}; servo now {servo}"
    logger.info(msg)
    publish_reply(msg)


def following():
    t = follow["thread"]
    return t is not None and t.is_alive()


def start_follow():
    """Follow for FOLLOW_S from now (restarts the clock if already following)."""
    with lock:
        armed = guardian.armed
    if armed:
        guard_off("following")              # guard stays off while following
    with follow_lock:
        follow["until"] = time.monotonic() + FOLLOW_S
        again = following()
        if not again:
            follow["stop"], follow["why"] = threading.Event(), None
            follow["thread"] = threading.Thread(target=follow_loop, args=(follow["stop"],),
                                                daemon=True, name="follow")
            follow["thread"].start()
    msg = f"following for {FOLLOW_S:.0f} s" + (" (again)" if again else "") + (", guard off" if armed else "")
    publish_reply(msg)
    logger.info(msg)


def stop_follow(why):
    """End follow mode; True if it was on. The follow thread replies."""
    with follow_lock:
        if not following():
            return False
        follow["why"] = why
        follow["stop"].set()
        return True


def follow_step_turn(angle, stop_ev):
    """Turn to angle and wait for servo_done (or stop), then let the elf settle."""
    with lock:
        start = elf["servo"]
    servo_done.clear()
    try:
        Bridge.call("servo_to", angle)
    except Exception as e:
        logger.warning(f"follow: servo_to failed: {e}")
        return
    timeout = abs(angle - start) / SERVO_DEG_PER_S + 3.0
    t = time.monotonic()
    if not servo_done.wait(timeout):
        logger.warning(f"follow: no servo_done within {timeout:.1f} s")
    stop_ev.wait(FOLLOW_SETTLE_S)
    logger.info(f"follow: servo stopped at {angle} after {time.monotonic() - t:.2f} s (incl. settle)")


def follow_loop(stop_ev):
    why, frames, turns, moved = f"{FOLLOW_S:.0f} s are up", 0, 0, True
    try:
        while not stop_ev.is_set() and time.monotonic() < follow["until"]:
            t0 = time.monotonic()
            with lock:
                busy = elf["activity"] is not None      # a plan runs or the LLM thinks: skip
            res, frame = None, None
            if busy:
                logger.info("follow: frame skipped (a plan or the LLM is busy)")
            else:
                res, frame = look_now(keep_open=True, wait_s=0, drop=FOLLOW_DROP_FRAMES if moved else 1,
                                      with_frame=live.on)
                if res is None:
                    logger.info("follow: frame skipped (the LLM has the CPU)")
            if res is not None and "error" in res:
                why = f"camera error: {res['error']}"
                break
            note = None
            if res is not None:
                moved = False                   # this frame was taken after the last move ended
                frames += 1
                target, new, step = vision.biggest(res["people"]), None, 0.0
                with lock:
                    servo = elf["servo"]
                if not target:
                    note = "follow: no person, not turning"
                    logger.info(f"follow: no person; servo stays at {servo}")
                else:
                    new, step = vision.follow_step(target["x"], servo)
                    line = (f"follow: person x={target['x']:.3f} (biggest of {res['count']}), off center "
                            f"{0.5 - target['x']:+.3f} -> step {step:+.1f} deg: {servo} -> {new}")
                    note = f"follow: x={target['x']:.2f} step {step:+.1f} -> {new}"
                    if new == servo:
                        why_not = "in the center band" if step == 0 else "at the limit or under 1 deg"
                        note += f", {why_not}: not turning"
                        logger.info(f"{line}, {why_not}: not turning")
                    else:
                        note += ", turning"
                        logger.info(line + ", turning")
                        push_view(frame, res, note)     # show the decision before the move
                        frame = None
                        follow_step_turn(new, stop_ev)
                        turns, moved = turns + 1, True
                publish_look(res, follow=True, target=target, servo=servo, step=round(step, 1), angle=new)
                push_view(frame, res, note)
            frame = None
            stop_ev.wait(max(0.0, FOLLOW_PERIOD_S - (time.monotonic() - t0)))
        if stop_ev.is_set():
            why = follow["why"] or "stopped"
    finally:
        if not live.on:
            eyes.close()
    publish_reply(f"stopped following ({why})")
    logger.info(f"follow ended: {why}, {frames} frames, {turns} turns")


def current_yaw():
    s = status_dict("yaw")
    return s["yaw_deg"]


def run_plan(plan, epoch):
    """Execute a validated plan step by step; stops early on "stop"."""
    got_yaw, seen = None, None
    for step in plan["steps"]:
        if cancelled(epoch):
            logger.info("plan stopped")
            return
        skill = step["skill"]
        if skill == "matrix_text":
            scroll(step["text"], epoch)
        elif skill == "get_yaw":
            got_yaw = current_yaw()
        elif skill == "turn_to":
            turn(step["angle"], epoch)
        elif skill == "sweep":
            sweep(epoch)
        elif skill == "guard":
            guard_on() if step["mode"] == "on" else guard_off("guard off")
        elif skill == "look":
            seen = look_now()
            if seen is not None:
                publish_look(seen)
        elif skill == "follow":
            if step["mode"] == "on":
                start_follow()
            elif not stop_follow("follow off"):
                publish_reply("I wasn't following")
        elif skill == "reply":
            text = step["text"]
            if "yaw" in step["include"]:
                yaw = got_yaw if got_yaw is not None else current_yaw()
                text = f"{text} {yaw} deg" if yaw is not None else f"{text} unknown (no IMU)"
            if "people" in step["include"]:
                text = f"{text} {people_text(seen)}"
            publish_reply(text.strip(), step["topic"])
        elif skill == "refuse":
            publish_reply(f"Sorry, {step['reason']}")


def timing_line(info):
    """One log line with the time split, e.g. for the writeup."""
    return (f"read {info['prompt_tokens']} tok in {info['prompt_ms']} ms "
            f"({info['cached_tokens']} cached), wrote {info['predicted_tokens']} tok "
            f"in {info['predict_ms']} ms, other {info['overhead_ms']} ms, "
            f"total {info['latency_ms']} ms")


def warm_up():
    """Get the system prompt into llama-server's cache before the first command."""
    while True:
        try:
            with cpu_turn:
                info = planner.warm(LLM_URL, timeout=600)
        except planner.LLMError as e:
            logger.info(f"llama-server not ready ({e}); retrying in {WARM_RETRY_S:.0f} s")
            time.sleep(WARM_RETRY_S)
            continue
        with lock:
            elf.update(llm_ok=True, llm_warm=True)
        logger.info(f"LLM warm: {timing_line(info)}")
        return


def handle(text):
    epoch = cancel_epoch[0]
    with lock:
        elf["activity"] = "thinking"
    try:
        with cpu_turn:                      # waits for a YOLO frame to finish (< 1 s)
            raw, info = planner.ask_llm(text, LLM_URL, timeout=LLM_TIMEOUT_S)
        ok = True
    except planner.LLMError as e:
        logger.error(f"LLM unreachable: {e}")
        raw, info, ok = "", None, False
    with lock:
        elf.update(llm_ok=ok, llm_ms=info and info["latency_ms"], llm_timing=info)
    plan = planner.validate(raw, text) if ok else planner.refusal("my brain is offline")
    client.publish(PLAN_TOPIC, json.dumps({"command": text, "raw": raw, "plan": plan,
                                           "timing": info}), qos=1)
    logger.info(f"{text[:60]!r} -> {raw if ok else 'LLM offline'}")
    if info:
        logger.info(f"  timing: {timing_line(info)}")
    if cancelled(epoch):
        logger.info("plan dropped: stop arrived while thinking")
        return
    with lock:
        elf["activity"] = "busy"
    run_plan(plan, epoch)


def worker():
    while True:
        text = commands.get()
        try:
            if isinstance(text, tuple):             # ("nice", name) from take_name
                with lock:
                    elf["activity"] = "busy"
                nice_check(text[1], cancel_epoch[0], text[2] if len(text) > 2 else None)
                text = f"(nice list) {text[1]}"
            elif text in ("/servo_test", "/sweep"):
                with lock:
                    elf["activity"] = "busy"
                (servo_test if text == "/servo_test" else sweep)(cancel_epoch[0])
            elif SERVO_RAW_RE.match(text):
                with lock:
                    elf["activity"] = "busy"
                servo_raw(int(SERVO_RAW_RE.match(text).group(1)))
            elif text == "/zero":
                zero_yaw()
            elif text == "/snapshot":
                with lock:
                    elf["activity"] = "busy"
                snapshot()
            elif text == "/sing":
                with lock:
                    elf["activity"] = "busy"
                sing(cancel_epoch[0])
            elif text == "/look":
                with lock:
                    elf["activity"] = "busy"
                seen = look_now()
                if seen is not None:
                    publish_look(seen)
                publish_reply(f"I see {people_text(seen)}")
            else:
                handle(text)
        except Exception as e:      # one bad command must not stop the elf
            logger.error(f"command {text[:60]!r} failed: {e}")
        finally:
            with lock:
                elf["activity"] = None
                elf["last_command"] = text


def heartbeat_loop():
    """App loop: retained status every HEARTBEAT_S while connected."""
    time.sleep(HEARTBEAT_S)
    if mqtt_up.is_set():
        publish_status("heartbeat", retain=True)
    s = status_dict("log")
    logger.info(f"state {s['state']}, yaw {s['yaw_deg']}, MQTT {'up' if mqtt_up.is_set() else 'DOWN'}")


Bridge.provide("imu_yaw", imu_yaw)
Bridge.provide("imu_motion", imu_motion)
Bridge.provide("scroll_done", on_scroll_done)
Bridge.provide("servo_done", on_servo_done)
Bridge.provide("i2c_scan", i2c_scan)
Bridge.provide("elf_status", elf_status)
threading.Thread(target=worker, daemon=True).start()
threading.Thread(target=warm_up, daemon=True).start()
client.connect_async(*BROKER, keepalive=30)
client.loop_start()
logger.info(f"me193_elf started; commands on {CMD_TOPIC}, LLM at {LLM_URL}")

try:
    App.run(user_loop=heartbeat_loop)
finally:
    alarm_stop.set()
    stop_follow("app stopping")
    # A clean stop doesn't trigger the will, so say offline ourselves.
    if mqtt_up.is_set():
        client.publish(STATUS_TOPIC, "offline", qos=1, retain=True).wait_for_publish(2)
    client.disconnect()
    client.loop_stop()
