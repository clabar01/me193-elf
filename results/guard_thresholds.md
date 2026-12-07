# Guard thresholds from guard_motion.csv

| take | label | tilt (deg) | gxy_peak (deg/s) | adev_peak (g) |
| --- | --- | --- | --- | --- |
| 1 | still | 0.3 | 2.6 | 0.025 |
| 2 | sweep | 0.7 | 4.5 | 0.028 |
| 3 | pickup | 33.5 | 142.8 | 0.973 |
| 4 | shake | 23.1 | 79.4 | 0.356 |

| feature | normal max | smallest event max (kind) | threshold |
| --- | --- | --- | --- |
| tilt | 0.709 | 33.5 (pickup) | 4.88 deg |
| gxy_peak | 4.46 | 143 (pickup) | 25.2 deg/s |
| adev_peak | 0.0282 | 0.973 (pickup) | 0.166 g |

Event takes caught by the thresholds above (any one feature is enough):
- take 3 (pickup): tilt, gxy_peak, adev_peak
- take 4 (shake): tilt, gxy_peak, adev_peak

Sweep wobble in the 0.5 s after each stop (ignored by guard): tilt 0.333 deg, gxy_peak 2.61 deg/s, adev_peak 0.024 g

Still limits (2x the still takes): gxy_peak < 5.26 deg/s, adev_peak < 0.05 g
