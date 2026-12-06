"""Guard-mode thresholds from recorded data: between "normal" and "picked up / shaken".

    python tools/guard_thresholds.py                       # reads results/guard_motion.csv
    python tools/guard_thresholds.py --md results/guard_thresholds.md

For every take in the CSV (tools/guard_record.py) it computes what guard.py would
see, sample by sample:
    tilt       angle of the accel vector from the take's first 0.5 s (its "armed" position)
    gxy_peak   x/y rotation rate peak, deg/s
    adev_peak  | |accel| - 1 g | peak, g
leaving out samples guard.py ignores: servo driven, or less than SETTLE_S after.
Normal takes (labels still, sweep) give the largest value each feature reaches
when nothing is wrong; event takes (pickup, shake) give, per take, the largest
value it reached. For each feature, the kind of event it separates best (pickups
for tilt, say; a shake barely tilts) sets it: the threshold goes at the geometric
mean of the normal maximum and that kind's smallest take maximum (half-way on a
log scale), or "can't separate" if no kind clears the normal level. An event only
has to trip one of the three, so the summary checks that every event take is caught.
"Still" limits (to end the alarm when set down) are 2x the normal still maximum.
It also reports how big the sweep's wobble is just after the servo stops, which
is why guard.py waits SETTLE_S.
"""
import argparse
import csv
import math
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "board" / "python"))
import guard  # noqa: E402

NORMAL = ("still", "sweep")
EVENTS = ("pickup", "shake")
FEATURES = ("tilt", "gxy_peak", "adev_peak")
UNITS = {"tilt": "deg", "gxy_peak": "deg/s", "adev_peak": "g"}


def takes(path):
    out = defaultdict(list)
    with Path(path).open() as f:
        for r in csv.DictReader(f):
            out[(r["label"], int(r["take"]))].append({k: float(v) for k, v in r.items() if k not in ("label", "take")})
    return out


def features(rows):
    """[(t, {feature: value}, guarded)] as guard.py would see them."""
    ref, start, quiet_until, out = [0.0, 0.0, 0.0], None, -1.0, []
    for r in rows:
        t, a = r["t"], (r["ax"], r["ay"], r["az"])
        if r["moving"]:
            quiet_until = t + guard.SETTLE_S
        guarded = not r["moving"] and t >= quiet_until
        if start is None and guarded:
            start = t
        if start is not None and t - start < guard.REF_S:
            ref = [s + v for s, v in zip(ref, a)]
            continue
        if start is None:
            continue
        out.append((t, {"tilt": guard.tilt_deg(a, ref), "gxy_peak": r["gxy_peak"], "adev_peak": r["adev_peak"]},
                    guarded, r["moving"]))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("csv", nargs="?", type=Path, default=REPO / "results" / "guard_motion.csv")
    ap.add_argument("--md", type=Path, help="also write the summary as Markdown here")
    args = ap.parse_args()
    data = takes(args.csv)
    per_take = {}
    settle_wobble = defaultdict(float)          # sweep: max in the SETTLE_S after the servo stops
    for key, rows in sorted(data.items()):
        f = features(rows)
        guarded = [x for _, x, g, _ in f if g]
        per_take[key] = {k: max((x[k] for x in guarded), default=0.0) for k in FEATURES}
        if key[0] == "sweep":
            for t, x, g, moving in f:
                if not g and not moving:
                    for k in FEATURES:
                        settle_wobble[k] = max(settle_wobble[k], x[k])

    lines = ["| take | label | tilt (deg) | gxy_peak (deg/s) | adev_peak (g) |", "| --- | --- | --- | --- | --- |"]
    for (label, take), m in sorted(per_take.items(), key=lambda kv: (kv[0][1])):
        lines.append(f"| {take} | {label} | {m['tilt']:.1f} | {m['gxy_peak']:.1f} | {m['adev_peak']:.3f} |")
    normal = {k: max((m[k] for (l, _), m in per_take.items() if l in NORMAL), default=None) for k in FEATURES}
    event, event_label = {}, {}
    for k in FEATURES:
        best = None
        for lab in EVENTS:
            vals = [m[k] for (l, _), m in per_take.items() if l == lab]
            if vals and (best is None or min(vals) > best[0]):
                best = (min(vals), lab)
        event[k], event_label[k] = best if best else (None, None)
    still = {k: max((m[k] for (l, _), m in per_take.items() if l == "still"), default=None) for k in FEATURES}
    lines += ["", "| feature | normal max | smallest event max (kind) | threshold |", "| --- | --- | --- | --- |"]
    thr = {}
    for k in FEATURES:
        n, e = normal[k], event[k]
        if n is None or e is None:
            thr[k] = None
            note = "need both normal and event takes"
        elif e <= n:
            thr[k] = None
            note = "can't separate (events don't clear the normal level)"
        else:
            thr[k] = math.sqrt(max(n, 1e-3) * e)
            note = f"{thr[k]:.3g} {UNITS[k]}"
        lines.append(f"| {k} | {n if n is None else f'{n:.3g}'} | "
                     f"{e if e is None else f'{e:.3g} ({event_label[k]})'} | {note} |")
    caught = []
    for (label, take), m in sorted(per_take.items()):
        if label in EVENTS:
            hit = [k for k in FEATURES if thr[k] is not None and m[k] > thr[k]]
            caught.append((label, take, hit))
    lines += ["", "Event takes caught by the thresholds above (any one feature is enough):"]
    lines += [f"- take {t} ({l}): {', '.join(h) if h else 'NOT CAUGHT'}" for l, t, h in caught]
    if settle_wobble:
        lines += ["", f"Sweep wobble in the {guard.SETTLE_S} s after each stop (ignored by guard): "
                  + ", ".join(f"{k} {settle_wobble[k]:.3g} {UNITS[k]}" for k in FEATURES)]
    if still["gxy_peak"] is not None:
        lines += ["", f"Still limits (2x the still takes): gxy_peak < {2 * still['gxy_peak']:.3g} deg/s, "
                  f"adev_peak < {2 * still['adev_peak']:.3g} g"]
    text = "\n".join(lines)
    print(text)
    if args.md:
        args.md.write_text(f"# Guard thresholds from {args.csv.name}\n\n{text}\n")
        print(f"\n-> {args.md}")


if __name__ == "__main__":
    main()
