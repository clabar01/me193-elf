"""The guard alarm's sound, on the Bluetooth speaker (a JBL Flip 5), through the host's PipeWire.

Same approach as the finger lock (~/Gait/me193-finger-lock/board/python/sounds.py):
the App Lab container has the host's PipeWire socket (/run/user/1000/pipewire-0)
and pw-play, so the app plays WAV files itself. The speaker is paired and kept
connected and awake on the host by the lock's board/speaker/ scripts
(pair_speaker.sh, airfour-speaker.service); nothing here pairs or connects it.

find() asks PipeWire (pw-dump) for a Bluetooth audio output (node name
bluez_output.<MAC>.<n>), preferring one whose name says JBL. If there is none,
the speaker isn't connected: the alarm skips the sound and says so in its alert.

Never blocks and never raises: sounds go to a worker thread, and a failed
pw-play is only logged.
"""
import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path

SOUND_DIR = Path(__file__).resolve().parent / "sounds"
PLAY_TIMEOUT_S = 10
FIND_CACHE_S = 10.0


def bluetooth_outputs(dump):
    """[(node_name, description)] of the Bluetooth audio outputs in pw-dump's JSON."""
    out = []
    for o in dump if isinstance(dump, list) else []:
        props = (o.get("info") or {}).get("props") or {}
        name = str(props.get("node.name", ""))
        if name.startswith("bluez_output.") and props.get("media.class") == "Audio/Sink":
            out.append((name, str(props.get("node.description") or props.get("node.nick") or name)))
    out.sort(key=lambda nd: "jbl" not in nd[1].lower())       # a JBL first
    return out


class Speaker:
    def __init__(self, log=print, sound_dir=SOUND_DIR, runner=subprocess.run, popen=subprocess.Popen):
        self.log, self.sound_dir, self.run, self.popen = log, Path(sound_dir), runner, popen
        self.env = dict(os.environ)
        self.env.setdefault("XDG_RUNTIME_DIR", "/run/user/1000")
        self.queue = queue.Queue(maxsize=1)
        self._found, self._found_at = None, -1e9
        threading.Thread(target=self._worker, daemon=True, name="speaker").start()

    def find(self, fresh=False):
        """{"connected": bool, "node", "name", "error"}; cached for FIND_CACHE_S."""
        if fresh or time.monotonic() - self._found_at > FIND_CACHE_S:
            self._found, self._found_at = self._find(), time.monotonic()
        return self._found

    def _find(self):
        try:
            r = self.run(["pw-dump"], env=self.env, timeout=5, capture_output=True)
            if r.returncode:
                raise OSError(r.stderr.decode(errors="replace").strip()[:200] or f"exit {r.returncode}")
            outs = bluetooth_outputs(json.loads(r.stdout or b"[]"))
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            return {"connected": False, "node": None, "name": None, "error": f"can't ask PipeWire: {e}"}
        if not outs:
            return {"connected": False, "node": None, "name": None,
                    "error": "no Bluetooth speaker connected"}
        return {"connected": True, "node": outs[0][0], "name": outs[0][1], "error": None}

    def play(self, name):
        """Queue a sound for the speaker. Returns the find() result (did it go anywhere?)."""
        found = self.find()
        if found["connected"]:
            try:
                self.queue.put_nowait((name, found["node"]))
            except queue.Full:          # the previous one is still playing: skip this one
                pass
        return found

    def _worker(self):
        while True:
            name, node = self.queue.get()
            path = self.sound_dir / name
            if not path.exists():
                self.log(f"sound {name} missing")
                continue
            try:
                r = self.run(["pw-play", "--target", node, str(path)], env=self.env,
                             timeout=PLAY_TIMEOUT_S, capture_output=True)
                if r.returncode:
                    self.log(f"sound {name} not played: {r.stderr.decode(errors='replace').strip()[:200]}")
                    self._found_at = -1e9                   # look for the speaker again next time
            except (OSError, subprocess.SubprocessError) as e:
                self.log(f"sound {name} not played: {e}")

    def play_file(self, path, timeout=PLAY_TIMEOUT_S, should_stop=None):
        """Play a WAV now on the speaker, blocking (for the voice's own thread and
        "sing"; the alarm keeps using play()). should_stop: a callable, polled every
        50 ms; when it returns True, playback is cut off. True if it played to the end."""
        found = self.find()
        if not found["connected"]:
            return False
        cmd = ["pw-play", "--target", found["node"], str(path)]
        try:
            if should_stop is None:
                r = self.run(cmd, env=self.env, timeout=timeout, capture_output=True)
                code, err = r.returncode, r.stderr
            else:
                p = self.popen(cmd, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                end = time.monotonic() + timeout
                while p.poll() is None:
                    if should_stop() or time.monotonic() > end:
                        p.terminate()
                        try:
                            p.wait(2)
                        except subprocess.TimeoutExpired:
                            p.kill()
                        return False
                    time.sleep(0.05)
                code, err = p.returncode, p.stderr.read() if p.stderr else b""
        except (OSError, subprocess.SubprocessError) as e:
            self.log(f"{Path(path).name} not played: {e}")
            return False
        if code:
            self.log(f"{Path(path).name} not played: {(err or b'').decode(errors='replace').strip()[:200]}")
            self._found_at = -1e9
            return False
        return True
