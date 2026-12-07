"""Servo vs. IMU test: turn the elf to 0, 90 and 180 and compare the commanded
angle with the yaw the MPU-6050 measured. Writes a CSV for the writeup.

    python tools/servo_yaw_test.py                         # -> results/servo_yaw.csv
    python tools/servo_yaw_test.py --out results/servo_yaw_run2.csv

Sends "/servo_test" to the elf (a fast path: no LLM). The elf turns to 90, 0,
90, 180 and back to 90 at its slow servo speed; at each stop it waits 1.5 s,
averages the yaw for 0.5 s and publishes a row on ME193/q/ceci/servo_test.
Changes are measured from the first 90. Takes about 15 s.

The yaw has a sign (CCW positive looking down on the board) and the servo has
its own direction, so the yaw change may be the negative of the commanded
change. The summary fits yaw_change = gain * commanded_change: a gain near +1
or -1 means the IMU follows the servo; |gain| < 1 means the elf turned less than
commanded (or the gyro under-reads), and error_deg shows what's left.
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
    ap = argparse.ArgumentParser(description="Commanded servo angle vs. measured yaw.")
    ap.add_argument("--prefix", default="ME193/q/ceci", help="topic prefix (default ME193/q/ceci)")
    ap.add_argument("--out", type=Path, default=REPO / "results" / "servo_yaw.csv")
    ap.add_argument("--timeout", type=float, default=90.0, help="seconds to wait for the test to finish")
    args = ap.parse_args()

    rows, done, subscribed = [], threading.Event(), threading.Event()
    t0 = time.monotonic()

    def on_connect(client, userdata, flags, reason_code, properties):
        client.subscribe(f"{args.prefix}/servo_test", qos=1)

    def on_message(client, userdata, msg):
        if msg.retain:
            return
        row = json.loads(msg.payload)
        if row.get("done"):
            done.set()
            return
        rows.append(row)
        print(f"[{time.monotonic() - t0:5.1f} s] commanded {row['commanded_deg']:>3} deg "
              f"(change {row['commanded_change_deg']:+4})  yaw change {row['yaw_change_deg']}  "
              f"(std {row['yaw_std_deg']})", flush=True)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"me193-servo-test-{uuid.uuid4().hex[:8]}",
                         transport="websockets")
    client.on_connect = on_connect
    client.on_subscribe = lambda *a: subscribed.set()
    client.on_message = on_message
    client.connect(*BROKER, keepalive=30)
    client.loop_start()
    if not subscribed.wait(10):
        sys.exit("could not connect/subscribe")
    client.publish(f"{args.prefix}/cmd", "/servo_test", qos=1).wait_for_publish(5)
    print("sent /servo_test; the elf is turning (about 15 s)...")
    finished = done.wait(args.timeout)
    client.loop_stop()
    client.disconnect()
    if not rows:
        sys.exit("no rows came back (is the elf running? is a plan still running?)")

    pairs = [(r["commanded_change_deg"], r["yaw_change_deg"]) for r in rows
             if r["yaw_change_deg"] is not None and r["commanded_change_deg"] != 0]
    gain = (sum(c * y for c, y in pairs) / sum(c * c for c, _ in pairs)) if pairs else None
    for r in rows:
        y = r["yaw_change_deg"]
        r["error_deg"] = None if y is None or gain is None else round(y - gain * r["commanded_change_deg"], 2)
        r["error_vs_ideal_deg"] = (None if y is None or gain is None
                                   else round(y - (1 if gain >= 0 else -1) * r["commanded_change_deg"], 2))

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["step", "commanded_deg", "commanded_change_deg", "yaw_change_deg",
                                          "error_vs_ideal_deg", "error_deg", "yaw_std_deg",
                                          "drift_after_done_deg", "ts"], extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"\n{len(rows)} rows -> {args.out}" + ("" if finished else "  (test did not report done!)"))
    if gain is not None:
        print(f"fit: yaw_change = {gain:+.3f} x commanded_change  "
              f"(|gain| 1.000 = the IMU sees exactly the commanded turn)")
        print("error_vs_ideal_deg = yaw change minus the commanded change (with the fitted sign)")
        if abs(gain) < 0.2:
            print("WARNING: the IMU barely turned. Is the elf mounted on the servo horn, with the "
                  "MPU-6050 on the part that turns? (servo moves still finished on time)")


if __name__ == "__main__":
    main()
