"""Send one command to the elf and print what comes back.

Publishes to ME193/q/ceci/cmd on test.mosquitto.org (WebSockets, port 8080, the
same broker the board uses) and prints every message on ME193/q/ceci/reply,
ME193/q/ceci/status, ME193/q/ceci/plan (each LLM plan, with its time split
into prompt reading and plan writing), ME193/q/ceci/look (what the camera saw) and
ME193/q/ceci/alert (guard mode) until --wait seconds have passed. The
retained status (the last heartbeat, or "offline") is printed first, marked
[retained].

    python tools/send.py hi
    python tools/send.py /status
    python tools/send.py "hello elf" --wait 15
    python tools/send.py --listen            # send nothing, just watch (Ctrl-C to stop)
"""
import argparse
import json
import sys
import threading
import time
import uuid

import paho.mqtt.client as mqtt

BROKER = ("test.mosquitto.org", 8080)


def main():
    ap = argparse.ArgumentParser(description="Send a command to the elf and print the replies.")
    ap.add_argument("message", nargs="?", help="command text, e.g. hi or /status")
    ap.add_argument("--wait", type=float, default=10.0, help="seconds to listen after sending (default 10)")
    ap.add_argument("--listen", action="store_true", help="don't send, just print reply/status/plan/look/alert until Ctrl-C")
    ap.add_argument("--prefix", default="ME193/q/ceci", help="topic prefix (default ME193/q/ceci)")
    args = ap.parse_args()
    if not args.listen and args.message is None:
        ap.error("give a message, or --listen")

    cmd_topic, watch = f"{args.prefix}/cmd", [f"{args.prefix}/{t}" for t in ("reply", "status", "plan", "look", "alert")]
    t0 = time.monotonic()
    subscribed = threading.Event()

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            print(f"connect refused: {reason_code}", file=sys.stderr)
            return
        client.subscribe([(t, 1) for t in watch])

    def on_subscribe(client, userdata, mid, reason_codes, properties):
        subscribed.set()

    def on_message(client, userdata, msg):
        text = msg.payload.decode("utf-8", errors="replace")
        try:
            text = json.dumps(json.loads(text), indent=2)
        except ValueError:
            pass
        tag = " [retained]" if msg.retain else ""
        print(f"[{time.monotonic() - t0:6.2f} s] {msg.topic}{tag}:\n  " + text.replace("\n", "\n  "), flush=True)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id=f"me193-elf-send-{uuid.uuid4().hex[:8]}", transport="websockets")
    client.on_connect, client.on_subscribe, client.on_message = on_connect, on_subscribe, on_message
    client.connect(*BROKER, keepalive=30)
    client.loop_start()
    if not subscribed.wait(10):
        sys.exit(f"could not connect/subscribe to {BROKER[0]}:{BROKER[1]} within 10 s")

    try:
        if args.listen:
            print(f"listening on {', '.join(watch)} (Ctrl-C to stop)", flush=True)
            while True:
                time.sleep(1)
        time.sleep(0.5)     # let the retained status print before our own traffic
        client.publish(cmd_topic, args.message, qos=1).wait_for_publish(5)
        print(f"[{time.monotonic() - t0:6.2f} s] sent {args.message!r} to {cmd_topic}; "
              f"listening {args.wait:g} s", flush=True)
        time.sleep(args.wait)
    except KeyboardInterrupt:
        pass
    finally:
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    main()
