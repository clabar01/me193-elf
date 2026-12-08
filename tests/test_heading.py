"""Offline tests for board/python/heading.py (reported yaw = 90 + IMU yaw, and /zero)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "board" / "python"))

import heading  # noqa: E402


def test_boot_is_90():
    assert heading.heading(0.0) == 90.0


def test_matches_turn_to():
    assert heading.heading(60.0) == 150.0       # turn to 150 from 90
    assert heading.heading(-90.0) == 0.0        # turn to 0
    assert heading.heading(90.0) == 180.0       # turn to 180


def test_wraps_0_360():
    assert heading.heading(-100.0) == 350.0
    assert heading.heading(300.0) == 30.0
    assert heading.heading(-90.04) == 0.0       # rounds to 360.0 -> 0.0
    assert heading.heading(720.0 + 10) == 100.0


def test_zero_aligns_to_servo():
    raw = 37.4                                  # elf was picked up and turned
    off = heading.zero_offset(raw, 120)
    assert heading.heading(raw, off) == 120.0
    assert heading.heading(raw + 30, off) == 150.0


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            n += 1
    print(f"{n} tests passed")
