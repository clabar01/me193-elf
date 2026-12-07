"""Guard mode: notice when someone picks up, tilts or shakes the elf.

Pure logic, no Bridge or MQTT, so tests/test_guard.py can feed it samples.
main.py feeds it every imu_motion message from the sketch (20 Hz):
    ax, ay, az   accel in g, averaged over the 50 ms window (sensor axes)
    gxy_peak     largest x/y rotation rate in the window, deg/s
    adev_peak    largest | |accel| - 1 g | in the window, g
    moving       1 while the servo is being driven

The servo turns the elf about its vertical axis. That doesn't change which way
gravity points in the sensor's frame (no tilt), but starting and stopping
wobbles the disc. So guard ignores everything while the servo moves and for
SETTLE_S after it stops.

Armed (and not in that quiet window) it triggers when any of:
    tilt      the accel direction moves more than TILT_DEG from where it was
              when armed (the average over the first REF_S of quiet samples)
    jolt      adev_peak > ADEV_G: |accel| far from 1 g (lifted, dropped, shaken)
    rotation  gxy_peak > GXY_DPS: spinning about x or y (tipped, shaken)
It keeps alarming until disarm(), or until the elf has been back within TILT_DEG
of the armed position and still (gxy_peak < STILL_GXY_DPS and adev_peak <
STILL_ADEV_G) for STILL_S. Then it stays armed and watches again.

THRESHOLDS: set from recorded data (results/guard_motion.csv, made with
tools/guard_record.py; tools/guard_thresholds.py puts each one between what a
normal sweep and sitting still produce and what pickups and shakes produce).
"""
import math

TILT_DEG = 20.0         # from the request; normal 0.7 deg, pickups 14-34 (the gyro catches the 14)
ADEV_G = 0.06           # still/sweep peak 0.028 g; moderate shakes 0.08-0.12, pickups 0.65-0.97
GXY_DPS = 12.0          # still/sweep peak 4.5 deg/s; lightest shake 15.9, pickups 125-143
STILL_ADEV_G = 0.05     # "still" when set back down: still take peaks 0.025 g (2x)
STILL_GXY_DPS = 8.0     # still take peaks 2.6 deg/s (3x)
SETTLE_S = 0.5          # ignore this long after the servo stops
REF_S = 0.5             # average this long after arming for the reference tilt
STILL_S = 5.0           # set down and still this long: the alarm stops


def tilt_deg(a, b):
    """Angle between two accel vectors, degrees."""
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    if na < 1e-6 or nb < 1e-6:
        return 180.0
    c = sum(x * y for x, y in zip(a, b)) / (na * nb)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


class Guard:
    def __init__(self, count=0):
        self.armed = False
        self.alarming = False
        self.count = count              # naughty_count: every trigger, ever
        self.ref = None                 # reference accel direction, or None while measuring
        self._ref_sum = [0.0, 0.0, 0.0]
        self._ref_start = None
        self._quiet_until = 0.0
        self._still_since = None
        self.last = {}                  # last features, for /status and the log

    def arm(self):
        """Start guarding; the reference tilt is measured from the next quiet samples."""
        self.armed, self.alarming = True, False
        self.ref, self._ref_sum, self._ref_start, self._still_since = None, [0.0, 0.0, 0.0], None, None

    def disarm(self):
        """Stop guarding. Returns True if it was alarming."""
        was = self.alarming
        self.armed = self.alarming = False
        self.ref, self._still_since = None, None
        return was

    def feed(self, t, ax, ay, az, gxy_peak, adev_peak, moving):
        """One imu_motion sample at time t (s). Returns None, ("trigger", reason)
        or ("clear", "still")."""
        a = (ax, ay, az)
        if moving:
            self._quiet_until = t + SETTLE_S
            self._still_since = None
            return None
        if t < self._quiet_until or not self.armed:
            self._still_since = None
            return None
        if self.ref is None:                        # measuring the armed position
            if self._ref_start is None:
                self._ref_start = t
            self._ref_sum = [s + v for s, v in zip(self._ref_sum, a)]
            if t - self._ref_start >= REF_S:
                self.ref = tuple(self._ref_sum)
            return None
        tilt = tilt_deg(a, self.ref)
        self.last = {"tilt_deg": round(tilt, 1), "gxy_peak_dps": round(gxy_peak, 1),
                     "adev_peak_g": round(adev_peak, 3)}
        if not self.alarming:
            reasons = []
            if tilt > TILT_DEG:
                reasons.append(f"tilted {tilt:.0f} deg")
            if adev_peak > ADEV_G:
                reasons.append(f"jolt {adev_peak:.2f} g")
            if gxy_peak > GXY_DPS:
                reasons.append(f"rotated {gxy_peak:.0f} deg/s")
            if reasons:
                self.alarming = True
                self.count += 1
                self._still_since = None
                return ("trigger", ", ".join(reasons))
            return None
        still = tilt <= TILT_DEG and gxy_peak < STILL_GXY_DPS and adev_peak < STILL_ADEV_G
        if not still:
            self._still_since = None
            return None
        if self._still_since is None:
            self._still_since = t
        if t - self._still_since >= STILL_S:
            self.alarming = False
            self._still_since = None
            return ("clear", "still")
        return None
