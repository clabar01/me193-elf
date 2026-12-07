# YOLO frame time on the board (2026-12-06T21:55:32-05:00)

YOLOv8n (COCO, pretrained) as ONNX, 320x320 input, onnxruntime on the CPU (4 Kryo-V2 cores, 2.0 GHz), one 640x480 frame of `bus.jpg`, 20 runs after one warm-up run.

| threads | frame (median) | min | max | letterbox | inference | NMS | people found |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 516.0 ms | 513.6 | 520.7 | 8.4 | 506.3 | 1.4 | 3 |
| 2 | 295.9 ms | 295.0 | 329.4 | 8.4 | 286.0 | 1.4 | 3 |
| 4 | 224.9 ms | 222.7 | 230.5 | 8.3 | 215.2 | 1.4 | 3 |
