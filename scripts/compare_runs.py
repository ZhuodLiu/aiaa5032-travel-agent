"""Paired comparison of two runs on the same tasks (proposal §6.3).

    python scripts/compare_runs.py runs/<A>/results.jsonl runs/<B>/results.jsonl [--metric valid]

Pairs (task_id, turn, repeat) present in both runs, reports the difference in
the metric (B - A) with a bootstrap confidence interval that resamples base
tasks (all turns and repeats of a task move together), and lists the tasks
on which the two runs disagree.
"""

from __future__ import annotations

import argparse
import json
import random
from collections import defaultdict
from pathlib import Path


def load(path: Path) -> dict[tuple[str, int, int], dict]:
    with path.open(encoding="utf-8") as f:
        return {(r["task_id"], r["turn"], r.get("repeat", 0)): r for r in map(json.loads, f)}


def value(r: dict, metric: str) -> float:
    if metric == "changed_slots":
        return float(len(r["changed_slots"]))
    return float(r[metric])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("a", type=Path)
    ap.add_argument("b", type=Path)
    ap.add_argument("--metric", default="valid", help="valid | official_pass | tool_calls | elapsed_s | changed_slots")
    ap.add_argument("--turns", choices=["all", "initial", "revisions"], default="all")
    ap.add_argument("--iterations", type=int, default=10_000)
    ap.add_argument("--seed", type=int, default=5032)
    args = ap.parse_args()

    a, b = load(args.a), load(args.b)
    keys = sorted(k for k in a.keys() & b.keys()
                  if args.turns == "all" or (k[1] == 0) == (args.turns == "initial"))
    keys = [k for k in keys if args.metric in a[k] and args.metric in b[k] or args.metric == "changed_slots"]
    if not keys:
        raise SystemExit("no paired records for this metric")
    by_task: dict[str, list[float]] = defaultdict(list)
    for k in keys:
        by_task[k[0]].append(value(b[k], args.metric) - value(a[k], args.metric))
    tasks = sorted(by_task)
    diffs = [d for t in tasks for d in by_task[t]]
    mean_a = sum(value(a[k], args.metric) for k in keys) / len(keys)
    mean_b = sum(value(b[k], args.metric) for k in keys) / len(keys)

    rng = random.Random(args.seed)
    boot = []
    for _ in range(args.iterations):
        sample = [d for t in rng.choices(tasks, k=len(tasks)) for d in by_task[t]]
        boot.append(sum(sample) / len(sample))
    boot.sort()
    lo, hi = boot[int(0.025 * len(boot))], boot[int(0.975 * len(boot)) - 1]

    print(f"metric: {args.metric} ({args.turns} turns), {len(keys)} paired records over {len(tasks)} tasks")
    print(f"A {args.a.parent.name}: {mean_a:.3f}")
    print(f"B {args.b.parent.name}: {mean_b:.3f}")
    print(f"B - A: {sum(diffs) / len(diffs):+.3f}  (95% bootstrap CI {lo:+.3f} .. {hi:+.3f})")
    flips = [(k, value(a[k], args.metric), value(b[k], args.metric)) for k in keys
             if value(a[k], args.metric) != value(b[k], args.metric)]
    if flips:
        print(f"{len(flips)} disagreeing records, e.g.:")
        for (task, turn, rep), va, vb in flips[:10]:
            print(f"  {task} turn {turn} repeat {rep}: A={va:g} B={vb:g}")


if __name__ == "__main__":
    main()
