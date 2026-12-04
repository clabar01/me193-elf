"""me193_elf (AirFour), Stage 0: MQTT plumbing, LED matrix and yaw. No LLM yet.

MQTT: test.mosquitto.org over WebSockets (port 8080, unencrypted), a unique
client ID per run, topics under ME193/q/ceci:
    cmd     Mac -> elf   plain text commands
    reply   elf -> Mac   "I am done" after a "hi" command
    status  elf -> Mac   JSON (below). Retained heartbeat every HEARTBEAT_S, and
                         the answer to "/status". The Last Will is the plain
                         string "offline" (retained), also published on a clean stop.

Commands (handled one at a time, in order, on a worker thread so MQTT never waits):
    exactly "/status"      -> publish the status JSON (not retained)
    contains "hi", any case -> scroll "Hi" on the matrix, wait until it has
                              scrolled off, then publish "I am done" to reply.
                              (A plain substring test, so "this" counts too.)
    anything else          -> logged and ignored

Status JSON:
    {"type": "heartbeat" | "status", "state": "calibrating" | "idle" | "busy" | "no_imu",
     "uptime_s": <s since this app started>, "last_command": <text or null>,
     "yaw_deg": <-180..180, CCW positive looking down on the board, or null>,
     "yaw_total_deg": <unwrapped>, "gyro_bias_dps": ..., "cal_std_dps": ...,
     "i2c": {"wire": ["0x68", ...], "wire1": [...]} (null until the sketch's first scan),
     "imu_bus": "Wire" | "Wire1" | null, "imu_addr": "0x68" | null,
     "client_id": ..., "ts": <board Unix time>}
i2c lists the addresses that ACKed on each bus: Wire = header SDA/SCL pins,
Wire1 = Qwiic connector. The sketch rescans every 5 s while the IMU is missing
and uses the IMU on whichever bus it is found.
last_command is the last command before the one being answered, so "/status"
shows what was sent before it.

Yaw comes from the sketch (Bridge.notify "imu_yaw" every 100 ms): the MCU
integrates the MPU-6050's Z gyro at 100 Hz, minus a bias it measured over the
first 2 s after boot (the board must be still then).

Environment (for testing on the laptop only; unset on the board):
    ELF_TOPIC_PREFIX   topic prefix instead of ME193/q/ceci
"""
import json
import os
import queue
import socket
import threading
import time
import uuid

import paho.mqtt.client as mqtt
from arduino.app_utils import App, Bridge, Logger

logger = Logger("me193_elf")

BROKER = ("test.mosquitto.org", 8080)
TOPIC_PREFIX = os.environ.get("ELF_TOPIC_PREFIX", "ME193/q/ceci")
CMD_TOPIC = f"{TOPIC_PREFIX}/cmd"
REPLY_TOPIC = f"{TOPIC_PREFIX}/reply"
STATUS_TOPIC = f"{TOPIC_PREFIX}/status"
HEARTBEAT_S = 10.0
YAW_STALE_S = 2.0           # no imu_yaw for this long: yaw unknown
SCROLL_STEP_S = 0.08        # must match SCROLL_STEP_MS in the sketch
CLIENT_ID = f"me193-elf-{socket.gethostname()}-{uuid.uuid4().hex[:8]}"

START = time.monotonic()
commands = queue.Queue()
scroll_done = threading.Event()
lock = threading.Lock()
elf = {
    "busy": False,
    "last_command": None,
    "yaw": None,            # unwrapped deg
    "imu_state": None,      # 0 calibrating, 1 tracking, 2 sensor down (from the sketch)
    "bias": None,
    "cal_std": None,
    "yaw_at": 0.0,          # monotonic time of the last imu_yaw
    "i2c": None,            # {"wire": [...], "wire1": [...]}
    "imu_bus": None,
    "imu_addr": None,
}
mqtt_up = threading.Event()


def wrap180(deg):
    return (deg + 180.0) % 360.0 - 180.0


def status_dict(kind):
    with lock:
        s = dict(elf)
    fresh = time.monotonic() - s["yaw_at"] < YAW_STALE_S
    if not fresh or s["imu_state"] == 2:
        state = "no_imu" if not s["busy"] else "busy"
    elif s["imu_state"] == 0:
        state = "calibrating"
    else:
        state = "busy" if s["busy"] else "idle"
    tracking = fresh and s["imu_state"] == 1
    return {
        "type": kind,
        "state": state,
        "uptime_s": round(time.monotonic() - START, 1),
        "last_command": s["last_command"],
        "yaw_deg": round(wrap180(s["yaw"]), 1) if tracking else None,
        "yaw_total_deg": round(s["yaw"], 1) if tracking else None,
        "gyro_bias_dps": None if s["bias"] is None else round(s["bias"], 3),
        "cal_std_dps": None if s["cal_std"] is None else round(s["cal_std"], 3),
        "i2c": s["i2c"],
        "imu_bus": s["imu_bus"],
        "imu_addr": s["imu_addr"],
        "client_id": CLIENT_ID,
        "ts": round(time.time(), 3),
    }


# ---------- Bridge handlers (from the sketch) ----------

def imu_yaw(yaw, gz, bias, cal_std, state):
    with lock:
        measured = cal_std >= 0         # the sketch sends -1 until it has measured the bias
        elf.update(yaw=float(yaw), imu_state=int(state), bias=float(bias) if measured else None,
                   cal_std=float(cal_std) if measured else None, yaw_at=time.monotonic())


def i2c_scan(wire, wire1, imu_bus, imu_addr):
    with lock:
        elf.update(i2c={"wire": str(wire).split(), "wire1": str(wire1).split()},
                   imu_bus=str(imu_bus) or None,
                   imu_addr=f"0x{int(imu_addr):02X}" if int(imu_addr) else None)


def on_scroll_done(*args):
    scroll_done.set()


def elf_status(text):
    logger.info(f"sketch: {text}")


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
    commands.put(text)


client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=CLIENT_ID, transport="websockets")
client.will_set(STATUS_TOPIC, "offline", qos=1, retain=True)
client.on_connect = on_connect
client.on_disconnect = on_disconnect
client.on_message = on_message
client.reconnect_delay_set(1, 10)


def publish_status(kind, retain=False):
    client.publish(STATUS_TOPIC, json.dumps(status_dict(kind)), qos=1, retain=retain)


# ---------- commands ----------

def say_hi():
    text = "Hi"
    scroll_done.clear()
    try:
        Bridge.call("scroll_text", text)
    except Exception as e:
        logger.error(f"scroll_text failed: {e}")
        return
    # ~6 columns per letter plus the 13-column width of the matrix, and some slack.
    timeout = (13 + 6 * len(text)) * SCROLL_STEP_S + 3.0
    if not scroll_done.wait(timeout):
        logger.warning(f"no scroll_done from the sketch within {timeout:.1f} s")


def handle(text):
    if text == "/status":
        publish_status("status")
        logger.info("answered /status")
    elif "hi" in text.lower():
        with lock:
            elf["busy"] = True
        try:
            say_hi()
        finally:
            with lock:
                elf["busy"] = False
        client.publish(REPLY_TOPIC, "I am done", qos=1)
        logger.info(f"{text[:60]!r}: scrolled Hi, replied 'I am done'")
    else:
        logger.info(f"{text[:60]!r}: no rule for this yet, ignored")
    with lock:
        elf["last_command"] = text


def worker():
    while True:
        text = commands.get()
        try:
            handle(text)
        except Exception as e:      # one bad command must not stop the elf
            logger.error(f"command {text[:60]!r} failed: {e}")


def heartbeat_loop():
    """App loop: retained status every HEARTBEAT_S while connected."""
    time.sleep(HEARTBEAT_S)
    if mqtt_up.is_set():
        publish_status("heartbeat", retain=True)
    s = status_dict("log")
    logger.info(f"state {s['state']}, yaw {s['yaw_deg']}, MQTT {'up' if mqtt_up.is_set() else 'DOWN'}")


Bridge.provide("imu_yaw", imu_yaw)
Bridge.provide("scroll_done", on_scroll_done)
Bridge.provide("i2c_scan", i2c_scan)
Bridge.provide("elf_status", elf_status)
threading.Thread(target=worker, daemon=True).start()
client.connect_async(*BROKER, keepalive=30)
client.loop_start()
logger.info(f"me193_elf started; commands on {CMD_TOPIC}")

try:
    App.run(user_loop=heartbeat_loop)
finally:
    # A clean stop doesn't trigger the will, so say offline ourselves.
    if mqtt_up.is_set():
        client.publish(STATUS_TOPIC, "offline", qos=1, retain=True).wait_for_publish(2)
    client.disconnect()
    client.loop_stop()
