"""Time one YOLO frame on the board, for the writeup.

    python tools/yolo_timing.py [IMAGE] [--runs 20]

Copies IMAGE (default: Ultralytics' bus.jpg sample from the minifig project's venv,
which has people in it) to the board's /tmp, runs board/python/vision.py --bench
in the elf's container with the app's own Python, and writes
results/yolo_timing.json and results/yolo_timing.md. The image stays in /tmp on
the board; nothing from the camera is involved. Run it while no command is being
planned (the LLM idle), so the numbers are YOLO's alone.
"""
import argparse
import glob
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = "/app/.cache/.venv/bin/python"        # the app's venv inside the container (has onnxruntime)


def board():
    return subprocess.run(["bash", "-c", "source board/board_host.sh && echo $BOARD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()


def main():
    default = (glob.glob(str(Path.home() / "mini-fig-yolo/.venv/lib/python*/site-packages/ultralytics/assets/bus.jpg"))
               or [None])[0]
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("image", nargs="?", default=default)
    ap.add_argument("--runs", type=int, default=20)
    a = ap.parse_args()
    if not a.image:
        sys.exit("give an image with people in it")
    b = board()
    subprocess.run(["scp", "-q", a.image, f"{b}:/tmp/yolo_bench.jpg"], check=True)
    out = subprocess.run(["ssh", b, "docker cp /tmp/yolo_bench.jpg me193_elf-main-1:/tmp/yolo_bench.jpg && "
                          f"docker exec -w /app/python me193_elf-main-1 {PY} vision.py --bench /tmp/yolo_bench.jpg "
                          f"--runs {a.runs}"], capture_output=True, text=True, check=True).stdout
    r = json.loads(out.strip().splitlines()[-1])
    r["image"] = Path(a.image).name
    r["board"], r["when"] = b.split("@")[-1], datetime.now().astimezone().isoformat(timespec="seconds")
    (ROOT / "results" / "yolo_timing.json").write_text(json.dumps(r, indent=2) + "\n")
    lines = [f"# YOLO frame time on the board ({r['when']})", "",
             f"YOLOv8n (COCO, pretrained) as ONNX, {r['imgsz']}x{r['imgsz']} input, onnxruntime on the CPU "
             f"(4 Kryo-V2 cores, 2.0 GHz), one {r['frame']} frame of `{r['image']}`, {r['runs']} runs after one warm-up run.",
             "", "| threads | frame (median) | min | max | letterbox | inference | NMS | people found |",
             "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for t, v in r["threads"].items():
        lines.append(f"| {t} | {v['frame_ms_median']} ms | {v['frame_ms_min']} | {v['frame_ms_max']} | "
                     f"{v['pre_ms_median']} | {v['infer_ms_median']} | {v['post_ms_median']} | {len(v['people'])} |")
    (ROOT / "results" / "yolo_timing.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
