"""Record the elf's motion data for guard-mode thresholds (appends to a CSV for the writeup).

    python tools/guard_record.py still  --seconds 10          # don't touch it
    python tools/guard_record.py sweep  --seconds 12 --sweep  # the elf sweeps by itself
    python tools/guard_record.py pickup --seconds 20          # pick it up and put it down, ~3 times
    python tools/guard_record.py shake  --seconds 15          # shake it in place, a few times

Sends "/record <label> <seconds>" to the elf (and "/sweep" right after, with --sweep),
collects the sketch's 20 Hz imu_motion messages from ME193/q/ceci/imu_record and
appends them to results/guard_motion.csv with the label and a take number:
    label, take, t (s), ax, ay, az (g), gx, gy (deg/s), gxy_peak (deg/s),
    adev_peak (g), moving (1 = servo driven)
Then: python tools/guard_thresholds.py
"""
import argparse
import csv
import json
import sys
import threading
import time
import uuid
from pathlib import Path

import paho.mqtt.client as mqtt

BROKER = ("test.mosquitto.org", 8080)
REPO = Path(__file__).resolve().parent.parent


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("label", help="still, sweep, pickup, shake (or anything: letters, digits, _ -)")
    ap.add_argument("--seconds", type=int, default=10, help="1..60 (default 10)")
    ap.add_argument("--sweep", action="store_true", help="also send /sweep (the elf sweeps during the recording)")
    ap.add_argument("--prefix", default="ME193/q/ceci")
    ap.add_argument("--out", type=Path, default=REPO / "results" / "guard_motion.csv")
    args = ap.parse_args()
    if not 1 <= args.seconds <= 60:
        sys.exit("--seconds must be 1..60")

    rows, cols, done, subscribed, err = [], [], threading.Event(), threading.Event(), []

    def on_message(client, userdata, msg):
        m = json.loads(msg.payload)
        if "error" in m:
            err.append(m["error"])
            done.set()
        elif m.get("done"):
            done.set()
        elif m.get("label") == args.label:
            cols[:] = m["cols"]
            rows.extend(m["rows"])

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"me193-guard-rec-{uuid.uuid4().hex[:8]}",
                         transport="websockets")
    client.on_connect = lambda c, u, f, rc, p: c.subscribe(f"{args.prefix}/imu_record", qos=1)
    client.on_subscribe = lambda *a: subscribed.set()
    client.on_message = on_message
    client.connect(*BROKER, keepalive=30)
    client.loop_start()
    if not subscribed.wait(10):
        sys.exit("could not connect/subscribe")
    client.publish(f"{args.prefix}/cmd", f"/record {args.label} {args.seconds}", qos=1).wait_for_publish(5)
    if args.sweep:
        client.publish(f"{args.prefix}/cmd", "/sweep", qos=1).wait_for_publish(5)
    print(f"recording {args.label!r} for {args.seconds} s: GO" + (" (the elf is sweeping)" if args.sweep else ""))
    t0 = time.monotonic()
    while time.monotonic() - t0 < args.seconds:
        left = args.seconds - (time.monotonic() - t0)
        print(f"\r  {left:4.0f} s left ", end="", flush=True)
        time.sleep(1)
    print("\r  stop. waiting for the data...")
    done.wait(args.seconds + 20)
    client.loop_stop()
    client.disconnect()
    if err:
        sys.exit(f"elf says: {err[0]}")
    if not rows:
        sys.exit("no data came back (is the new app running and the IMU working?)")

    new = not args.out.exists()
    take = 1
    if not new:
        with args.out.open() as f:
            take = 1 + max((int(r["take"]) for r in csv.DictReader(f)), default=0)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["label", "take"] + cols)
        for r in rows:
            w.writerow([args.label, take] + r)
    moving = sum(r[cols.index("moving")] for r in rows)
    print(f"{len(rows)} rows ({len(rows) / args.seconds:.0f}/s, {moving} with the servo driven) "
          f"-> {args.out} as take {take}")


if __name__ == "__main__":
    main()
