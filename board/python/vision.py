"""The elf's eyes: grab a webcam frame and find people with YOLOv8n, on the board.

Used by main.py for look(), follow(), /snapshot and the live view. Nothing here
sends images anywhere: frames live only in this process's memory, except a
snapshot (a JPEG on the board) and jpeg() for the live view (view.py, local
network only, while it is on).

Camera: the webcam is mounted on the elf and turns with it (on the board's USB
through a powered hub). It is opened like the finger lock's
board_camera.py: OpenCV V4L2, YUYV, 640x480, auto exposure given time to settle.
Unlike the lock, exposure is not locked afterwards: the lock had to match its
training images, while a pretrained person detector copes with whatever auto
exposure picks. The board's own /dev/video0 and video1 are its video encoder and
decoder (qcom-venus), so the first other capture device that delivers a frame is
used (ELF_CAMERA=/dev/videoN to force one).

Model: the pretrained COCO YOLOv8n from the minifig project, exported to ONNX at
320x320 (tools/export_yolo.py) and run with onnxruntime on the CPU. Only class 0
(person) is kept. Pre-processing (letterbox) and post-processing (score
threshold, NMS in numpy) are here, so the board needs no ultralytics or torch.

Geometry: x is a box's horizontal center, 0 at the left edge of the image, 1 at
the right. Because the camera turns with the elf, x says where a person is
relative to where the elf faces now, not in the room; so follow is a closed
loop of small relative steps (follow_step):
    new_angle = servo + TURN_SIGN * FOLLOW_K * (0.5 - x) * HFOV_DEG
clamped to 0..180, and no step at all while |x - 0.5| < CENTER_BAND. FOLLOW_K
(0.6) goes a bit over half way per step, so it never overshoots unless the
camera's real field of view is under FOLLOW_K * HFOV_DEG = 36 deg (webcams are
~55-78); the next frame corrects the rest. With single-jump moves a step costs
only ~0.6 s (YOLO, jump, settle), so a person 25 deg off is centered in about
3 steps. CENTER_BAND 0.06 = within ~3.6 deg of the center line; the smallest
step outside it is ~2 deg, still a clean jump.
TURN_SIGN = -1 from the real elf (2026-12-07, after the servo swap): with +1, a
person on the left of the picture made the elf turn so they left the frame, so
a person on the left (x < 0.5) now DEcreases the angle. (+1 had matched "turn to
150 turns left" with the earlier servo. An earlier absolute mapping, angle = 90
+ bearing, assumed a camera fixed on the base and sent the elf back to 90 once
it faced you.)

Debug snapshot (main.py "/snapshot"): draw() puts the person boxes, each one's
x and the step follow would take from the current servo angle, and the center
band onto a frame, and save_snapshot() writes it as a JPEG in
SNAPSHOT_DIR on the board (the app's snapshots/ folder). It is never sent
anywhere; copy it off the board with scp.

The pure functions (where, follow_step, biggest, summary) need nothing but the
standard library, so tests run without numpy, OpenCV or onnxruntime.

    python3 vision.py --bench IMAGE [--runs N]   timing on the board (JSON)
"""
import glob
import math
import os
import re
import statistics
import threading
import time
from pathlib import Path

MODEL = Path(__file__).resolve().parent / "models" / "yolov8n-320.onnx"
IMGSZ = 320                 # model input, square
CONF = 0.40                 # person score threshold
IOU = 0.45                  # NMS overlap
PERSON = 0                  # COCO class id
WIDTH, HEIGHT = 640, 480    # camera frame
SETTLE_S = 1.0              # after opening: let auto exposure settle
HFOV_DEG = 60.0             # webcam's horizontal field of view (check it: README)
TURN_SIGN = -1              # -1: person on the left of the picture -> smaller angle (tested on the elf, see above)
FOLLOW_K = 0.6              # fraction of the person's offset turned per step
CENTER_BAND = 0.06          # |x - 0.5| below this: centered, don't move (~3.6 deg)
SNAPSHOT_DIR = Path(__file__).resolve().parent.parent / "snapshots"    # on the board: ~/ArduinoApps/me193_elf/snapshots
SNAPSHOT_KEEP = 20          # older snapshots are deleted
THREADS = 4                 # onnxruntime threads (all 4 cores; YOLO never runs while the LLM generates)


# ---------- pure functions ----------

def where(x):
    """left / center / right, by thirds of the picture."""
    return "left" if x < 1 / 3 else "right" if x > 2 / 3 else "center"


def follow_step(x, servo, k=FOLLOW_K, hfov=HFOV_DEG, band=CENTER_BAND, sign=TURN_SIGN):
    """One closed-loop step: (new servo angle, step in degrees before clamping).
    Inside the center band: (servo, 0.0)."""
    off = 0.5 - x
    if abs(off) < band:
        return servo, 0.0
    step = sign * k * off * hfov
    return int(round(max(0.0, min(180.0, servo + step)))), step


def biggest(people):
    """The person with the largest box (most likely the nearest), or None."""
    return max(people, key=lambda p: p["w"] * p["h"], default=None)


def summary(people):
    """'2 people: left, center' / '1 person: right' / 'no people', left to right."""
    if not people:
        return "no people"
    spots = ", ".join(where(p["x"]) for p in sorted(people, key=lambda p: p["x"]))
    n = len(people)
    return f"{n} {'person' if n == 1 else 'people'}: {spots}"


# ---------- camera ----------

class CameraError(RuntimeError):
    pass


def _devices():
    """Capture devices, minus the board's video encoder/decoder."""
    forced = os.environ.get("ELF_CAMERA")
    if forced:
        return [forced]
    found = []
    for p in sorted(glob.glob("/sys/class/video4linux/video*"), key=lambda s: int(re.sub(r"\D", "", s) or 0)):
        try:
            name = Path(p, "name").read_text().strip()
        except OSError:
            name = ""
        if "venus" not in name.lower():
            found.append(f"/dev/{Path(p).name}")
    return found


def open_camera(log=print):
    """(cap, device). Raises CameraError if no webcam gives a frame."""
    import cv2
    tried = []
    for dev in _devices():
        cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
        if not cap.isOpened():
            tried.append(f"{dev}: can't open")
            continue
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"YUYV"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, WIDTH)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, HEIGHT)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 3)      # V4L2: 3 = auto
        ok, frame = cap.read()
        if not ok or frame is None:
            cap.release()
            tried.append(f"{dev}: no frames")
            continue
        end = time.monotonic() + SETTLE_S
        while time.monotonic() < end:
            cap.read()
        log(f"camera {dev}: {frame.shape[1]}x{frame.shape[0]}")
        return cap, dev
    raise CameraError("no webcam found" + (f" ({'; '.join(tried)})" if tried else
                                          " (no capture device: is the USB hub powered and plugged in?)"))


# ---------- detector ----------

def letterbox(frame, size=IMGSZ):
    """BGR frame -> (1x3xSxS float blob, scale, pad_x, pad_y), keeping the aspect ratio."""
    import cv2
    import numpy as np
    h, w = frame.shape[:2]
    scale = min(size / w, size / h)
    nw, nh = int(round(w * scale)), int(round(h * scale))
    px, py = (size - nw) // 2, (size - nh) // 2
    canvas = np.full((size, size, 3), 114, np.uint8)
    canvas[py:py + nh, px:px + nw] = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_LINEAR)
    blob = canvas[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0
    return np.ascontiguousarray(blob), scale, px, py


def nms(xywh, scores, iou=IOU):
    """Greedy non-maximum suppression: indexes of the boxes kept, best first.
    (The board's OpenCV has no dnn module, so no cv2.dnn.NMSBoxes.)"""
    import numpy as np
    x1, y1 = xywh[:, 0], xywh[:, 1]
    x2, y2 = x1 + xywh[:, 2], y1 + xywh[:, 3]
    area = xywh[:, 2] * xywh[:, 3]
    order, keep = np.argsort(-scores), []
    while order.size:
        i, rest = order[0], order[1:]
        keep.append(int(i))
        iw = np.clip(np.minimum(x2[i], x2[rest]) - np.maximum(x1[i], x1[rest]), 0, None)
        ih = np.clip(np.minimum(y2[i], y2[rest]) - np.maximum(y1[i], y1[rest]), 0, None)
        inter = iw * ih
        order = rest[inter / (area[i] + area[rest] - inter + 1e-9) <= iou]
    return keep


def people_from_output(out, scale, px, py, width, height, conf=CONF, iou=IOU):
    """YOLOv8 output (1, 84, N) -> people [{x, y, w, h, conf}] as fractions of the frame."""
    import numpy as np
    pred = out[0]
    scores = pred[4 + PERSON]
    keep = scores > conf
    if not keep.any():
        return []
    cx, cy, bw, bh = (pred[i][keep] for i in range(4))
    s = scores[keep]
    x1 = (cx - bw / 2 - px) / scale
    y1 = (cy - bh / 2 - py) / scale
    w, h = bw / scale, bh / scale
    boxes = [[float(a), float(b), float(c), float(d)] for a, b, c, d in zip(x1, y1, w, h)]
    people = []
    for i in nms(np.stack([x1, y1, w, h], axis=1), s, iou):
        bx, by, bw_, bh_ = boxes[i]
        x0, x1_ = max(0.0, bx), min(float(width), bx + bw_)
        y0, y1_ = max(0.0, by), min(float(height), by + bh_)
        people.append({"x": round((x0 + x1_) / 2 / width, 3), "y": round((y0 + y1_) / 2 / height, 3),
                       "w": round((x1_ - x0) / width, 3), "h": round((y1_ - y0) / height, 3),
                       "conf": round(float(s[i]), 2)})
    return sorted(people, key=lambda p: p["x"])


class Detector:
    def __init__(self, model=MODEL, threads=THREADS):
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(model), opts, providers=["CPUExecutionProvider"])
        self.input = self.session.get_inputs()[0].name

    def detect(self, frame):
        """(people, timing {pre_ms, infer_ms, post_ms})."""
        t0 = time.perf_counter()
        blob, scale, px, py = letterbox(frame)
        t1 = time.perf_counter()
        out = self.session.run(None, {self.input: blob})[0]
        t2 = time.perf_counter()
        people = people_from_output(out, scale, px, py, frame.shape[1], frame.shape[0])
        t3 = time.perf_counter()
        ms = lambda a, b: round((b - a) * 1000, 1)
        return people, {"pre_ms": ms(t0, t1), "infer_ms": ms(t1, t2), "post_ms": ms(t2, t3)}


class Eyes:
    """Camera + detector, shared by look() and follow() (one frame at a time)."""

    def __init__(self, log=print):
        self.log = log
        self.lock = threading.Lock()
        self.detector = None
        self.cap = None
        self.device = None

    def _ensure(self):
        if self.detector is None:
            t = time.perf_counter()
            self.detector = Detector()
            self.log(f"YOLO loaded in {(time.perf_counter() - t) * 1000:.0f} ms ({MODEL.name}, {THREADS} threads)")
        if self.cap is None:
            self.cap, self.device = open_camera(self.log)

    def look(self, keep_open=False, with_frame=False, drop=1):
        """One fresh frame -> {count, people, summary, device, timing}. Raises CameraError.
        with_frame: return (result, frame) instead, for a snapshot.
        drop: buffered frames thrown away first (more after the servo moved, so the
        frame used was taken after it stopped)."""
        with self.lock:
            t0 = time.perf_counter()
            try:
                self._ensure()
                t1 = time.perf_counter()
                for _ in range(drop):
                    self.cap.grab()                 # drop frames waiting in the buffer
                ok, frame = self.cap.read()
                if not ok or frame is None:
                    self._close()
                    raise CameraError(f"{self.device} stopped giving frames")
                t2 = time.perf_counter()
                people, timing = self.detector.detect(frame)
                if not with_frame:
                    del frame
            finally:
                if not keep_open:
                    self._close()
            timing.update(open_ms=round((t1 - t0) * 1000), grab_ms=round((t2 - t1) * 1000, 1),
                          total_ms=round((time.perf_counter() - t0) * 1000))
            for p in people:
                p["where"] = where(p["x"])
            res = {"count": len(people), "people": people, "summary": summary(people),
                   "device": self.device, "timing": timing}
            return (res, frame) if with_frame else res

    def _close(self):
        if self.cap is not None:
            self.cap.release()
        self.cap = None

    def close(self):
        with self.lock:
            self._close()


# ---------- debug snapshot (stays on the board) ----------

def draw(frame, people, servo_deg=None, note=None):
    """Copy of frame with what follow sees and decides drawn on it (note: a line at the bottom)."""
    import cv2
    img = frame.copy()
    h, w = img.shape[:2]
    font, aa = cv2.FONT_HERSHEY_SIMPLEX, cv2.LINE_AA

    def text(s, org, color, scale=0.5):
        """Text with a dark outline, moved so all of it stays inside the image."""
        (tw, th), _ = cv2.getTextSize(s, font, scale, 1)
        x, y = min(max(2, org[0]), w - tw - 2), min(max(th + 2, org[1]), h - 3)
        cv2.putText(img, s, (x, y), font, scale, (0, 0, 0), 3, aa)
        cv2.putText(img, s, (x, y), font, scale, color, 1, aa)

    cv2.line(img, (w // 2, 0), (w // 2, h), (200, 200, 200), 1, aa)     # where the elf faces
    for bx in (0.5 - CENTER_BAND, 0.5 + CENTER_BAND):                    # no step inside the band
        cv2.line(img, (int(bx * w), 44), (int(bx * w), h), (255, 200, 0), 1, aa)
    for i in (1, 2):                                                     # left / center / right
        cv2.line(img, (w * i // 3, h - 12), (w * i // 3, h), (200, 200, 200), 1)
    target = biggest(people)
    for p in people:
        color = (0, 255, 0) if p is target else (0, 200, 255)
        x0, y0 = int((p["x"] - p["w"] / 2) * w), int((p["y"] - p["h"] / 2) * h)
        x1, y1 = int((p["x"] + p["w"] / 2) * w), int((p["y"] + p["h"] / 2) * h)
        cv2.rectangle(img, (x0, y0), (x1, y1), color, 2)
        cv2.line(img, (int(p["x"] * w), y0), (int(p["x"] * w), y1), color, 1, aa)
        new, step = follow_step(p["x"], servo_deg if servo_deg is not None else 90)
        text(f"x={p['x']:.2f}" + (" TARGET" if p is target else ""), (x0, y0 - 24), color)
        text(f"step {step:+.1f}" + (f" -> {new}" if servo_deg is not None else ""), (x0, y0 - 6), color)
        text(f"{p['where']}, conf {p['conf']:.2f}", (x0 + 4, y1 - 6), color, 0.45)
    cv2.rectangle(img, (0, 0), (w, 44), (0, 0, 0), -1)                   # header band
    text(f"{summary(people)}   {time.strftime('%Y-%m-%d %H:%M:%S')}   (camera image as captured, not mirrored)",
         (6, 17), (255, 255, 255), 0.45)
    text(f"servo now {servo_deg}; step = {TURN_SIGN:+d} * {FOLLOW_K:g} * (0.5 - x) * {HFOV_DEG:g}, "
         f"none inside the blue band (|x - 0.5| < {CENTER_BAND:g})", (6, 37), (255, 255, 255), 0.45)
    if note:
        cv2.rectangle(img, (0, h - 24), (w, h), (0, 0, 0), -1)
        text(note, (6, h - 7), (0, 255, 255), 0.5)
    return img


def jpeg(img, quality=70):
    """Encoded JPEG bytes (for the live view; never saved or sent off the local network)."""
    import cv2
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValueError("JPEG encoding failed")
    return buf.tobytes()


def save_snapshot(frame, people, servo_deg=None, folder=SNAPSHOT_DIR, keep=SNAPSHOT_KEEP):
    """Draw and save as folder/snapshot-<time>.jpg and folder/latest.jpg; returns the first path."""
    import cv2
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    img = draw(frame, people, servo_deg)
    path = folder / f"snapshot-{time.strftime('%Y%m%d-%H%M%S')}.jpg"
    for p in (path, folder / "latest.jpg"):
        if not cv2.imwrite(str(p), img, [cv2.IMWRITE_JPEG_QUALITY, 85]):
            raise OSError(f"can't write {p}")
    for old in sorted(folder.glob("snapshot-*.jpg"))[:-keep]:
        old.unlink(missing_ok=True)
    return path


def bench(image, runs=20):
    """Detector timing on one image, for 1, 2 and 4 threads (JSON-able dict)."""
    import cv2
    frame = cv2.imread(str(image))
    if frame is None:
        raise SystemExit(f"can't read {image}")
    frame = cv2.resize(frame, (WIDTH, HEIGHT))      # the camera's frame size
    result = {"image": Path(image).name, "frame": f"{WIDTH}x{HEIGHT}", "imgsz": IMGSZ, "runs": runs,
              "model": MODEL.name, "threads": {}}
    for threads in (1, 2, 4):
        t = time.perf_counter()
        det = Detector(threads=threads)
        load_ms = (time.perf_counter() - t) * 1000
        det.detect(frame)                           # first run is slower (allocations)
        rows = [det.detect(frame) for _ in range(runs)]
        col = lambda k: [r[1][k] for r in rows]
        total = [a + b + c for a, b, c in zip(col("pre_ms"), col("infer_ms"), col("post_ms"))]
        result["threads"][threads] = {
            "load_ms": round(load_ms), "people": rows[-1][0],
            **{f"{k}_median": round(statistics.median(col(k)), 1) for k in ("pre_ms", "infer_ms", "post_ms")},
            "frame_ms_median": round(statistics.median(total), 1),
            "frame_ms_min": round(min(total), 1), "frame_ms_max": round(max(total), 1),
        }
    return result


if __name__ == "__main__":
    import argparse
    import json
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--bench", metavar="IMAGE", required=True)
    ap.add_argument("--runs", type=int, default=20)
    a = ap.parse_args()
    print(json.dumps(bench(a.bench, a.runs)))
