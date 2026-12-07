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


def test_angle_for():
    assert vision.angle_for(0.5) == 90
    assert vision.angle_for(0.0, hfov=60, sign=1) == 120    # left edge: half the field of view
    assert vision.angle_for(1.0, hfov=60, sign=1) == 60
    assert vision.angle_for(0.25, hfov=60, sign=1) == 106   # atan(0.5 * tan 30) = 16.1 deg, not 15
    assert vision.angle_for(0.0, hfov=179, sign=1) == 180 and vision.angle_for(1.0, hfov=179, sign=1) == 0
    assert vision.TURN_SIGN == -1                           # set on the real elf
    assert vision.angle_for(0.2) < 90 < vision.angle_for(0.8)   # left of the picture -> smaller angle
    assert vision.angle_for(0.0, hfov=60) == 60


def test_x_for_inverts_angle_for():
    for sign in (1, -1):
        for x in (0.1, 0.3, 0.5, 0.7, 0.9):
            a = vision.angle_for(x, sign=sign)
            assert abs(vision.x_for(a, sign=sign) - x) < 0.02       # angle is rounded to 1 deg
    assert vision.x_for(0) is None and vision.x_for(180) is None    # outside the picture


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
