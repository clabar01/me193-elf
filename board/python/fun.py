"""Holiday extras, as exact fast paths (never the LLM): "sing" and the nice-list check.

Pure helpers here (text matching, name parsing, the verdict, the melody WAV) so
they can be tested without the board; main.py does the servo, matrix and sound.

The melody is the chorus of "Jingle Bells" (James Lord Pierpont, 1857: public
domain), generated here as bell-like tones, so no audio file is shipped.
"""
import math
import re
import wave
from array import array
from pathlib import Path

WAKE = "hey elfie"
SING_PHRASES = {"sing", "sing me a song", "sing me a holiday song", "/sing"}
NICE_PHRASES = {"have i been nice", "am i on the nice list"}
SING_LINE = "Jingle bells, jingle bells, jingle all the way!"
SING_MATRIX = "JINGLE BELLS"
NAME_MAX = 20
NAME_PREFIXES = [("my", "name", "is"), ("my", "names"), ("i", "am"), ("im",), ("it", "is"),
                 ("its", "me"), ("its",), ("this", "is"), ("call", "me")]   # apostrophes dropped

# Chorus, second ending (resolves on C): "Jingle bells, jingle bells, jingle all the
# way; oh what fun it is to ride in a one-horse open sleigh". (note, beats)
CHORUS = [("E5", 1), ("E5", 1), ("E5", 2),
          ("E5", 1), ("E5", 1), ("E5", 2),
          ("E5", 1), ("G5", 1), ("C5", 1.5), ("D5", 0.5),
          ("E5", 4),
          ("F5", 1), ("F5", 1), ("F5", 1.5), ("F5", 0.5),
          ("F5", 1), ("E5", 1), ("E5", 1), ("E5", 0.5), ("E5", 0.5),
          ("G5", 1), ("G5", 1), ("F5", 1), ("D5", 1),
          ("C5", 4)]
BEAT_S = 0.25               # 240 bpm: the 32 beats take 8 s
NOTE_HZ = {"C5": 523.25, "D5": 587.33, "E5": 659.25, "F5": 698.46, "G5": 783.99}


def normalize(text):
    """Lower case, punctuation to spaces, single spaces, no leading "hey elfie"."""
    t = " ".join(re.sub(r"[^a-z0-9/ ]+", " ", str(text).lower()).split())
    if t == WAKE or t.startswith(WAKE + " "):
        t = t[len(WAKE):].strip()
    return t


def is_sing(text):
    return normalize(text) in SING_PHRASES


def is_nice_question(text):
    return normalize(text) in NICE_PHRASES


def parse_name(text):
    """The name in a reply to "What's your name?", title-cased, or None if it isn't
    letters and spaces only, at most NAME_MAX characters. A leading "hey elfie" and
    "my name is", "I'm", "it's", ... are dropped first, and . , ! ? anywhere."""
    words = re.sub(r"[.,!?]+", " ", str(text)).split()
    key = [re.sub(r"[^a-z]", "", w.lower()) for w in words]
    if key[:2] == WAKE.split():
        words, key = words[2:], key[2:]
    for p in sorted(NAME_PREFIXES, key=len, reverse=True):
        if tuple(key[:len(p)]) == p and len(key) > len(p):
            words = words[len(p):]
            break
    name = " ".join(words)
    if not name or len(name) > NAME_MAX or not re.fullmatch(r"[A-Za-z ]+", name):
        return None
    return " ".join(w[:1].upper() + w[1:] for w in words)


def nice_verdict(name, last_alarm_age_s, window_s=600.0):
    """The answer: naughty if the guard alarm went off within window_s."""
    if last_alarm_age_s is not None and last_alarm_age_s <= window_s:
        return f"Uh oh... someone touched me! {name}, you're on the naughty list!"
    return f"Yes! {name} is on this year's nice list!"


def melody_samples(rate=22050, chorus=CHORUS, beat_s=BEAT_S, volume=0.35):
    """16-bit samples of the chorus as bell tones (a few harmonics, fast attack, decay)."""
    out = array("h")
    two_pi = 2 * math.pi
    for note, beats in chorus:
        f = NOTE_HZ[note]
        n = int(rate * beats * beat_s)
        attack, release = int(rate * 0.005), int(rate * 0.03)
        decay = 3.0 / max(beat_s * beats, 0.25)
        for i in range(n):
            t = i / rate
            env = math.exp(-decay * t)
            if i < attack:
                env *= i / attack
            if i > n - release:
                env *= max(0, n - i) / release
            s = (math.sin(two_pi * f * t) + 0.35 * math.sin(two_pi * 2 * f * t)
                 + 0.12 * math.sin(two_pi * 3.01 * f * t))
            out.append(int(32767 * volume * env * s / 1.47))
    return out


def write_melody_wav(path, rate=22050):
    """Write the chorus WAV (mono 16-bit); returns its length in seconds."""
    samples = melody_samples(rate)
    if samples.itemsize != 2:
        raise RuntimeError("16-bit samples expected")
    if array("h", [1]).tobytes() != b"\x01\x00":
        samples.byteswap()                  # WAV is little-endian
    path = Path(path)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.tobytes())
    return len(samples) / rate
