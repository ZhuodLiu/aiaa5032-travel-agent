"""Compare dev initial rankings with expansion disabled and matched k."""

from __future__ import annotations

import argparse
import json
import statistics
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
from contracts.registry import build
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


def run(reference_path: Path) -> Path:
    report = json.loads(reference_path.read_text())
    split = ROOT / "data" / "splits" / SPLITS["dev"]
    tasks = json.loads(split.read_text())
    reference = {row["task_id"]: row["status"] for row in report["records"]}
    if report["split"] != split.name or set(reference) != {task["task_id"] for task in tasks}:
        raise ValueError("the full-candidate reference must cover the same complete dev split")

    rows = load_rows()
    db = TravelDB()
    directory = ROOT / "runs" / f"{datetime.now():%Y%m%d-%H%M%S-%f}-ranking-ablation"
    both = {}
    results = []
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
            for task in tasks:
                task_id = task["task_id"]
                row = rows[task["index"]]
                before = measured.selects, measured.rows_read
                session = harness.session(task_id, meta={"task": row})
                start = perf_counter()
                result = session.handle_turn(row["query"])
                elapsed_ms = (perf_counter() - start) * 1000
                candidates = session.state()["candidates"]
                candidate_count = sum(len(pool.ids) for pool in candidates.pools.values())
                selects = measured.selects - before[0]
                rows_read = measured.rows_read - before[1]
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

                record = turn_record(result, row["query"], 0)
                record.update(official_record(official_check(row, to_official(result.plan, db) if result.plan else [])))
                record.update(
                    arm=arm, k=k, config_hash=cfg["config_hash"], reference_status=reference[task_id],
                    sqlite_selects=selects, rows_read=rows_read,
                    eligible_rows=sum(pool.total_matching for pool in candidates.pools.values()),
                    candidates=candidate_count, harness_ms=round(elapsed_ms, 3),
                )
                group.append(record)
            measured.conn.close()
            results.extend(group)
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
                "sqlite_selects": sum(row["sqlite_selects"] for row in group),
                "rows_read": sum(row["rows_read"] for row in group),
                "eligible_rows": sum(row["eligible_rows"] for row in group),
                "candidates": sum(row["candidates"] for row in group),
                "median_harness_ms": round(statistics.median(row["harness_ms"] for row in group), 3),
            }

    summary = {
        "code_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "full_candidate_reference": str(reference_path),
        "split": split.name,
        "groups": stats,
    }
    with (directory / "results.jsonl").open("w", encoding="utf-8") as stream:
        for record in results:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    (directory / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return directory


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    args = parser.parse_args()
    path = run(args.reference)
    print((path / "summary.json").read_text(), end="")
    print(f"Results: {path}")


if __name__ == "__main__":
    main()
