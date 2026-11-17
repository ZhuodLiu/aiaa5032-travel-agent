"""Compare B's three retrieval strategies on the same dev inputs."""

from __future__ import annotations

import argparse
import hashlib
import json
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
from contracts.schemas import TurnResult
from modules.d_harness import Harness, Session
from modules.d_harness.official_format import to_official

STRATEGIES = ("fixed", "targeted", "broad")
SEED_FIELDS = ("turn", "history", "spec", "candidates", "accepted_plan")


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

    return {
        "spec": spec,
        "initial": initial,
        "query_pages": queries,
        "new_records": added,
        "rounds": len(rounds),
    }


def run(args: argparse.Namespace) -> Path:
    db = TravelDB()
    rows = load_rows()
    split = ROOT / "data" / "splits" / SPLITS["dev"]
    tasks = json.loads(split.read_text())[: args.limit]
    scenarios = json.loads(args.scenarios.read_text())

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
    directory = ROOT / "runs" / f"{datetime.now():%Y%m%d-%H%M%S-%f}-b_retrieval_comparison-k{k}"
    reference_cfg = load_config("b_retrieval_mvp")
    reference_cfg["params"]["retriever"]["k"] = k
    reference_cfg = save_config(reference_cfg, directory, "shared_preturn")
    reference = Harness(reference_cfg, db=db, trace_dir=directory / "traces", run_id="shared_preturn")

    arms = {}
    records = defaultdict(list)
    for strategy in STRATEGIES:
        arm_cfg = deepcopy(cfg)
        arm_cfg["params"]["policy"]["strategy"] = strategy
        arm_cfg = save_config(arm_cfg, directory / strategy, f"r_{strategy}")
        arms[strategy] = Harness(arm_cfg, db=db, trace_dir=directory / "traces", run_id=strategy)
    official_check = None
    if args.official:
        from common.official import official_check

    excluded = []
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
                session = paired_session(harness, task_id, row, seed)
                result = session.handle_turn(text, meta)
                audited = audit_trace(session, limits)
                initial = json.dumps([audited.pop("spec"), audited.pop("initial")], sort_keys=True)
                if same_initial is not None and initial != same_initial:
                    raise RuntimeError(f"strategies started from different inputs for {task_id} turn {turn}")
                if strategy == "fixed" and audited["query_pages"]:
                    raise RuntimeError(f"the fixed arm used expansion for {task_id} turn {turn}")
                same_initial = initial
                record = turn_record(result, text, 0)
                record.update(audited)
                record["initial_hash"] = hashlib.sha256(initial.encode()).hexdigest()
                if official_check is not None and turn == 0:
                    plan = to_official(result.plan, db) if result.plan else []
                    record.update(official_record(official_check(row, plan)))
                records[strategy].append(record)
            if turn + 1 < len(turns):
                previous = ref_session.handle_turn(text, meta)

    summary = {
        "split": split.name,
        "scenarios": str(args.scenarios),
        "initial_k": k,
        "limits_per_turn": limits,
        "excluded_shared_turns": excluded,
        "strategies": {},
    }
    for strategy, harness in arms.items():
        arm_records = records[strategy]
        with (directory / strategy / "results.jsonl").open("w", encoding="utf-8") as stream:
            for record in arm_records:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        stats = summarize(arm_records)
        stats.update(
            config_hash=harness.cfg["config_hash"],
            query_pages=sum(r["query_pages"] for r in arm_records),
            new_records=sum(r["new_records"] for r in arm_records),
            expanded_turns=sum(bool(r["query_pages"]) for r in arm_records),
            valid_revisions=sum(r["valid"] for r in arm_records if r["turn"] > 0),
            valid_initial=sum(r["valid"] for r in arm_records if r["turn"] == 0),
            n_tasks=len(tasks),
        )
        summary["strategies"][strategy] = stats
    (directory / "comparison.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
                                               encoding="utf-8")
    return directory


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="b_retrieval_comparison")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--k", type=int)
    parser.add_argument("--scenarios", type=Path, default=ROOT / "data/splits/revisions_smoke.json")
    parser.add_argument("--official", action="store_true")
    args = parser.parse_args()
    if args.limit < 1 or (args.k is not None and args.k < 1):
        parser.error("--limit and --k must be positive")
    start = time.perf_counter()
    directory = run(args)
    print((directory / "comparison.json").read_text(), end="")
    print(f"Results: {directory} ({time.perf_counter() - start:.2f}s)")


if __name__ == "__main__":
    main()
