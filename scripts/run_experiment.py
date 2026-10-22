"""Run one harness configuration over a task split, optionally with scripted
revision turns, and summarise. Every task gets a hash-chained trace.

    python scripts/run_experiment.py --config full --split dev --official
    python scripts/run_experiment.py --config full --split dev --scenarios data/splits/revisions_smoke.json

Outputs runs/<run_id>/results.jsonl (one line per turn) and summary.json.
With --official, every turn-0 plan is also scored by TravelPlanner's own
evaluator, and the validator/official agreement table is printed.
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from collections import Counter
from pathlib import Path
from typing import Any

from common.config import load_config
from common.db import TravelDB
from modules.d_harness import Harness
from modules.d_harness.official_format import to_official

ROOT = Path(__file__).resolve().parents[1]
SPLITS = {"dev": "three_day_dev.json", "eval": "three_day_eval.json"}


def load_rows() -> list[dict[str, Any]]:
    with (ROOT / "data" / "travelplanner" / "validation.jsonl").open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def turn_record(res: Any, turn_text: str) -> dict[str, Any]:
    v = res.validation
    return {
        "task_id": res.task_id, "turn": res.turn, "text": turn_text, "outcome": res.outcome,
        "verdict": v.verdict if v else None, "cost": v.recomputed_cost if v else None,
        "failed_checks": sorted({c.check for c in v.failures()}) if v else [],
        "changed_slots": res.changed_slots, "message": res.message, "failure_kind": res.extras.get("kind"),
        "tool_calls": res.budget.tool_calls, "repair_rounds": res.budget.repair_rounds,
        "expansions": res.budget.expansions, "elapsed_s": res.budget.elapsed_s, "trace": res.trace_path,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="full")
    ap.add_argument("--split", default="dev", help="dev | eval | path to a split json")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--scenarios", type=Path, default=None, help="revision turns per task_id")
    ap.add_argument("--official", action="store_true", help="also score turn-0 plans with the official evaluator")
    args = ap.parse_args()

    cfg = load_config(args.config)
    split_path = Path(args.split) if args.split not in SPLITS else ROOT / "data" / "splits" / SPLITS[args.split]
    tasks = json.loads(split_path.read_text())[: args.limit]
    scenarios = json.loads(args.scenarios.read_text()) if args.scenarios else {}
    rows = load_rows()
    db = TravelDB()
    run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{cfg['name']}"
    out_dir = ROOT / "runs" / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    harness = Harness(cfg, db=db, trace_dir=ROOT / "runs" / "traces", run_id=run_id)
    official_check = None
    if args.official:
        from common.official import official_check  # loads the official CSVs (~10 s)

    records: list[dict[str, Any]] = []
    for i, t in enumerate(tasks, 1):
        row = rows[t["index"]]
        session = harness.session(t["task_id"], meta={"task": row})
        res = session.handle_turn(row["query"])
        rec = turn_record(res, row["query"])
        rec["level"] = t["level"]
        if official_check is not None:
            off = official_check(row, to_official(res.plan, db) if res.plan else [])
            rec["official_pass"] = off["pass"]
            rec["official_failed"] = sorted(
                k for part in ("commonsense", "hard") for k, v in (off[part] or {}).items() if v[0] is False
            ) + ([off["error"]] if off["error"] else [])
        records.append(rec)
        for turn in scenarios.get(t["task_id"], []):
            records.append(turn_record(session.handle_turn(turn["text"], meta={"revision": turn["ops"]}), turn["text"]))
        print(f"[{i}/{len(tasks)}] {t['task_id']} {rec['outcome']:8s} {rec['message'][:90]}")

    with (out_dir / "results.jsonl").open("w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    summary = summarize(records)
    summary.update({"config": cfg["name"], "config_hash": cfg["config_hash"], "split": str(split_path.name),
                    "n_tasks": len(tasks)})
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"results: {out_dir}")


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    def rate(xs: list[bool]) -> float | None:
        return round(sum(xs) / len(xs), 3) if xs else None

    first = [r for r in records if r["turn"] == 0]
    later = [r for r in records if r["turn"] > 0]
    s: dict[str, Any] = {
        "turn0_success": rate([r["outcome"] == "success" for r in first]),
        "turn0_failure_kinds": dict(Counter(r["failure_kind"] for r in first if r["outcome"] == "failure")),
        "revision_turns": len(later),
        "revision_success": rate([r["outcome"] == "success" for r in later]),
        "revision_changed_slots_mean": round(statistics.mean(len(r["changed_slots"]) for r in later
                                                             if r["outcome"] == "success"), 2)
        if any(r["outcome"] == "success" for r in later) else None,
        "tool_calls_mean": round(statistics.mean(r["tool_calls"] for r in records), 2) if records else None,
        "elapsed_s_mean": round(statistics.mean(r["elapsed_s"] for r in records), 3) if records else None,
    }
    scored = [r for r in first if "official_pass" in r]
    if scored:
        ours = [r["outcome"] == "success" for r in scored]
        off = [r["official_pass"] for r in scored]
        s["official_pass_rate"] = rate(off)
        s["agreement"] = rate([a == b for a, b in zip(ours, off, strict=True)])
        s["confusion"] = {
            "both_pass": sum(a and b for a, b in zip(ours, off, strict=True)),
            "validator_pass_official_fail": sum(a and not b for a, b in zip(ours, off, strict=True)),
            "validator_fail_official_pass": sum(b and not a for a, b in zip(ours, off, strict=True)),
            "both_fail": sum(not a and not b for a, b in zip(ours, off, strict=True)),
        }
        s["official_failed_checks"] = dict(Counter(k for r in scored for k in r.get("official_failed", [])))
    return s


if __name__ == "__main__":
    main()
