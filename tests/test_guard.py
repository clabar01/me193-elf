"""Offline tests for board/python/guard.py and speaker.py.  python tests/test_guard.py"""
import json
import math
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "board" / "python"))
import guard  # noqa: E402
import speaker  # noqa: E402

DT = 0.05     # imu_motion comes at 20 Hz
FLAT = (0.0, 0.0, 1.0)


def tilted(deg):
    r = math.radians(deg)
    return (math.sin(r), 0.0, math.cos(r))


class Feeder:
    def __init__(self, g):
        self.g, self.t, self.events = g, 0.0, []

    def run(self, seconds, a=FLAT, gxy=1.0, adev=0.01, moving=0):
        for _ in range(int(round(seconds / DT))):
            self.t += DT
            ev = self.g.feed(self.t, *a, gxy, adev, moving)
            if ev:
                self.events.append((round(self.t, 2), ev))
        return self


def armed():
    g = guard.Guard()
    g.arm()
    f = Feeder(g).run(1.0)          # reference measured
    assert g.ref is not None
    return g, f


def test_still_never_triggers():
    g, f = armed()
    f.run(30, a=tilted(5), gxy=3, adev=0.02)
    assert f.events == [] and g.count == 0


def test_tilt_jolt_rotation_trigger_once():
    for kw, word in ((dict(a=tilted(30)), "tilted"), (dict(adev=0.8), "jolt"), (dict(gxy=200), "rotated")):
        g, f = armed()
        f.run(1.0, **kw)
        assert len(f.events) == 1 and f.events[0][1][0] == "trigger" and word in f.events[0][1][1], (kw, f.events)
        assert g.alarming and g.count == 1


def test_servo_moving_and_settle_window_are_ignored():
    g, f = armed()
    f.run(2.0, gxy=150, adev=0.5, moving=1)                # a sweep's wobble
    f.run(guard.SETTLE_S - 0.1, gxy=150, adev=0.5)          # still settling
    assert f.events == []
    f.run(0.5, gxy=150, adev=0.5)                           # after the window: real
    assert f.events and f.events[0][1][0] == "trigger"


def test_alarm_until_still_for_5_s():
    g, f = armed()
    f.run(0.5, a=tilted(60), gxy=120)                       # picked up
    f.run(10, a=tilted(60), gxy=20, adev=0.1)               # held, moving around
    assert g.alarming
    f.run(3.0)                                              # put down, still 3 s
    f.run(0.1, gxy=40)                                      # nudged: the 5 s start again
    f.run(4.5)
    assert g.alarming
    f.run(1.0)
    assert not g.alarming and f.events[-1][1] == ("clear", "still")
    assert g.armed and g.count == 1
    f.run(0.5, adev=0.9)                                    # and it guards again
    assert g.alarming and g.count == 2


def test_put_down_somewhere_tilted_keeps_alarming():
    g, f = armed()
    f.run(0.5, a=tilted(45))
    f.run(10, a=tilted(45))                                 # still, but not back in place
    assert g.alarming


def test_disarm_and_not_armed():
    g, f = armed()
    f.run(0.5, adev=0.9)
    assert g.disarm() is True and not g.armed and not g.alarming
    f.run(2, adev=0.9, gxy=300, a=tilted(90))
    assert g.count == 1 and len(f.events) == 1
    g2 = guard.Guard(count=7)
    Feeder(g2).run(2, adev=0.9)
    assert g2.count == 7


def test_rearm_takes_a_new_reference():
    g, f = armed()
    g.disarm()
    f.run(1.0, a=tilted(40))                                # moved while disarmed
    g.arm()
    f.run(1.0, a=tilted(40))                                # new home
    f.run(5, a=tilted(45))
    assert f.events == []


def test_tilt_deg():
    assert abs(guard.tilt_deg(FLAT, tilted(20)) - 20) < 1e-6
    assert abs(guard.tilt_deg((0, 0, 2), (0, 0, 1))) < 1e-6
    assert guard.tilt_deg((0, 0, 0), FLAT) == 180.0


DUMP = [
    {"id": 30, "info": {"props": {"node.name": "alsa_output.platform.analog", "media.class": "Audio/Sink"}}},
    {"id": 41, "info": {"props": {"node.name": "bluez_input.AA_BB.0", "media.class": "Audio/Source"}}},
    {"id": 42, "info": {"props": {"node.name": "bluez_output.F8_DF_15_AA_BB_01.1", "media.class": "Audio/Sink",
                                  "node.description": "JBL Flip 5"}}},
    {"id": 43, "type": "PipeWire:Interface:Link"},
]


class FakeRun:
    def __init__(self, out=b"", rc=0, exc=None):
        self.out, self.rc, self.exc, self.calls = out, rc, exc, []

    def __call__(self, args, **kw):
        self.calls.append(args)
        if self.exc:
            raise self.exc
        return subprocess.CompletedProcess(args, self.rc, self.out, b"boom")


def test_speaker_find():
    assert speaker.bluetooth_outputs(DUMP) == [("bluez_output.F8_DF_15_AA_BB_01.1", "JBL Flip 5")]
    sp = speaker.Speaker(log=lambda m: None, runner=FakeRun(json.dumps(DUMP).encode()))
    assert sp.find() == {"connected": True, "node": "bluez_output.F8_DF_15_AA_BB_01.1",
                         "name": "JBL Flip 5", "error": None}
    none = speaker.Speaker(log=lambda m: None, runner=FakeRun(json.dumps(DUMP[:2]).encode())).find()
    assert none["connected"] is False and "no Bluetooth speaker" in none["error"]
    missing = speaker.Speaker(log=lambda m: None, runner=FakeRun(exc=FileNotFoundError("pw-dump"))).find()
    assert missing["connected"] is False and "PipeWire" in missing["error"]
    bad = speaker.Speaker(log=lambda m: None, runner=FakeRun(rc=1)).find()
    assert bad["connected"] is False


def test_speaker_play_skips_without_speaker():
    run = FakeRun(b"[]")
    sp = speaker.Speaker(log=lambda m: None, runner=run)
    assert sp.play("alarm.wav")["connected"] is False
    assert all(c[0] == "pw-dump" for c in run.calls)


def test_alarm_wav_exists():
    assert (speaker.SOUND_DIR / "alarm.wav").stat().st_size > 10000


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            n += 1
    print(f"{n} tests passed")
