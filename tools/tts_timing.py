"""Time the elf's voice (Piper TTS) on the board, for the writeup.

    python tools/tts_timing.py [--runs 5]

Runs board/python/voice.py --bench in the elf's container with the app's own
Python and settings (voice, pitch, speed): loads the voice once, then synthesizes
each typical reply --runs times after one warm-up. Writes results/tts_timing.json
and results/tts_timing.md. Run it with the elf idle (no command being planned,
/view off, not following): those share the CPU, and with the live view on the
same replies took about 3x as long.
"""
import argparse
import json
import subprocess
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = "/app/.cache/.venv/bin/python"


def board():
    return subprocess.run(["bash", "-c", "source board/board_host.sh && echo $BOARD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--runs", type=int, default=5)
    a = ap.parse_args()
    b = board()
    load = subprocess.run(["ssh", b, "cat /proc/loadavg"], capture_output=True, text=True, check=True).stdout.split()[0]
    out = subprocess.run(["ssh", b, f"docker exec -w /app/python me193_elf-main-1 {PY} voice.py --bench --runs {a.runs}"],
                         capture_output=True, text=True, check=True).stdout
    r = json.loads(out.strip().splitlines()[-1])
    r["when"] = datetime.now().astimezone().isoformat(timespec="seconds")
    r["load_avg_1min_before"] = float(load)
    (ROOT / "results" / "tts_timing.json").write_text(json.dumps(r, indent=1) + "\n")
    lines = [f"# Elf voice (Piper TTS) timing on the board ({r['when']})", "",
             f"Piper `{r['model']}` ({r['sample_rate']} Hz), length_scale {r['length_scale']}, played "
             f"{r['pitch']}x higher and faster (the elf pitch), onnxruntime on the CPU (4 cores), "
             f"{r['runs']} runs per reply after one warm-up, the elf idle (1-min load average before: "
             f"{r['load_avg_1min_before']}). Loading the voice: {r['load_ms']} ms (once, at startup).", "",
             "| reply | chars | synthesis (median) | min | max | speech as played | synthesis / speech |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for x in r["rows"]:
        lines.append(f"| {x['text']} | {x['chars']} | {x['synth_ms_median']} ms | {x['synth_ms_min']} | "
                     f"{x['synth_ms_max']} | {x['speech_s']} s | {x['real_time_factor']} |")
    (ROOT / "results" / "tts_timing.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
