"""Offline tests for board/python/fun.py ("sing", the nice list) and cancellable playback."""
import sys
import tempfile
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "board" / "python"))

import fun                  # noqa: E402
from speaker import Speaker  # noqa: E402


def test_sing_phrases():
    for t in ("sing", "Sing!", "sing me a song", "Sing me a holiday song.", "hey elfie, sing", "/sing",
              "hey elfie sing for me", "Hi LV, sing a song", "elphie can you sing", "sing a song",
              "Elfy! Please sing us something", "hey elf, would you sing?"):
        assert fun.is_sing(t), t
    for t in ("singing", "hey elfie", "turn to 90", "show singer", "elfie"):
        assert not fun.is_sing(t), t


def test_nice_phrases():
    for t in ("have I been nice", "Have I been nice?", "am i on the nice list", "Hey Elfie, am I on the nice list?",
              "elfy have I been good this year", "hey elf, have I been naughty?", "Hi Elphie! Nice list check",
              "LV am I naughty or nice", "have I been good"):
        assert fun.is_nice_question(t), t
    for t in ("am i nice", "nice", "show nice", "good job", "hey elfie", "write Hi on the matrix"):
        assert not fun.is_nice_question(t), t


def test_greeting():
    assert fun.normalize("Hey Elfie, I've been good!") == "ive been good"
    assert fun.normalize("hi there elfy: sing") == "sing"
    assert fun.normalize("LV sing") == "sing"
    assert fun.normalize("hey") == ""
    assert fun.normalize("turn to 90") == "turn to 90"


def test_parse_name():
    cases = {"Ceci": "Ceci", "chris": "Chris", "my name is ceci labarge": "Ceci Labarge",
             "I'm Chris.": "Chris", "hey elfie, it's Ana Maria!": "Ana Maria", "Call me Santa": "Santa",
             "R2D2": None, "Jean-Luc": None, "": None, "   ": None, "a" * 21: None, "a" * 20: "A" + "a" * 19,
             "turn to 90": None, "go away": "Go Away", "/status": None,
             "Hi, I'm Ceci": "Ceci", "elfy it's Chris": "Chris", "hey LV, my name is Ana": "Ana"}
    for text, want in cases.items():
        assert fun.parse_name(text) == want, (text, fun.parse_name(text))


def test_verdict():
    assert fun.nice_verdict("Ceci", None) == "Yes! Ceci is on this year's nice list!"
    assert fun.nice_verdict("Ceci", 601) == "Yes! Ceci is on this year's nice list!"
    assert fun.nice_verdict("Ceci", 30) == "Uh oh... someone touched me! Ceci, you're on the naughty list!"


def test_melody_wav():
    path = Path(tempfile.gettempdir()) / "test_jingle.wav"
    seconds = fun.write_melody_wav(path, rate=8000)
    assert abs(seconds - 32 * fun.BEAT_S) < 0.01       # 32 beats
    with wave.open(str(path)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 8000)
        assert abs(w.getnframes() / 8000 - seconds) < 1e-6
    peak = max(abs(s) for s in fun.melody_samples(8000))
    assert 5000 < peak < 32767                          # audible, not clipped


class _Proc:
    """A fake pw-play that never ends by itself."""
    def __init__(self):
        self.returncode, self.stderr, self.killed = None, None, False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.killed, self.returncode = True, -15

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.terminate()


def test_play_file_stops():
    procs = []

    def popen(cmd, **kw):
        procs.append(_Proc())
        return procs[-1]

    sp = Speaker(log=lambda m: None, popen=popen)
    sp.find = lambda fresh=False: {"connected": True, "node": "bluez_output.X.1", "name": "JBL", "error": None}
    calls = []

    def should_stop():
        calls.append(1)
        return len(calls) >= 3
    assert sp.play_file("x.wav", timeout=5, should_stop=should_stop) is False
    assert procs[0].killed and len(calls) == 3
    sp.find = lambda fresh=False: {"connected": False, "node": None, "name": None, "error": "none"}
    assert sp.play_file("x.wav", should_stop=lambda: False) is False and len(procs) == 1


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            n += 1
    print(f"{n} tests passed")
