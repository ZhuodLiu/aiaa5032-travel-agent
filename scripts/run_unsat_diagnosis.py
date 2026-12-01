"""Diagnostic run on data/splits/unsat_seed.json (bounded exhaustion & zero relaxation)."""

from __future__ import annotations

import argparse
import json
import subprocess
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from run_experiment import ROOT, turn_record
from run_full_candidate_precheck import solve as z3_solve
from run_full_candidate_precheck import task_row
from run_retrieval_comparison import save_config

from common.config import load_config
from common.db import TravelDB
from common.trace import verify_chain
from contracts.interfaces import TaskContext
from contracts.registry import build
from modules.d_harness import Harness


def run(args: argparse.Namespace) -> Path:
    split = Path(args.split) if args.split != "unsat" else ROOT / "data" / "splits" / "unsat_seed.json"
    tasks = json.loads(split.read_text())[: args.limit]
    db = TravelDB()
    oracle = build("constraint_manager", "oracle", db=db)

    cfg = load_config(args.config)
    if args.k is not None:
        cfg["params"]["retriever"]["k"] = args.k
    directory = ROOT / "runs" / f"{datetime.now():%Y%m%d-%H%M%S-%f}-unsat-diagnosis"
    cfg = save_config(cfg, directory, "b_unsat_diagnosis")
    harness = Harness(cfg, db=db, trace_dir=directory / "traces", run_id="unsat_diagnosis")

    records: list[dict[str, Any]] = []
    for task in tasks:
        row, _ = task_row(task, None)
        task_id = task["task_id"]
        spec = oracle.update(row["query"], None, TaskContext(task_id=task_id, turn=0, meta={"task": row})).spec
        z3_answer, _ = z3_solve(db, spec, args.timeout_ms)

        if hasattr(harness.b, "clear_cache"):
            harness.b.clear_cache()

        if z3_answer["status"] == "unsupported":
            candidates = harness.b.retrieve(spec, harness.k)
            rec = {
                "task_id": task_id,
                "turn": 0,
                "outcome": "unsupported",
                "valid": False,
                "failure_kind": "unsupported_constraint",
                "message": z3_answer.get("reason", "unsupported constraint"),
                "route": [spec.trip.org, spec.trip.dest],
                "budget_usd": spec.budget(),
                "local_constraint": task.get("local_constraint"),
                "z3_reference_status": z3_answer["status"],
                "z3_reason": z3_answer.get("reason"),
            }
        else:
            session = harness.session(task_id, meta={"task": row})
            result = session.handle_turn(row["query"])
            if not verify_chain(session.trace_path):
                raise RuntimeError(f"trace verification failed for {session.trace_path}")
            candidates = session.state().get("candidates")
            rec = turn_record(result, row["query"], 0)
            rec.update(
                route=[spec.trip.org, spec.trip.dest],
                budget_usd=spec.budget(),
                local_constraint=task.get("local_constraint"),
                z3_reference_status=z3_answer["status"],
                z3_reason=z3_answer.get("reason"),
            )

        pool_coverage = {}
        if candidates is not None:
            for key, pool in candidates.pools.items():
                pool_coverage[key] = {
                    "delivered": len(pool.ids),
                    "total_matching": pool.total_matching,
                    "exhausted": pool.exhausted,
                    "filters": pool.filters,
                }
        empty_pools = [k for k, v in pool_coverage.items() if v["total_matching"] == 0]
        all_exhausted = bool(pool_coverage) and all(v["exhausted"] for v in pool_coverage.values())
        rec.update(
            empty_pools=empty_pools,
            all_pools_exhausted=all_exhausted,
            pool_coverage=pool_coverage,
        )
        records.append(rec)

    proven = [r for r in records if r["z3_reference_status"] == "proven_infeasible"]
    false_passes_on_proven = sum(bool(r["valid"]) for r in proven)
    if false_passes_on_proven:
        raise RuntimeError("retriever/harness produced a valid pass on a Z3-proven-infeasible case")

    version = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    summary: dict[str, Any] = {
        "code_commit": version,
        "split": split.name,
        "config": cfg["name"],
        "config_hash": cfg["config_hash"],
        "initial_k": cfg["params"]["retriever"]["k"],
        "n_tasks": len(records),
        "z3_reference_counts": dict(Counter(r["z3_reference_status"] for r in records)),
        "harness_outcome_counts": dict(Counter(r["outcome"] for r in records)),
        "harness_failure_kinds": dict(Counter(r["failure_kind"] for r in records if r["outcome"] == "failure")),
        "false_passes_on_proven_infeasible": false_passes_on_proven,
        "proven_infeasible_with_empty_pool": sum(bool(r["empty_pools"]) for r in proven),
        "proven_infeasible_all_pools_exhausted": sum(bool(r["all_pools_exhausted"]) for r in proven),
        "records": records,
    }
    (directory / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return directory


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="b_retrieval_dev_review")
    parser.add_argument("--split", default="unsat")
    parser.add_argument("--k", type=int, default=None)
    parser.add_argument("--timeout-ms", type=int, default=15_000)
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()
    directory = run(args)
    data = json.loads((directory / "summary.json").read_text())
    compact = {k: v for k, v in data.items() if k != "records"}
    print(json.dumps(compact, indent=2, ensure_ascii=False))
    print(f"Results: {directory}")


if __name__ == "__main__":
    main()
