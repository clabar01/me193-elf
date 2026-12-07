# Elf voice (Piper TTS) timing on the board (2026-12-07T15:45:07-05:00)

Piper `en_US-amy-low.onnx` (16000 Hz), length_scale 1.26, played 1.45x higher and faster (the elf pitch), onnxruntime on the CPU (4 cores), 5 runs per reply after one warm-up, the elf idle (1-min load average before: 0.53). Loading the voice: 13780 ms (once, at startup).

| reply | chars | synthesis (median) | min | max | speech as played | synthesis / speech |
| --- | --- | --- | --- | --- | --- | --- |
| I am done | 9 | 419 ms | 411 | 431 | 0.79 s | 0.53 |
| My yaw is 42.3 | 14 | 923 ms | 895 | 955 | 1.96 s | 0.47 |
| I see 2 people: left, center | 28 | 1043 ms | 1010 | 1079 | 2.16 s | 0.48 |
| Sorry, I can only look from 0 to 180 | 36 | 1532 ms | 1457 | 1576 | 3.05 s | 0.5 |
| following for 60 seconds | 24 | 813 ms | 802 | 999 | 1.63 s | 0.5 |
