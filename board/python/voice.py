"""The elf's voice: every MQTT reply is also spoken on the JBL, fully offline.

Piper TTS (the piper-tts package, with its own espeak-ng phonemizer data, nothing
downloaded at runtime) with the small en_US-amy-low voice (16 kHz, 63 MB, in
models/piper/, copied by deploy_board.sh). Elf effect, without sox (not in the
App Lab container, which can't apt-install): Piper speaks slower (LENGTH_SCALE),
and the WAV says the 16 kHz audio is PITCH times faster, so PipeWire's resampler
plays it PITCH x higher and faster. Net: +6.4 semitones at PITCH / LENGTH_SCALE =
1.15 x the voice's normal speed.

Played like the guard alarm (speaker.py): pw-play through the host's PipeWire
to the Bluetooth speaker. No speaker: nothing is synthesized.

CPU: synthesis takes cpu_turn, the lock the LLM holds while generating and YOLO
holds per frame, so the voice never runs at the same time as either (a reply is
spoken after its plan's LLM call has finished; the next command's LLM call waits
for at most one sentence). Playback doesn't hold it. Lines queue up (at most
QUEUE_MAX, extra ones are dropped and logged); "stop" clears the queue.

Measured on the board (tools/tts_timing.py, results/tts_timing.md): "I see 2
people: left, center" takes ~1.1 s to synthesize for ~2.1 s of speech.
"""
import queue
import re
import tempfile
import threading
import time
import wave
from pathlib import Path

MODEL = Path(__file__).resolve().parent / "models" / "piper" / "en_US-amy-low.onnx"
PITCH = 1.45                # play the audio this much faster/higher (6.4 semitones)
LENGTH_SCALE = 1.26         # Piper speaks this much slower first: net 1.45 / 1.26 = 1.15 x speed
QUEUE_MAX = 4
MAX_CHARS = 160             # longer replies are cut (with "and so on")


def speakable(text):
    """Reply text -> what the elf says (units and symbols in words, no URLs)."""
    t = re.sub(r"https?://\S+", "the link in my reply", str(text))
    t = re.sub(r"(\d)\s*s\b", r"\1 seconds", t)
    t = re.sub(r"(\d)\s*(deg|°)", r"\1 degrees", t)
    t = t.replace("->", " to ").replace("_", " ").replace("/", " ")
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > MAX_CHARS:
        t = t[:MAX_CHARS].rsplit(" ", 1)[0] + ", and so on"
    return t


class ElfVoice:
    def __init__(self, speaker, cpu_lock, log=print, model=MODEL, wait_s=120.0):
        self.speaker, self.cpu_lock, self.log = speaker, cpu_lock, log
        self.model, self.wait_s = Path(model), wait_s
        self.voice, self.error = None, None
        self.last = None                    # {"text", "synth_ms", "audio_s", "ts"}
        self.q = queue.Queue(maxsize=QUEUE_MAX)
        self.wav = Path(tempfile.gettempdir()) / "elf_voice.wav"
        threading.Thread(target=self._worker, daemon=True, name="voice").start()

    def status(self):
        return {"ready": self.voice is not None, "error": self.error, "last": self.last,
                "queued": self.q.qsize()}

    def say(self, text):
        """Queue a reply to be spoken; never blocks."""
        line = speakable(text)
        if not line:
            return
        try:
            self.q.put_nowait(line)
        except queue.Full:
            self.log(f"voice: queue full, not saying {line[:40]!r}")

    def clear(self):
        """Drop queued lines ("stop"); a line already playing finishes."""
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                return

    def load(self):
        """Load Piper (~3 s on the board) under the CPU lock; safe to call again."""
        if self.voice is not None or self.error:
            return
        try:
            from piper_tts import PiperVoice
            with self.cpu_lock:
                t = time.perf_counter()
                self.voice = PiperVoice.load(str(self.model))
                self.log(f"voice: Piper {self.model.name} loaded in {(time.perf_counter() - t) * 1000:.0f} ms")
        except Exception as e:              # no package, no model, broken file
            self.error = f"can't load Piper: {e}"
            self.log(f"voice: {self.error}")

    def synthesize(self, line):
        """(16-bit PCM bytes, sample rate, ms). Holds the CPU lock only while synthesizing."""
        from piper_tts import SynthesisConfig
        if not self.cpu_lock.acquire(timeout=self.wait_s):
            raise TimeoutError("the LLM kept the CPU")
        try:
            t = time.perf_counter()
            pcm = b"".join(c.audio_int16_bytes
                           for c in self.voice.synthesize(line, SynthesisConfig(length_scale=LENGTH_SCALE)))
            ms = (time.perf_counter() - t) * 1000
        finally:
            self.cpu_lock.release()
        return pcm, self.voice.config.sample_rate, ms

    def render(self, line, path):
        """Synthesize line (already speakable) into a WAV at path with the elf pitch;
        returns its length in seconds. Raises if the voice isn't loaded."""
        if self.voice is None:
            raise RuntimeError(self.error or "voice still loading")
        pcm, rate, ms = self.synthesize(line)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(int(rate * PITCH))      # the elf pitch: PipeWire resamples
            w.writeframes(pcm)
        audio_s = len(pcm) / 2 / (rate * PITCH)
        self.last = {"text": line, "synth_ms": round(ms), "audio_s": round(audio_s, 2),
                     "ts": round(time.time(), 3)}
        self.log(f"voice: {line!r}: synthesized in {ms:.0f} ms, {audio_s:.1f} s of speech")
        return audio_s

    def _worker(self):
        self.load()
        while True:
            line = self.q.get()
            if self.voice is None:
                continue
            if not self.speaker.find()["connected"]:
                continue                    # no speaker: don't spend the CPU
            try:
                audio_s = self.render(line, self.wav)
                self.speaker.play_file(self.wav, timeout=audio_s + 10)
            except Exception as e:
                self.log(f"voice: not said {line[:40]!r}: {e}")


REPLIES = ["I am done", "My yaw is 42.3", "I see 2 people: left, center",
           "Sorry, I can only look from 0 to 180", "following for 60 seconds"]


def bench(runs=5, model=MODEL):
    """Synthesis time for typical replies with the elf's settings (JSON-able dict)."""
    import statistics
    from piper_tts import PiperVoice, SynthesisConfig
    t = time.perf_counter()
    voice = PiperVoice.load(str(model))
    load_ms = (time.perf_counter() - t) * 1000
    cfg = SynthesisConfig(length_scale=LENGTH_SCALE)
    rate = voice.config.sample_rate

    def synth(text):
        t0 = time.perf_counter()
        pcm = b"".join(c.audio_int16_bytes for c in voice.synthesize(text, cfg))
        return (time.perf_counter() - t0) * 1000, pcm

    synth("warm up")
    rows = []
    for text in REPLIES:
        times, pcm = [], b""
        for _ in range(runs):
            ms, pcm = synth(text)
            times.append(ms)
        audio_s = len(pcm) / 2 / (rate * PITCH)        # as played, after the pitch-up
        med = statistics.median(times)
        rows.append({"text": text, "chars": len(text), "synth_ms_median": round(med),
                     "synth_ms_min": round(min(times)), "synth_ms_max": round(max(times)),
                     "speech_s": round(audio_s, 2), "real_time_factor": round(med / 1000 / audio_s, 2)})
    return {"model": Path(model).name, "sample_rate": rate, "pitch": PITCH, "length_scale": LENGTH_SCALE,
            "runs": runs, "load_ms": round(load_ms), "rows": rows}


if __name__ == "__main__":
    import argparse
    import json
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--bench", action="store_true", required=True)
    ap.add_argument("--runs", type=int, default=5)
    print(json.dumps(bench(ap.parse_args().runs)))
