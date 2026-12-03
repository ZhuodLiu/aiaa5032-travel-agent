"""Compare B's three retrieval strategies on matched inputs (dev or eval)."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import time
from collections import defaultdict
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from run_experiment import ROOT, SPLITS, load_rows, official_record, summarize, turn_record

from common.config import load_config
from common.db import TravelDB
from common.trace import read_trace, verify_chain
from contracts.registry import build
from contracts.schemas import TurnResult
from modules.b_retrieval.eval_metrics import (
    budget_curve,
    categorize_failures,
    latency_summary,
    paired_bootstrap,
)
from modules.d_harness import Harness, Session
from modules.d_harness.official_format import to_official

STRATEGIES = ("fixed", "targeted", "broad")
SEED_FIELDS = ("turn", "history", "spec", "candidates", "accepted_plan")


class MeasuredDB(TravelDB):
    """Count physical SQLite SELECTs and rows read through B's queries."""

    def __init__(self, path: Path):
        super().__init__(path)
        self.selects = 0
        self.rows_read = 0

    def query(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        rows = super().query(sql, params)
        self.selects += 1
        self.rows_read += len(rows)
        return rows


def save_config(cfg: dict, directory: Path, name: str) -> dict:
    snapshot = deepcopy(cfg)
    snapshot.pop("config_hash", None)
    snapshot["name"] = name
    path = directory / f"{name}.yaml"
    directory.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(snapshot, sort_keys=False), encoding="utf-8")
    return load_config(path)


def paired_session(harness: Harness, task_id: str, row: dict, seed: dict | None) -> Session:
    session = harness.session(task_id, meta={"task": row})
    if seed is not None:
        session.graph.update_state(session.config, deepcopy(seed), as_node="finish")
        seeded = session.state()
        if any(seeded[key] != seed[key] for key in SEED_FIELDS):
            raise RuntimeError(f"checkpoint replay changed the shared inputs for {task_id}")
    return session


def audit_trace(session: Session, limits: dict[str, int]) -> dict[str, Any]:
    if not verify_chain(session.trace_path):
        raise RuntimeError(f"trace verification failed for {session.trace_path}")
    events = read_trace(session.trace_path)
    spec = next(event["data"]["spec"] for event in events if event["kind"] == "parse")
    initial = next((event["data"]["candidates"] for event in events if event["kind"] == "retrieve"), None)
    expected = {key: pool["ids"][:] for key, pool in initial["pools"].items()} if initial else {}
    rounds = [event["data"] for event in events if event["kind"] == "expand"]
    solver_ms = sum(float(event["data"].get("solver_time_ms") or 0.0) for event in events if event["kind"] == "solve")
    queries = 0
    added = 0
    for expansion in rounds:
        pages = expansion["pages"]
        if [page["target"] for page in pages] != expansion["targets"] or len(pages) > limits["pages_per_round"]:
            raise RuntimeError(f"invalid expansion pages for {session.trace_path}")
        for page in pages:
            queries += 1
            target, ids = page["target"], page["added_ids"]
            if len(ids) > target["k"] or target["k"] > limits["page_size"]:
                raise RuntimeError(f"page exceeded the record cap for {session.trace_path}")
            pool = expected[target["pool_key"]]
            if set(ids).intersection(pool) or len(ids) != len(set(ids)):
                raise RuntimeError(f"page included repeated records for {session.trace_path}")
            pool.extend(ids)
            added += len(ids)

    final = session.state().get("candidates")
    if initial is not None and {key: pool.ids for key, pool in final.pools.items()} != expected:
        raise RuntimeError(f"candidate lists changed outside the logged pages for {session.trace_path}")
    if len(rounds) > limits["rounds"] or queries > limits["queries"] or added > limits["new_records"]:
        raise RuntimeError(f"expansion exceeded the shared budget for {session.trace_path}")

    final_candidates = sum(len(pool.ids) for pool in final.pools.values()) if final is not None else 0
    return {
        "spec": spec,
        "initial": initial,
        "query_pages": queries,
        "new_records": added,
        "rounds": len(rounds),
        "solver_ms": round(solver_ms, 3),
        "final_candidates": final_candidates,
    }


def resolve_split(split_arg: str) -> Path:
    if split_arg in SPLITS:
        return ROOT / "data" / "splits" / SPLITS[split_arg]
    return Path(split_arg)


def _budget_caps(max_new_records: int, page_size: int) -> list[int]:
    step = max(1, page_size)
    caps = list(range(0, max_new_records + 1, step))
    if caps[-1] != max_new_records:
        caps.append(max_new_records)
    return caps


def run(args: argparse.Namespace) -> Path:
    db = TravelDB()
    rows = load_rows()
    split = resolve_split(args.split)
    tasks = json.loads(split.read_text())[: args.limit]
    scenarios = json.loads(args.scenarios.read_text()) if args.scenarios else {}
    reference_status: dict[str, str] = {}
    if args.reference is not None:
        ref_report = json.loads(args.reference.read_text())
        if ref_report["split"] != split.name:
            raise ValueError(f"reference split {ref_report['split']} does not match {split.name}")
        reference_status = {row["task_id"]: row["status"] for row in ref_report["records"]}

    cfg = load_config(args.config)
    k = args.k if args.k is not None else cfg["params"]["retriever"]["k"]
    cfg["params"]["retriever"]["k"] = k
    policy = cfg["params"]["policy"]
    rounds = cfg["budget"]["max_expansions"]
    limits = {
        "rounds": rounds,
        "pages_per_round": policy["pages_per_round"],
        "page_size": policy["page_size"],
        "queries": rounds * policy["pages_per_round"],
        "new_records": rounds * policy["pages_per_round"] * policy["page_size"],
    }
    directory = ROOT / "runs" / f"{datetime.now():%Y%m%d-%H%M%S-%f}-{split.stem}-b_retrieval_comparison-k{k}"
    reference_cfg = load_config("b_retrieval_mvp")
    reference_cfg["params"]["retriever"]["k"] = k
    reference_cfg = save_config(reference_cfg, directory, "shared_preturn")
    reference = Harness(reference_cfg, db=db, trace_dir=directory / "traces", run_id="shared_preturn")

    arms: dict[str, Harness] = {}
    arm_dbs: dict[str, MeasuredDB] = {}
    records: dict[str, list[dict[str, Any]]] = defaultdict(list)
    retriever_name = cfg["modules"]["retriever"]
    for strategy in STRATEGIES:
        arm_cfg = deepcopy(cfg)
        arm_cfg["params"]["policy"]["strategy"] = strategy
        arm_cfg = save_config(arm_cfg, directory / strategy, f"r_{strategy}")
        harness = Harness(arm_cfg, db=db, trace_dir=directory / "traces", run_id=strategy)
        measured = MeasuredDB(db.path)
        harness.b = build("retriever", retriever_name, db=measured, **arm_cfg["params"]["retriever"])
        arms[strategy] = harness
        arm_dbs[strategy] = measured

    official_check = None
    if args.official:
        from common.official import official_check

    excluded = []
    try:
        for task in tasks:
            row = rows[task["index"]]
            task_id = task["task_id"]
            ref_session = reference.session(task_id, meta={"task": row})
            turns = [(row["query"], {})] + [
                (turn["text"], {"revision": turn["ops"]}) for turn in scenarios.get(task_id, [])
            ]
            previous: TurnResult | None = None
            for turn, (text, meta) in enumerate(turns):
                seed = None
                if turn:
                    if previous is None or previous.outcome != "success" or previous.validation.verdict != "pass":
                        excluded.append({"task_id": task_id, "turn": turn, "reason": "no validated pre-turn plan"})
                        continue
                    state = ref_session.state()
                    seed = {key: state[key] for key in SEED_FIELDS}

                same_initial = None
                for strategy, harness in arms.items():
                    measured = arm_dbs[strategy]
                    if hasattr(harness.b, "clear_cache"):
                        harness.b.clear_cache()
                    if hasattr(harness.b, "reset_stats"):
                        harness.b.reset_stats()
                    before = measured.selects, measured.rows_read
                    session = paired_session(harness, task_id, row, seed)
                    t_turn = time.perf_counter()
                    result = session.handle_turn(text, meta)
                    turn_ms = (time.perf_counter() - t_turn) * 1000.0
                    audited = audit_trace(session, limits)
                    initial = json.dumps([audited.pop("spec"), audited.pop("initial")], sort_keys=True)
                    if same_initial is not None and initial != same_initial:
                        raise RuntimeError(f"strategies started from different inputs for {task_id} turn {turn}")
                    if strategy == "fixed" and audited["query_pages"]:
                        raise RuntimeError(f"the fixed arm used expansion for {task_id} turn {turn}")
                    same_initial = initial
                    b_stats = getattr(harness.b, "stats", {})
                    retrieval_ms = float(b_stats.get("retrieve_ms", 0.0)) + float(b_stats.get("expand_ms", 0.0))
                    record = turn_record(result, text, 0)
                    record.update(audited)
                    record.update(
                        sqlite_selects=measured.selects - before[0],
                        rows_read=measured.rows_read - before[1],
                        cache_hits=int(b_stats.get("cache_hits", 0)),
                        cache_misses=int(b_stats.get("cache_misses", 0)),
                        retrieval_ms=round(retrieval_ms, 3),
                        turn_ms=round(turn_ms, 3),
                        reference_status=reference_status.get(task_id) if turn == 0 else None,
                    )
                    record["initial_hash"] = hashlib.sha256(initial.encode()).hexdigest()
                    if official_check is not None and turn == 0:
                        plan = to_official(result.plan, db) if result.plan else []
                        record.update(official_record(official_check(row, plan)))
                    records[strategy].append(record)
                if turn + 1 < len(turns):
                    previous = ref_session.handle_turn(text, meta)
    finally:
        for measured in arm_dbs.values():
            measured.conn.close()

    fixed_initial_failed_feasible = {
        r["task_id"]
        for r in records["fixed"]
        if r["turn"] == 0 and r.get("reference_status") == "feasible" and not r["valid"]
    }
    caps = _budget_caps(limits["new_records"], limits["page_size"])

    version = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    summary: dict[str, Any] = {
        "code_commit": version,
        "split": split.name,
        "scenarios": str(args.scenarios) if args.scenarios else None,
        "full_candidate_reference": str(args.reference) if args.reference else None,
        "initial_k": k,
        "limits_per_turn": limits,
        "excluded_shared_turns": excluded,
        "strategies": {},
        "budget_curves": {},
        "paired_comparisons": {},
    }

    for strategy, harness in arms.items():
        arm_records = records[strategy]
        with (directory / strategy / "results.jsonl").open("w", encoding="utf-8") as stream:
            for record in arm_records:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        stats = summarize(arm_records)
        initial_records = [r for r in arm_records if r["turn"] == 0]
        feasible_initial = [r for r in initial_records if r.get("reference_status") == "feasible"]
        preserved = sum(
            bool(r["valid"] and r.get("official_pass", True)) for r in feasible_initial
        )
        recovered = sum(
            bool(r["valid"] and r.get("official_pass", True))
            for r in initial_records
            if r["task_id"] in fixed_initial_failed_feasible
        )
        stats.update(
            config_hash=harness.cfg["config_hash"],
            query_pages=sum(r["query_pages"] for r in arm_records),
            new_records=sum(r["new_records"] for r in arm_records),
            expanded_turns=sum(bool(r["query_pages"]) for r in arm_records),
            valid_revisions=sum(r["valid"] for r in arm_records if r["turn"] > 0),
            valid_initial=sum(r["valid"] for r in arm_records if r["turn"] == 0),
            n_tasks=len(tasks),
            reference_feasible=len(feasible_initial) if reference_status else None,
            feasibility_preservation_rate=(
                round(preserved / len(feasible_initial), 4) if feasible_initial else None
            ),
            initial_recovery=(
                {
                    "recovered": recovered,
                    "initial_fixed_failed_feasible": len(fixed_initial_failed_feasible),
                    "recovery_rate": (
                        round(recovered / len(fixed_initial_failed_feasible), 4)
                        if fixed_initial_failed_feasible
                        else None
                    ),
                }
                if reference_status
                else None
            ),
            db_and_cache={
                "sqlite_selects": sum(r["sqlite_selects"] for r in arm_records),
                "rows_read": sum(r["rows_read"] for r in arm_records),
                "cache_hits": sum(r["cache_hits"] for r in arm_records),
                "cache_misses": sum(r["cache_misses"] for r in arm_records),
            },
            latency_ms={
                "retrieval": latency_summary([r["retrieval_ms"] for r in arm_records]),
                "solver": latency_summary([r["solver_ms"] for r in arm_records]),
                "turn": latency_summary([r["turn_ms"] for r in arm_records]),
            },
            failure_analysis=categorize_failures(arm_records),
        )
        summary["strategies"][strategy] = stats
        summary["budget_curves"][strategy] = {
            "all_turns": budget_curve(arm_records, caps, turns="all"),
            "initial_turns": budget_curve(arm_records, caps, turns="initial"),
            "revision_turns": budget_curve(arm_records, caps, turns="revisions"),
        }

    for pair_name, a_name, b_name in (
        ("targeted_vs_fixed", "fixed", "targeted"),
        ("broad_vs_fixed", "fixed", "broad"),
        ("targeted_vs_broad", "broad", "targeted"),
    ):
        a_recs, b_recs = records[a_name], records[b_name]
        summary["paired_comparisons"][pair_name] = {
            "valid_all": paired_bootstrap(a_recs, b_recs, lambda r: float(bool(r["valid"])), turns="all"),
            "valid_initial": paired_bootstrap(a_recs, b_recs, lambda r: float(bool(r["valid"])), turns="initial"),
            "valid_revisions": paired_bootstrap(a_recs, b_recs, lambda r: float(bool(r["valid"])), turns="revisions"),
            "query_pages_all": paired_bootstrap(a_recs, b_recs, lambda r: float(r["query_pages"]), turns="all"),
            "new_records_all": paired_bootstrap(a_recs, b_recs, lambda r: float(r["new_records"]), turns="all"),
            "query_pages_joint_valid": paired_bootstrap(
                a_recs, b_recs, lambda r: float(r["query_pages"]), turns="all", only_both_valid=True,
            ),
            "new_records_joint_valid": paired_bootstrap(
                a_recs, b_recs, lambda r: float(r["new_records"]), turns="all", only_both_valid=True,
            ),
            "retrieval_ms_joint_valid": paired_bootstrap(
                a_recs, b_recs, lambda r: float(r["retrieval_ms"]), turns="all", only_both_valid=True,
            ),
            "solver_ms_joint_valid": paired_bootstrap(
                a_recs, b_recs, lambda r: float(r["solver_ms"]), turns="all", only_both_valid=True,
            ),
        }

    (directory / "comparison.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
    )
    return directory


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="b_retrieval_comparison")
    parser.add_argument("--split", default="dev", help="dev | eval | path to split json")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--k", type=int)
    parser.add_argument("--scenarios", type=Path, default=ROOT / "data/splits/revisions_smoke.json")
    parser.add_argument("--reference", type=Path, default=None, help="optional full-candidate Z3 reference JSON")
    parser.add_argument("--official", action="store_true")
    args = parser.parse_args()
    if (args.limit is not None and args.limit < 1) or (args.k is not None and args.k < 1):
        parser.error("--limit and --k must be positive")
    start = time.perf_counter()
    directory = run(args)
    print((directory / "comparison.json").read_text(), end="")
    print(f"Results: {directory} ({time.perf_counter() - start:.2f}s)")


if __name__ == "__main__":
    main()
