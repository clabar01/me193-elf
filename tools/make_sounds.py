"""Make the elf's alarm sound (run on the Mac; the WAV is small and goes into git).

    python tools/make_sounds.py                    # -> board/python/sounds/alarm.wav
    python tools/make_sounds.py --voice Daniel

alarm.wav   a two-tone siren, then "Hey! Put me down!" (macOS text-to-speech, `say`).
            The guard alarm plays it over and over until disarmed or set down.

Like the finger lock's sounds, it starts with 0.4 s of silence: a Bluetooth speaker
that was idle needs a moment to start the stream and would clip the start.
Standard library only (no numpy).
"""
import argparse
import array
import math
import subprocess
import tempfile
import wave
from pathlib import Path

RATE = 22050
OUT = Path(__file__).resolve().parents[1] / "board" / "python" / "sounds"
LEAD_IN_S = 0.4


def tone(freq, seconds, volume=0.6, fade_s=0.01):
    n = int(RATE * seconds)
    f = max(1, min(int(RATE * fade_s), n // 2))
    return [volume * math.sin(2 * math.pi * freq * i / RATE) * min(1.0, i / f, (n - 1 - i) / f)
            for i in range(n)]


def silence(seconds):
    return [0.0] * int(RATE * seconds)


def speech(text, voice):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "s.wav"
        subprocess.run(["say", "-v", voice, "-o", str(path), f"--data-format=LEI16@{RATE}", text], check=True)
        with wave.open(str(path)) as w:
            ch = w.getnchannels()
            x = array.array("h", w.readframes(w.getnframes()))
            return [sum(x[i:i + ch]) / ch / 32768 for i in range(0, len(x), ch)]


def write(name, x):
    x = silence(LEAD_IN_S) + x + silence(0.1)
    peak = max(1e-9, max(abs(v) for v in x))
    pcm = array.array("h", (int(max(-1.0, min(1.0, 0.9 * v / peak)) * 32767) for v in x))
    OUT.mkdir(parents=True, exist_ok=True)
    with wave.open(str(OUT / name), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    print(f"wrote {OUT / name} ({len(x) / RATE:.1f} s)")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--voice", default="Samantha", help="a macOS voice (say -v '?')")
    args = ap.parse_args()
    siren = []
    for _ in range(3):
        siren += tone(950, 0.22) + tone(650, 0.22)
    write("alarm.wav", siren + silence(0.15) + speech("Hey! Put me down!", args.voice))


if __name__ == "__main__":
    main()
