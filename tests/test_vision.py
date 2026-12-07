"""Offline tests for the pure parts of board/python/vision.py (no camera, numpy or ONNX)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "board" / "python"))
import vision  # noqa: E402


def P(x, w=0.1, h=0.3):
    return {"x": x, "y": 0.5, "w": w, "h": h, "conf": 0.9}


def test_where():
    assert [vision.where(x) for x in (0.0, 0.2, 0.34, 0.5, 0.66, 0.7, 1.0)] == \
        ["left", "left", "center", "center", "center", "right", "right"]


def test_follow_step():
    assert vision.TURN_SIGN == -1                                   # set on the real elf (after the servo swap)
    new, step = vision.follow_step(0.2, 90)
    assert new == 79 and abs(step + 10.8) < 1e-9                    # left of the picture -> smaller angle
    new, step = vision.follow_step(0.8, 90)
    assert new == 101 and abs(step - 10.8) < 1e-9                   # -1 * 0.6 * -0.3 * 60
    assert vision.follow_step(0.5, 120) == (120, 0.0)               # centered: no step
    assert vision.follow_step(0.45, 120) == (120, 0.0)              # inside the center band
    assert vision.follow_step(0.43, 120)[1] < 0                     # just outside it
    assert vision.follow_step(1.0, 175)[0] == 180                   # clamped
    assert vision.follow_step(0.0, 3)[0] == 0
    assert vision.follow_step(0.2, 90, sign=1)[0] == 101            # the sign is the only difference


def test_follow_converges_without_overshoot():
    """Simulated elf (the camera turns with it): people 30 deg off either way, and a
    real field of view from 40 to 78 deg while follow assumes HFOV_DEG."""
    s = vision.TURN_SIGN
    for true_hfov in (40, 60, 78):
        for person in (60.0, 120.0):
            servo = 90
            for n in range(12):
                x = 0.5 + s * (servo - person) / true_hfov          # where they appear in the picture
                new, step = vision.follow_step(x, servo)
                lo, hi = sorted((servo, person))
                assert lo - 1 <= new <= hi + 1, (true_hfov, person, n, servo, new)   # toward them, never past
                if step == 0:
                    break
                servo = new
            assert n <= 5, (true_hfov, person, n)                   # centered within a few steps
            assert abs(0.5 + s * (servo - person) / true_hfov - 0.5) < vision.CENTER_BAND + 0.01


def test_snapshot_drawn_and_saved(tmp_path=None):
    try:
        import cv2
        import numpy as np
    except ImportError:
        return                                                      # board-only deps: skip
    import tempfile
    folder = Path(tmp_path or tempfile.mkdtemp())
    frame = np.zeros((vision.HEIGHT, vision.WIDTH, 3), np.uint8)
    people = [dict(P(0.2), where="left"), dict(P(0.7, 0.3, 0.8), where="right")]
    for _ in range(3):
        path = vision.save_snapshot(frame, people, servo_deg=80, folder=folder, keep=2)
    img = cv2.imread(str(folder / "latest.jpg"))
    assert img.shape == frame.shape and img.any()                  # something was drawn
    assert path.exists() and len(list(folder.glob("snapshot-*.jpg"))) <= 2
    assert not frame.any()                                          # the frame itself is untouched


def test_biggest_and_summary():
    near, far = P(0.8, 0.3, 0.8), P(0.2, 0.1, 0.3)
    assert vision.biggest([far, near]) is near and vision.biggest([]) is None
    assert vision.summary([]) == "no people"
    assert vision.summary([P(0.9)]) == "1 person: right"
    assert vision.summary([near, far, P(0.5)]) == "3 people: left, center, right"


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            n += 1
    print(f"{n} tests passed")
