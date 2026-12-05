"""Build a paired, outcome-blind natural-output sample and an observational failure audit."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from itertools import zip_longest
from pathlib import Path
from typing import Any

from common.db import DEFAULT_DB, TravelDB
from common.trace import read_trace, verify_chain
from contracts.schemas import Plan

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_VERSION = "aiaa5032-d-natural-output-sample-v1"
BASELINES = {"direct", "feedback", "b0", "b1"}


def _rank(task_id: str, turn: int) -> str:
    return hashlib.sha256(f"{SAMPLE_VERSION}|{task_id}|{turn}".encode()).hexdigest()


def sample_frame(dialogues: list[dict], per_stratum: int) -> tuple[list[dict], dict]:
    """Select base-trip/turn keys before loading any system's outcomes, including failures to return a plan."""
    if per_stratum < 1:
        raise ValueError("per-stratum must be positive")
    groups = defaultdict(list)
    categories, ops = Counter(), Counter()
    revision_count = clarification_count = lock_turns = 0
    for dialogue in dialogues:
        task_id = dialogue["task_id"]
        for turn, item in enumerate(dialogue["turns"]):
            group = "revision" if turn else "initial"
            groups[group].append({"task_id": task_id, "turn": turn, "stratum": group,
                                  "rank_hash": _rank(task_id, turn)})
            if turn:
                revision_count += 1
                categories[item["category"]] += 1
                names = [op["op"] for op in item["ops"]]
                ops.update(names)
                clarification_count += "ambiguous" in names
                lock_turns += "lock" in names
    selected = sorted(groups["initial"], key=lambda x: x["rank_hash"])[:per_stratum]
    by_revision = defaultdict(list)
    for item in sorted(groups["revision"], key=lambda x: x["rank_hash"]):
        by_revision[item["turn"]].append(item)
    balanced = zip_longest(*(by_revision[i] for i in sorted(by_revision)))
    selected.extend([item for batch in balanced for item in batch if item is not None][:per_stratum])
    return selected, {"base_trips": len(dialogues), "initial_turns": len(groups["initial"]),
                      "revision_turns": revision_count, "explicit_clarification_turns": clarification_count,
                      "turns_requesting_a_lock": lock_turns, "category_counts": dict(categories),
                      "operation_counts": dict(ops)}


def trace_turns(path: Path, task_id: str) -> dict[int, dict]:
    try:
        if not path.is_file() or not verify_chain(path):
            return {}
        events = read_trace(path)
    except (OSError, KeyError, TypeError, ValueError):
        return {}
    turns: dict[int, dict] = {}
    turn = None
    pools: dict | None = None
    for ev in events:
        kind, data = ev["kind"], ev["data"]
        if kind == "parse":
            if data["spec"]["task_id"] != task_id or data["turn"] in turns:
                return {}
            turn = data["turn"]
            turns[turn] = {"text": data["user_message"], "steps": []}
        if turn is None:
            continue
        steps = turns[turn]["steps"]
        info: dict[str, Any] = {"seq": ev["seq"], "kind": kind}
        if kind == "retrieve" and "candidates" in data:
            pools = {key: pool["exhausted"] for key, pool in data["candidates"]["pools"].items()}
        elif kind == "expand":
            for page in data.get("pages", []):
                if pools is not None:
                    pools[page["target"]["pool_key"]] = page["exhausted"]
            info["added_counts"] = {key: len(ids) for key, ids in data.get("added", {}).items()}
        elif kind == "solve":
            info.update(status=data["status"], conflict=data.get("conflict"), message=data.get("message"),
                        open_pools=sorted(k for k, exhausted in pools.items() if not exhausted)
                        if pools is not None else None)
        elif kind == "validate":
            info.update(verdict=data["verdict"], problems=data.get("problems", []))
        elif kind == "decide":
            info["action"] = data["action"]["action"]
            info["reason"] = data["action"]["reason"]
        elif kind == "finish":
            info.update(outcome=data["outcome"], message=data["message"], extras=data.get("extras", {}))
            turns[turn]["finish_hash"] = ev["hash"]
        steps.append(info)
    return turns


def _hard(spec: dict | None) -> set[tuple[str, str]]:
    result = set()
    for con in (spec or {}).get("constraints", []):
        if con.get("hard", True) and con.get("status", "active") == "active":
            values = con["value"] if con["type"] == "cuisine" and isinstance(con["value"], list) else [con["value"]]
            result.update((con["type"], json.dumps(v, sort_keys=True, ensure_ascii=False)) for v in values)
    return result


def failure_evidence(row: dict, trace: dict | None) -> dict:
    """Labels describe observations on an independently incorrect turn. Several may coexist."""
    gold = row["gold"]
    evidence: dict[str, Any] = {}
    if row.get("predicted_spec") is not None and gold.get("gold_spec") is not None:
        missing = _hard(gold["gold_spec"]) - _hard(row["predicted_spec"])
        if missing:
            evidence["A_gold_hard_predicate_absent"] = sorted(missing)
        expected_trip = gold["gold_spec"]["trip"]
        actual = row["predicted_spec"].get("trip", {})
        diff = {k: [v, actual.get(k)] for k, v in expected_trip.items() if v != actual.get(k)}
        if diff:
            evidence["A_trip_frame_differs"] = diff
    if gold["status"] in {"unexpected_clarification", "missed_clarification", "no_previous_plan", "unverifiable"}:
        evidence[gold["status"]] = gold.get("unverifiable") or row.get("questions") or True
    if row["outcome"] == "success" and gold["status"] == "invalid_plan":
        evidence["released_gold_invalid_plan"] = gold["failed_checks"]
        if row.get("verdict") == "pass":
            evidence["D_runtime_pass_gold_invalid"] = True
        elif row.get("released_unverified"):
            evidence["D_released_without_verification"] = row.get("verdict")
    if row.get("failure_kind") in {"budget_exhausted", "repair_rounds"}:
        evidence["execution_budget_stop"] = row["failure_kind"]
    if trace:
        steps = trace["steps"]
        solve = next((x for x in reversed(steps) if x["kind"] == "solve"), None)
        if solve and solve["status"] in {"infeasible", "timeout", "unknown", "error"}:
            evidence["C_final_" + solve["status"]] = {k: solve[k] for k in ("seq", "message", "conflict")}
            if solve["status"] == "infeasible" and solve["open_pools"] is not None:
                conflicts = (solve["conflict"] or {}).get("pool_keys", [])
                open_conflicts = sorted(set(conflicts).intersection(solve["open_pools"]))
                if open_conflicts:
                    evidence["B_conflict_pool_still_open"] = open_conflicts
        guard = steps[-1].get("extras", {}).get("guard", "")
        if guard.startswith("budget exhausted"):
            evidence["execution_budget_stop"] = guard
    if not evidence:
        evidence["unknown"] = True
    return evidence


def _load_rows(path: Path) -> list[dict]:
    with path.open() as handle:
        return [json.loads(line) for line in handle if line.strip()]


def reference_rows(db: TravelDB, *plans: dict | None) -> dict:
    records: dict[str, dict | None] = {}
    ground = {}
    for raw in plans:
        if raw is None:
            continue
        plan = Plan.model_validate(raw)
        for key in plan.entity_ids():
            if key not in records:
                try:
                    records[key] = db.get(key)
                except ValueError:  # unresolved name from a free-text planner
                    records[key] = None
        for day in plan.days:
            leg = day.transportation
            if leg and leg.mode in {"taxi", "self-driving"}:
                row = db.ground(leg.origin, leg.dest)
                ground[f"{leg.origin} -> {leg.dest}"] = asdict(row) | {"feasible": row.feasible} if row else None
    return {"entities": records, "ground_routes": ground}


def audit(matrix: Path, corpus: Path, trace_root: Path | None, per_stratum: int, examples_per_label: int,
          db: TravelDB | None = None) -> dict:
    dialogues = json.loads(corpus.read_text())
    items = {(d["task_id"], i): t for d in dialogues for i, t in enumerate(d["turns"])}
    selected, counts = sample_frame(dialogues, per_stratum)
    selected_keys = {(i["task_id"], i["turn"]) for i in selected}
    report: dict[str, Any] = {
        "sample_version": SAMPLE_VERSION, "corpus": corpus.name,
        "corpus_sha256": hashlib.sha256(corpus.read_bytes()).hexdigest(), "corpus_counts": counts,
        "reference_database": str(db.path) if db else None,
        "sample_rule": "Rank SHA256(version|task_id|turn) for each turn index, take initial turns and round-robin "
                       "through revision indices in ascending order, repeat zero, paired across B0 and B1. "
                       "Selection includes requests returning no plan.",
        "sample_frame": selected, "variants": {},
        "interpretation": "Label counts overlap and cover independently incorrect turns. They describe observed "
                          "events. Counterfactual T9 attribution requires checkpoint interventions. "
                          "Human review fields remain empty until an annotated review is supplied.",
    }
    paths = sorted(matrix.glob("*/results.jsonl"))
    if not paths:
        raise ValueError(f"No variant results.jsonl files under {matrix}")
    for path in paths:
        variant = path.parent.name
        grouped = defaultdict(list)
        for row in _load_rows(path):
            if "gold" not in row:
                raise ValueError(f"Missing independent scores in {path}")
            key = (row["task_id"], row["turn"])
            if key not in items or row["text"] != items[key]["text"]:
                raise ValueError(f"Result/corpus mismatch in {path}: {key}")
            grouped[(row["task_id"], row["repeat"])].append(row)
        tallies, statuses = Counter(), Counter()
        examples: dict[str, list] = defaultdict(list)
        natural = []
        n_bad = n_rows = trace_missing = 0
        for (task_id, repeat), block in sorted(grouped.items()):
            block.sort(key=lambda r: r["turn"])
            if [r["turn"] for r in block] != list(range(len(block))):
                raise ValueError(f"Non-contiguous dialogue in {variant}: {task_id}, repeat {repeat}")
            stored = Path(block[0]["trace"])
            trace_path = trace_root / stored.parent.name / stored.name if trace_root else stored
            timeline = trace_turns(trace_path, task_id)
            previous = None
            for row in block:
                n_rows += 1
                turn = row["turn"]
                gold = row["gold"]
                statuses[gold["status"]] += 1
                trace = timeline.get(turn)
                if (not trace or not trace.get("finish_hash") or trace["text"] != row["text"]
                        or trace["steps"][-1].get("outcome") != row["outcome"]):
                    trace = None
                    trace_missing += 1
                locator = {"task_id": task_id, "repeat": repeat, "turn": turn, "outcome": row["outcome"],
                           "gold_status": gold["status"], "trace": str(trace_path),
                           "trace_finish_hash": trace["finish_hash"] if trace else None}
                evidence = {}
                if not gold["correct"]:
                    n_bad += 1
                    evidence = failure_evidence(row, trace)
                    tallies.update(evidence.keys())
                    for label, detail in evidence.items():
                        if len(examples[label]) < examples_per_label:
                            examples[label].append({**locator, "evidence": detail})
                if variant.lower() in BASELINES and repeat == 0 and (task_id, turn) in selected_keys:
                    natural.append({**locator, "user_messages": [r["text"] for r in block[:turn + 1]],
                                    "previous_shown_plan": previous, "returned_plan": row["returned_plan"],
                                    "gold": gold, "predicted_spec": row.get("predicted_spec"),
                                    "runtime_verdict": row.get("verdict"), "message": row["message"],
                                    "questions": row.get("questions"), "evidence": evidence,
                                    "reference_rows": reference_rows(db, previous, row["returned_plan"]) if db else None,
                                    "trace_steps": trace["steps"] if trace else [],
                                    "human_verdict": None, "reviewer_evidence": None})
                if row["outcome"] == "success" and row.get("returned_plan") is not None:
                    previous = row["returned_plan"]
        result = {"observed_turns": n_rows, "independently_incorrect_turns": n_bad, "gold_status": dict(statuses),
                  "turns_without_verified_trace": trace_missing, "observation_counts": dict(tallies),
                  "examples_per_label": dict(examples)}
        if variant.lower() in BASELINES:
            observed = {(r["task_id"], r["turn"]) for r in natural}
            result.update(natural_sample=natural, sample_frame_missing=sorted(selected_keys - observed))
        report["variants"][variant] = result
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", type=Path, required=True, help="Contains one <variant>/results.jsonl per run")
    parser.add_argument("--corpus", type=Path, default=ROOT / "data/a_dialogues/eval.json")
    parser.add_argument("--trace-root", type=Path, help="Remap trace paths to <root>/<run_id>/<file>")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB if DEFAULT_DB.exists() else None,
                        help="Attach the referenced SQLite records to natural-output samples")
    parser.add_argument("--per-stratum", type=int, default=5)
    parser.add_argument("--examples-per-label", type=int, default=2)
    args = parser.parse_args()
    if args.examples_per_label < 0:
        parser.error("--examples-per-label must be nonnegative")
    report = audit(args.matrix, args.corpus, args.trace_root, args.per_stratum, args.examples_per_label,
                   TravelDB(args.db) if args.db else None)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
