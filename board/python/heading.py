"""Heading in servo terms: the yaw the elf reports, on the same scale as turn_to.

The sketch's IMU yaw is relative to where the elf faced at boot (0 there, CCW
positive looking down). The elf boots facing forward with the servo at 90, so
the reported yaw is 90 + that, wrapped to 0..360: "turn to 150" then "what's
your yaw?" answers ~150. "/zero" moves the offset so the reported yaw equals
the servo's current angle (after the elf is moved or set up again).
"""

BOOT_OFFSET_DEG = 90.0      # servo angle at boot = reported yaw when the IMU yaw is 0


def wrap360(deg):
    """deg in 0..360 (never 360.0 after rounding to 0.1)."""
    return round(deg % 360.0, 1) % 360.0


def heading(raw_yaw, offset=BOOT_OFFSET_DEG):
    """Reported yaw (0..360) from the IMU's boot-relative yaw."""
    return wrap360(offset + raw_yaw)


def zero_offset(raw_yaw, servo_deg):
    """The offset that makes heading(raw_yaw) == servo_deg."""
    return servo_deg - raw_yaw
