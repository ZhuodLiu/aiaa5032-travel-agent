"""Compare initial rankings with expansion disabled and matched k (dev or eval)."""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Any

from run_experiment import ROOT, SPLITS, load_rows, official_record, turn_record
from run_retrieval_comparison import save_config

from common.config import load_config
from common.db import TravelDB
from common.official import official_check
from common.trace import read_trace
from contracts.registry import build
from modules.b_retrieval.eval_metrics import latency_summary, paired_bootstrap
from modules.d_harness import Harness
from modules.d_harness.official_format import to_official

KS = (10, 20, 40)
RETRIEVERS = {"baseline": "retrieval_mvp", "diverse": "retrieval_diverse"}


class MeasuredDB(TravelDB):
    """Count SELECTs and result rows read through B's candidate queries."""

    def __init__(self, path: Path):
        super().__init__(path)
        self.selects = 0
        self.rows_read = 0

    def query(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        rows = super().query(sql, params)
        self.selects += 1
        self.rows_read += len(rows)
        return rows


def resolve_split(split_arg: str | None, reference_report: dict[str, Any]) -> Path:
    if split_arg is None:
        return ROOT / "data" / "splits" / reference_report["split"]
    if split_arg in SPLITS:
        return ROOT / "data" / "splits" / SPLITS[split_arg]
    return Path(split_arg)


def run(reference_path: Path, split_arg: str | None = None) -> Path:
    report = json.loads(reference_path.read_text())
    split = resolve_split(split_arg, report)
    tasks = json.loads(split.read_text())
    reference = {row["task_id"]: row["status"] for row in report["records"]}
    if report["split"] != split.name or set(reference) != {task["task_id"] for task in tasks}:
        raise ValueError(f"the full-candidate reference must cover the same complete split ({split.name})")

    rows = load_rows()
    db = TravelDB()
    directory = ROOT / "runs" / f"{datetime.now():%Y%m%d-%H%M%S-%f}-{split.stem}-ranking-ablation"
    both = {}
    results = []
    by_k_arm: dict[tuple[int, str], list[dict[str, Any]]] = {}
    stats = {}
    for k in KS:
        for arm, retriever in RETRIEVERS.items():
            name = f"b_ranking_{arm}_k{k}"
            cfg = load_config("b_ranking_diverse")
            cfg["modules"]["retriever"] = retriever
            cfg["params"]["retriever"]["k"] = k
            cfg = save_config(cfg, directory, name)
            harness = Harness(cfg, db=db, trace_dir=directory / "traces", run_id=name)
            measured = MeasuredDB(db.path)
            harness.b = build("retriever", retriever, db=measured, **cfg["params"]["retriever"])
            group = []
            warm_ms_list: list[float] = []
            warm_hits = 0
            for task in tasks:
                task_id = task["task_id"]
                row = rows[task["index"]]
                harness.b.clear_cache()
                harness.b.reset_stats()
                before = measured.selects, measured.rows_read
                session = harness.session(task_id, meta={"task": row})
                start = perf_counter()
                result = session.handle_turn(row["query"])
                elapsed_ms = (perf_counter() - start) * 1000.0
                cold_stats = dict(harness.b.stats)
                candidates = session.state()["candidates"]
                spec = session.state()["spec"]
                selects = measured.selects - before[0]
                rows_read = measured.rows_read - before[1]

                # Separate warm-cache measurement on the same spec without touching cold counts.
                warm_before = (measured.selects, harness.b.stats["cache_hits"])
                t_warm = perf_counter()
                harness.b.retrieve(spec, k)
                warm_ms = (perf_counter() - t_warm) * 1000.0
                if measured.selects != warm_before[0]:
                    raise RuntimeError(f"warm-cache retrieve issued unexpected SQLite query for {task_id}")
                warm_hits += harness.b.stats["cache_hits"] - warm_before[1]
                warm_ms_list.append(warm_ms)

                candidate_count = sum(len(pool.ids) for pool in candidates.pools.values())
                size_and_inputs = (
                    selects, rows_read,
                    {key: (len(pool.ids), pool.total_matching, pool.filters) for key, pool in candidates.pools.items()},
                )
                if result.budget.expansions:
                    raise RuntimeError(f"expansion occurred in ranking ablation for {task_id}")
                if arm == "baseline":
                    both[k, task_id] = size_and_inputs
                elif both[k, task_id] != size_and_inputs:
                    raise RuntimeError(f"ranking changed the candidate budget or data input for {task_id}")

                events = read_trace(session.trace_path)
                solver_ms = sum(
                    float(e["data"].get("solver_time_ms") or 0.0) for e in events if e["kind"] == "solve"
                )
                record = turn_record(result, row["query"], 0)
                record.update(official_record(official_check(row, to_official(result.plan, db) if result.plan else [])))
                record.update(
                    arm=arm, k=k, config_hash=cfg["config_hash"], reference_status=reference[task_id],
                    sqlite_selects=selects, rows_read=rows_read,
                    cache_hits_cold=cold_stats["cache_hits"],
                    cache_misses_cold=cold_stats["cache_misses"],
                    retrieve_cold_ms=round(cold_stats["retrieve_ms"], 3),
                    retrieve_warm_ms=round(warm_ms, 3),
                    solver_ms=round(solver_ms, 3),
                    eligible_rows=sum(pool.total_matching for pool in candidates.pools.values()),
                    candidates=candidate_count, harness_ms=round(elapsed_ms, 3),
                )
                group.append(record)
            measured.conn.close()
            results.extend(group)
            by_k_arm[k, arm] = group
            feasible = [row for row in group if row["reference_status"] == "feasible"]
            preserved = sum(row["valid"] and row["official_pass"] for row in feasible)
            stats[name] = {
                "k": k,
                "arm": arm,
                "config_hash": cfg["config_hash"],
                "tasks": len(group),
                "validator_passes": sum(row["valid"] for row in group),
                "official_passes": sum(row["official_pass"] for row in group),
                "reference_feasible": len(feasible),
                "reference_feasible_preserved": preserved,
                "feasibility_preservation_rate": round(preserved / len(feasible), 4) if feasible else None,
                "sqlite_selects": sum(row["sqlite_selects"] for row in group),
                "rows_read": sum(row["rows_read"] for row in group),
                "eligible_rows": sum(row["eligible_rows"] for row in group),
                "candidates": sum(row["candidates"] for row in group),
                "cold_cache_misses": sum(row["cache_misses_cold"] for row in group),
                "warm_cache_hits": warm_hits,
                "latency_ms": {
                    "retrieve_cold": latency_summary([row["retrieve_cold_ms"] for row in group]),
                    "retrieve_warm": latency_summary(warm_ms_list),
                    "solver": latency_summary([row["solver_ms"] for row in group]),
                    "harness": latency_summary([row["harness_ms"] for row in group]),
                },
            }

    paired = {}
    for k in KS:
        base_group = by_k_arm[k, "baseline"]
        div_group = by_k_arm[k, "diverse"]
        paired[f"diverse_vs_baseline_k{k}"] = {
            "both_validators_pass": paired_bootstrap(
                base_group, div_group, lambda r: float(bool(r["valid"] and r["official_pass"])),
            ),
            "validator_pass": paired_bootstrap(base_group, div_group, lambda r: float(bool(r["valid"]))),
            "official_pass": paired_bootstrap(base_group, div_group, lambda r: float(bool(r["official_pass"]))),
        }

    summary = {
        "code_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "full_candidate_reference": str(reference_path),
        "split": split.name,
        "groups": stats,
        "paired_comparisons": paired,
    }
    with (directory / "results.jsonl").open("w", encoding="utf-8") as stream:
        for record in results:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    (directory / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return directory


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--split", default=None, help="dev | eval | path (defaults to reference split)")
    args = parser.parse_args()
    path = run(args.reference, split_arg=args.split)
    print((path / "summary.json").read_text(), end="")
    print(f"Results: {path}")


if __name__ == "__main__":
    main()
