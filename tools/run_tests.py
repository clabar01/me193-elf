"""Run the planner test commands against a llama-server and write a CSV.

Uses the board's own planner (board/python/planner.py: same prompt, schema and
validator as the elf), so a pass here means the elf would make the same plan
with that model.

    python tools/run_tests.py --url http://127.0.0.1:8081 --label qwen0.5b
    python tools/run_tests.py --url http://airfour.local:8081 --label board-qwen   # later

Writes results/<label>.csv (one row per command: pass/fail, why, the time
split into prompt reading / plan writing / other, token counts, the raw model
output and the validated plan) and prints a summary by category. One warm-up
command runs first and is not counted, so the system prompt is already cached,
as it is on the board after the elf's own warm-up.

--board-rates READ,WRITE (tokens/s measured on the board, e.g. 16,10.4 for
Qwen 0.5B or 6.9,3.9 for Llama 1B) adds est_board_ms: what each command would
take on the board, from the token counts, so a Mac run predicts board latency.
"""
import argparse
import csv
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "board" / "python"))
import planner  # noqa: E402


def norm_text(s):
    return str(s).strip().rstrip(".!?").strip().casefold()


def compare(expected, plan):
    """None if the validated plan matches the expected steps, else why not."""
    got = plan["steps"]
    if [s["skill"] for s in got] != [s["skill"] for s in expected]:
        return f"skills {[s['skill'] for s in got]} != {[s['skill'] for s in expected]}"
    for i, (e, g) in enumerate(zip(expected, got)):
        for key, want in e.items():
            if key == "skill":
                continue
            have = g.get(key)
            if key == "text" and norm_text(have) != norm_text(want):
                return f"step {i + 1} text {have!r} != {want!r}"
            if key == "topic" and have != want:
                return f"step {i + 1} topic {have!r} != {want!r}"
            if key == "include" and set(have or []) != set(want):
                return f"step {i + 1} include {have} != {want}"
            if key not in ("text", "topic", "include") and have != want:
                return f"step {i + 1} {key} {have!r} != {want!r}"
    return None


def main():
    ap = argparse.ArgumentParser(description="Run tests/commands.yaml against a llama-server.")
    ap.add_argument("--url", default="http://127.0.0.1:8081", help="llama-server base URL")
    ap.add_argument("--label", required=True, help="name for this run, e.g. the model (CSV name)")
    ap.add_argument("--tests", type=Path, default=REPO / "tests" / "commands.yaml")
    ap.add_argument("--out", type=Path, default=None, help="CSV path (default results/<label>.csv)")
    ap.add_argument("--only", default=None, help="run only tests whose id contains this")
    ap.add_argument("--board-rates", default=None, metavar="READ,WRITE",
                    help="board prompt/generation tokens per second, e.g. 16,10.4")
    args = ap.parse_args()

    tests = yaml.safe_load(args.tests.read_text())
    if args.only:
        tests = [t for t in tests if args.only in t["id"]]
    out = args.out or REPO / "results" / f"{args.label}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)

    rates = tuple(float(x) for x in args.board_rates.split(",")) if args.board_rates else None

    def board_ms(info):
        if not rates or info.get("prompt_tokens") is None:
            return None
        return round(1000 * (info["prompt_tokens"] / rates[0] + info["predicted_tokens"] / rates[1]))

    try:
        w = planner.warm(args.url)               # caches the system prompt, like the elf at startup
    except planner.LLMError as e:
        sys.exit(f"llama-server not reachable: {e}")
    cold = w["prompt_tokens"] + (w["cached_tokens"] or 0)
    print(f"warm-up: full prompt {cold} tokens, read in {w['prompt_ms']} ms"
          + (f" (board est. {cold / rates[0]:.1f} s)" if rates else ""))

    rows = []
    for t in tests:
        try:
            raw, info = planner.ask_llm(t["command"], args.url)
        except planner.LLMError as e:
            raw, info = "", {}
            print(f"{t['id']}: LLM error {e}", file=sys.stderr)
        plan = planner.validate(raw, t["command"])
        why = compare(t["expect"], plan)
        # Would it pass without the checks that use the command (words from the
        # command, named topics)? Tells model skill apart from validator help.
        alone = compare(t["expect"], planner.validate(raw)) is None
        rows.append({
            "label": args.label, "id": t["id"], "category": t["category"], "command": t["command"],
            "pass": why is None, "why": why or "", "pass_without_command_checks": alone,
            "latency_ms": info.get("latency_ms"), "prompt_ms": info.get("prompt_ms"),
            "predict_ms": info.get("predict_ms"), "overhead_ms": info.get("overhead_ms"),
            "prompt_tokens": info.get("prompt_tokens"), "cached_tokens": info.get("cached_tokens"),
            "predicted_tokens": info.get("predicted_tokens"), "est_board_ms": board_ms(info),
            "expected": json.dumps(t["expect"]), "raw_output": raw, "plan": json.dumps(plan),
        })
        mark = "PASS" if why is None else "FAIL"
        print(f"{mark} {info.get('latency_ms')!s:>6} ms (read {info.get('prompt_tokens')!s:>3} tok, "
              f"wrote {info.get('predicted_tokens')!s:>3})  {t['id']:<18} {why or ''}", flush=True)

    with out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    by_cat = defaultdict(list)
    for r in rows:
        by_cat[r["category"]].append(r)
    print(f"\n{args.label}: {sum(r['pass'] for r in rows)}/{len(rows)} passed "
          f"({sum(r['pass_without_command_checks'] for r in rows)} without the command checks)  -> {out}")
    for cat, rs in by_cat.items():
        print(f"  {cat:<13} {sum(r['pass'] for r in rs)}/{len(rs)}")
    med = lambda k: statistics.median([r[k] for r in rows if r[k] is not None] or [0])
    mx = lambda k: max([r[k] for r in rows if r[k] is not None] or [0])
    print(f"  median: total {med('latency_ms'):.0f} ms = read {med('prompt_ms'):.0f} + "
          f"write {med('predict_ms'):.0f} + other {med('overhead_ms'):.0f} (max total {mx('latency_ms')})")
    print(f"  median tokens: read {med('prompt_tokens'):.0f} (+{med('cached_tokens'):.0f} cached), "
          f"wrote {med('predicted_tokens'):.0f} (max {mx('predicted_tokens')})")
    if rates:
        print(f"  board estimate: median {med('est_board_ms') / 1000:.1f} s, max {mx('est_board_ms') / 1000:.1f} s")


if __name__ == "__main__":
    main()
