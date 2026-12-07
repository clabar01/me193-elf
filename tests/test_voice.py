"""Offline tests for board/python/voice.py (a stub stands in for Piper; no audio)."""
import sys
import threading
import time
import types
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "board" / "python"))

# Stub piper_tts: synthesize() records whether the CPU lock was held.
LOCK = threading.Lock()
SEEN = []


class _Chunk:
    audio_int16_bytes = b"\x00\x01" * 1600            # 0.1 s at 16 kHz


class _Voice:
    config = types.SimpleNamespace(sample_rate=16000)

    def synthesize(self, text, cfg):
        SEEN.append((text, LOCK.locked(), cfg.length_scale))
        return [_Chunk()]


stub = types.ModuleType("piper_tts")
stub.PiperVoice = types.SimpleNamespace(load=lambda path: _Voice())
stub.SynthesisConfig = lambda length_scale=None: types.SimpleNamespace(length_scale=length_scale)
sys.modules["piper_tts"] = stub

import voice  # noqa: E402


class FakeSpeaker:
    def __init__(self, connected=True):
        self.connected, self.played = connected, []

    def find(self):
        return {"connected": self.connected}

    def play_file(self, path, timeout=10):
        with wave.open(str(path)) as w:
            self.played.append(w.getframerate())
        return True


def wait_for(cond, s=3.0):
    end = time.monotonic() + s
    while time.monotonic() < end and not cond():
        time.sleep(0.02)
    return cond()


def test_speakable():
    assert voice.speakable("following for 60 s") == "following for 60 seconds"
    assert voice.speakable("turned 45 deg") == "turned 45 degrees"
    assert voice.speakable("view on: http://192.168.1.185:7000/ (local)") == "view on: the link in my reply (local)"
    assert voice.speakable("x=0.31 -> 96") == "x=0.31 to 96"
    assert voice.speakable("  ") == ""
    long = voice.speakable("word " * 60)
    assert len(long) <= voice.MAX_CHARS + 20 and long.endswith("and so on")


def test_speaks_with_the_cpu_lock_and_the_elf_pitch():
    SEEN.clear()
    spk = FakeSpeaker()
    v = voice.ElfVoice(spk, LOCK, log=lambda *a: None)
    assert wait_for(lambda: v.status()["ready"])
    v.say("I see 2 people: left, center")
    assert wait_for(lambda: spk.played)
    text, locked, length = SEEN[-1]
    assert text == "I see 2 people: left, center" and locked and length == voice.LENGTH_SCALE
    assert spk.played[-1] == int(16000 * voice.PITCH)          # played higher and faster
    assert not LOCK.locked()                                    # released before playing
    assert v.status()["last"]["text"] == text


def test_waits_for_the_llm():
    SEEN.clear()
    spk = FakeSpeaker()
    v = voice.ElfVoice(spk, LOCK, log=lambda *a: None)
    assert wait_for(lambda: v.status()["ready"])
    with LOCK:                                                  # the LLM is generating
        v.say("I am done")
        time.sleep(0.3)
        assert not SEEN                                         # nothing synthesized meanwhile
    assert wait_for(lambda: spk.played)


def test_no_speaker_no_synthesis_and_stop_clears():
    SEEN.clear()
    v = voice.ElfVoice(FakeSpeaker(connected=False), LOCK, log=lambda *a: None)
    assert wait_for(lambda: v.status()["ready"])
    v.say("hello")
    time.sleep(0.3)
    assert not SEEN
    with LOCK:                                                  # queue up behind a busy CPU
        for t in ("a", "b", "c"):
            v.say(t)
        v.clear()
        assert v.status()["queued"] == 0


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            n += 1
    print(f"{n} tests passed")
