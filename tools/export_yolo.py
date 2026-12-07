"""Export the pretrained YOLOv8n (COCO, 80 classes) to ONNX at 320 px for the board.

    python tools/export_yolo.py [path/to/yolov8n.pt]

Needs ultralytics, onnx and onnxslim (the Mac, not the board). The default weights
are the ones the minifig project started from (~/mini-fig-yolo/yolov8n.pt). Writes
board/python/models/yolov8n-320.onnx, which deploy_board.sh copies to the board.
The board only needs onnxruntime: board/python/vision.py does the pre- and
post-processing itself (and keeps only class 0, person).
"""
import shutil
import sys
import tempfile
from pathlib import Path

from ultralytics import YOLO

IMGSZ = 320
src = Path(sys.argv[1] if len(sys.argv) > 1 else Path.home() / "mini-fig-yolo" / "yolov8n.pt")
out = Path(__file__).resolve().parent.parent / "board" / "python" / "models" / f"yolov8n-{IMGSZ}.onnx"
work = Path(tempfile.mkdtemp()) / src.name     # ultralytics writes next to the .pt
shutil.copy(src, work)
made = YOLO(str(work)).export(format="onnx", imgsz=IMGSZ, opset=12, simplify=True, dynamic=False)
out.parent.mkdir(parents=True, exist_ok=True)
shutil.move(made, out)
print(f"-> {out} ({out.stat().st_size / 1e6:.1f} MB)")
