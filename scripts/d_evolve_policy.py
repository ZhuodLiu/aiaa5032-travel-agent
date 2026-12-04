"""T9/T10: fork real development decisions and select a versioned hybrid prompt.

Only the ten base trips with committed B development revisions are eligible.
The search split provides feedback. The disjoint selection split compares entire
dialogues under a frozen incumbent and one proposed suffix. Results and traces
are written below --out. Restart the same command to resume completed dialogues.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import time
from collections import Counter
from copy import copy, deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic_core import to_jsonable_python

from common import official
from common.config import load_config
from common.db import TravelDB
from common.llm import LLMClient
from contracts.schemas import NextAction, TurnResult
from modules.d_harness import Harness
from modules.d_harness.dynamic_scoring import SCORER_VERSION, DialogueScorer, task_meta
from modules.d_harness.policy import (
    POLICY_SYSTEM,
    expand_action,
    legal_actions,
    open_pools,
    render_state,
    repair_action,
)

ROOT = Path(__file__).resolve().parents[1]
ACTIONS = ("call_c_repair", "call_b_expand")
CRITERION = ("Require nonempty paired development feedback, no unverified or gold-invalid releases "
             "or budget overruns by the candidate on selection; maximize independently correct revision turns; "
             "then minimize total tool calls on the same revision turns; retain incumbent on ties.")
COST_FIELDS = ("tool_calls", "repair_rounds", "expansions", "llm_calls", "llm_tokens", "llm_cost_usd", "elapsed_s")


def digest(obj: Any) -> str:
    return hashlib.sha256(json.dumps(to_jsonable_python(obj), sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def save(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(to_jsonable_python(obj), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def partition(ids: list[str], seed: int, dev: int, selection: int) -> tuple[list[str], list[str]]:
    if min(dev, selection) < 1 or dev + selection > len(set(ids)):
        raise ValueError(f"need two nonempty disjoint subsets from {len(set(ids))} development trips")
    ordered = sorted(set(ids), key=lambda key: digest([seed, key]))
    return ordered[:dev], ordered[dev:dev + selection]


def policy_config(base: dict, suffix: str, k: int | None) -> dict:
    cfg = deepcopy(base)
    cfg.pop("config_hash", None)
    cfg["modules"]["policy"] = "hybrid"
    cfg.setdefault("params", {}).setdefault("policy", {})["prompt_suffix"] = suffix
    if k is not None:
        cfg["params"].setdefault("retriever", {})["k"] = k
    return cfg


def score_turn(result: TurnResult, scorer: DialogueScorer, text: str, ops: list | None) -> dict:
    gold = scorer.score(result, text, ops)
    budget = result.budget
    over = [k for k in ("tool_calls", "repair_rounds", "expansions", "elapsed_s")
            if getattr(budget, k) > getattr(budget, "max_" + k)]
    return {
        "task_id": result.task_id, "turn": result.turn, "outcome": result.outcome, "gold": gold["status"],
        "correct": gold["correct"], "gold_failed": gold["failed_checks"], "changed_slots": gold["changed_slots"],
        "unsafe_release": result.outcome == "success" and (
            gold["status"] != "valid_plan" or result.validation is None or result.validation.verdict != "pass"),
        "budget_overruns": over, "message": result.message, "trace": result.trace_path,
        "cost": {k: getattr(budget, k) for k in COST_FIELDS},
    }


def force_action(name: str, view: dict, harness: Harness) -> NextAction:
    if name not in legal_actions(view, harness.features):
        raise ValueError(f"first action {name} is not legal at the checkpoint")
    if name == "call_c_repair":
        action = repair_action(view)
        if action is None:
            raise ValueError("could not construct the legal local scope widening")
        return action
    clues = view["solve"].conflict
    pools = [p for p in (clues.pool_keys if clues else []) if p in open_pools(view)]
    if name != "call_b_expand" or not pools or not harness.features["targeted_expansion"]:
        raise ValueError("no conflict-directed expansion available")
    expansion_k = int(harness.cfg.get("params", {}).get("policy", {}).get("expansion_k", 10))
    return expand_action(view, pools, broad=False, k=expansion_k)


def decision_points(session, turn: int):
    """Select every pre-decision checkpoint for the registered expand-vs-widen comparison."""
    points = []
    for checkpoint in session.graph.get_state_history(session.config):
        s = checkpoint.values
        if s.get("turn", -1) < turn:
            break
        if checkpoint.next != ("decide",) or turn == 0 or s["solve"].status != "infeasible":
            continue
        budget = s["budget"].model_copy()
        # Timestamp at checkpoint creation, before the policy/node's execution.
        budget.elapsed_s = max(0., round(datetime.fromisoformat(checkpoint.created_at).timestamp() - s["turn_started"], 3))
        view = session.decision_view(s, budget)
        legal = legal_actions(view, session.h.features)
        conflict = s["solve"].conflict
        if (set(ACTIONS) <= set(legal) and session.h.features["targeted_expansion"]
                and conflict and set(conflict.pool_keys).intersection(open_pools(view))):
            state = {**s, "budget": budget}
            state.pop("turn_started")   # reconstruct the absolute clock from elapsed time separately in both forks
            points.append((state, render_state(view)))
    return reversed(points)


def fork(session, state: dict, action: str, fingerprint: str) -> TurnResult:
    """Restore a separate LangGraph thread; the source thread is never advanced."""
    # A shallow harness copy shares the frozen modules and cache; override only its policy.
    branch_harness = copy(session.h)
    branch_harness.policy = copy(session.h.policy)
    branch = branch_harness.session(session.task_id, meta=session.meta)
    restored = deepcopy(state)
    if digest(restored) != fingerprint:
        raise ValueError("replay input differs from the saved checkpoint")
    branch.tracer.event("restore_decision", source=fingerprint, first_action=action, budget=restored["budget"])
    restored["turn_started"] = time.time() - restored["budget"].elapsed_s

    def intervene(view: dict) -> NextAction:
        selected = force_action(action, view, session.h)
        selected.params["policy"] = {"by": "replay_intervention", "forced": action}
        return selected

    def first_then_incumbent(view: dict) -> NextAction:
        branch_harness.policy.decide = session.h.policy.decide
        return intervene(view)

    branch_harness.policy.decide = first_then_incumbent
    # An infeasible solve always routes to 'decide'. Preserve the runtime's real guard and accounting.
    cfg = branch.graph.update_state(branch.config, restored, as_node="solve")
    if branch.graph.get_state(cfg).next != ("decide",):
        raise RuntimeError("restored checkpoint did not route directly to the decision")
    # Run the ordinary B/C/validator and the same frozen hybrid for every subsequent decision.
    return branch.graph.invoke(None, {**cfg, "recursion_limit": 200})["result"]


def run_dialogue(h: Harness, task_id: str, row: dict, revisions: list[dict], directory: Path, *, explore: bool) -> dict:
    dest = directory / (task_id + ".json")
    if dest.exists():
        return read(dest)
    session = h.session(task_id, task_meta(h.cfg, row))
    scorer = DialogueScorer(task_id, row, h.db, official.official_check)
    records, pairs = [], []
    for turn, item in enumerate([{"text": row["query"], "ops": None}, *revisions]):
        text, ops = item["text"], item["ops"]
        with h.llm.measure_usage() as usage:
            # Ground-truth operations belong exclusively to the independent scorer.
            result = session.handle_turn(text)
        if explore:
            for state, context in decision_points(session, turn):
                fid = digest(state)
                snap = directory / "checkpoints" / f"{task_id}-t{turn}-{fid[:12]}.json"
                save(snap, {"fingerprint": fid, "state": state, "source_trace": result.trace_path})
                original_decisions = session.state()["decisions"]
                pair = {"task_id": task_id, "turn": turn, "fingerprint": fid, "checkpoint": str(snap),
                        "context": context, "observed_action": original_decisions[len(state["decisions"])]["action"],
                        "source_outcome": result.outcome, "branches": {}}
                for first in ACTIONS:
                    with h.llm.measure_usage() as fork_usage:
                        forced = fork(session, state, first, fid)
                    # The oracle updates to a new spec and shown plan; never advance the common prefix scorer.
                    rec = score_turn(forced, copy(scorer), text, ops)
                    rec["input_fingerprint"] = fid
                    rec["incremental_cost"] = {k: rec["cost"][k] - getattr(state["budget"], k) for k in COST_FIELDS}
                    rec["usage"] = fork_usage.as_dict()
                    pair["branches"][first] = rec
                pairs.append(pair)
        rec = score_turn(result, scorer, text, ops)
        rec["usage"] = usage.as_dict()
        records.append(rec)
    data = {"task_id": task_id, "records": records, "pairs": pairs}
    save(dest, data)
    print(f"{directory.name} {task_id}: {len(records)} turns, {len(pairs)} eligible checkpoints", flush=True)
    return data


REFLECT = """You revise the action-selection prompt for a frozen, guarded travel planning controller.
Use the development evidence. Compare forced first scope-widening and targeted expansion from identical
decision checkpoints. Inspect conflicts, remaining budget, edits and independent verification. Give
general conditional advice for choosing the next action. Do not hard-code trip identities, change action
names, validators, budgets or legal moves. Reply as JSON with keys rationale and prompt_suffix (a concise
English instruction, at most 1200 characters). If no such forks occurred, state the limitation and
propose a conservative hypothesis from the observed development trajectories. No claims of measured gains."""


def propose(h: Harness, dev: list[dict], out: Path) -> dict:
    path = out / "candidate.json"
    if path.exists():
        return read(path)
    feedback = []
    for d in dev:
        pairs = [{"state": p["context"], "original": p["observed_action"],
                  "branches": {a: {k: v[k] for k in ("gold", "changed_slots", "incremental_cost", "message")}
                               for a, v in p["branches"].items()}} for p in d["pairs"]]
        outcomes = [{k: r[k] for k in ("turn", "gold", "message", "cost")} for r in d["records"]]
        feedback.append({"pairs": pairs, "outcomes": outcomes})
    evidence = {"incumbent": POLICY_SYSTEM, "development": feedback}
    with h.llm.measure_usage() as usage:
        reply = h.llm.chat([{"role": "system", "content": REFLECT},
                            {"role": "user", "content": json.dumps(evidence, ensure_ascii=False)}],
                           json_mode=True, max_tokens=800, tag="d_evolution_reflect_v1")
    parsed = reply.json()
    suffix = parsed["prompt_suffix"]
    if not isinstance(suffix, str) or not suffix.strip() or len(suffix.strip()) > 1200:
        raise ValueError("reflector must return a nonempty prompt_suffix of at most 1200 characters")
    data = {"version": digest(suffix.strip())[:12], "suffix": suffix.strip(), "rationale": parsed.get("rationale"),
            "usage": usage.as_dict(), "sources": [d["task_id"] for d in dev], "feedback_sha256": digest(evidence),
            "reflection_protocol_sha256": digest(REFLECT)}
    save(path, data)
    return data


def compare(original: list[dict], candidate: list[dict], pair_count: int) -> dict:
    gains = losses = 0
    trip_pairs = []
    for old, new in zip(original, candidate, strict=True):
        if old["task_id"] != new["task_id"]:
            raise ValueError("mismatched selection trips")
        status = []
        for a, b in zip(old["records"], new["records"], strict=True):
            if a["turn"] != b["turn"]:
                raise ValueError("mismatched selection turns")
            if a["turn"] == 0:
                continue
            delta = int(b["correct"]) - int(a["correct"])
            gains += delta > 0
            losses += delta < 0
            status.append({"turn": a["turn"], "original": a["gold"], "candidate": b["gold"], "delta": delta})
        trip_pairs.append({"task_id": old["task_id"], "turns": status})
    arms = {}
    for arm, runs in (("original", original), ("candidate", candidate)):
        all_turns = [r for d in runs for r in d["records"]]
        turns = [r for r in all_turns if r["turn"] > 0]
        tools = sum(r["cost"]["tool_calls"] for r in turns)
        arms[arm] = {"revision_turns": len(turns), "correct": sum(r["correct"] for r in turns),
                     "tools": tools, "mean_tools": tools / len(turns), "gold_status": dict(Counter(r["gold"] for r in turns)),
                     "unsafe_releases": sum(r["unsafe_release"] for r in all_turns),
                     "budget_overruns": sum(bool(r["budget_overruns"]) for r in all_turns)}
    a, b = arms["original"], arms["candidate"]
    passed = (pair_count > 0 and not b["unsafe_releases"] and not b["budget_overruns"] and
              (b["correct"], -b["tools"]) > (a["correct"], -a["tools"]))
    return {"criterion": CRITERION, "eligible_development_checkpoints": pair_count, "selection": arms,
            "paired_gains": gains, "paired_losses": losses, "trip_pairs": trip_pairs,
            "selected": "candidate" if passed else "original"}


def source_id() -> dict:
    # Include uncommitted source in the fingerprint (useful for local/remote reproducible smoke runs).
    paths = [p for root in ("common", "contracts", "modules", "mocks") for p in sorted((ROOT / root).rglob("*.py"))]
    paths.append(Path(__file__))
    return {"git_head": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                                      text=True).stdout.strip(),
            "source_sha256": digest({str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths})}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--config", default="full_e2e", help="base configuration (only the hybrid policy is varied)")
    parser.add_argument("--data-root", type=Path, default=ROOT / "data")
    parser.add_argument("--travelplanner-root", type=Path, help="official TravelPlanner source incl. evaluator data")
    parser.add_argument("--dev-count", type=int, default=5)
    parser.add_argument("--selection-count", type=int, default=5)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--k", type=int, help="override retrieved k identically for both arms (e.g. separate k=3 stress run)")
    parser.add_argument("--cache-dir", type=Path, help="shared LLM disk cache")
    args = parser.parse_args()
    out = args.out.resolve()
    cfg = policy_config(load_config(args.config), "", args.k)
    if cfg["modules"]["constraint_manager"] == "oracle":
        parser.error("development dialogues require an implemented natural-language constraint manager")
    if args.travelplanner_root:
        official.TP = args.travelplanner_root.resolve()
    if args.cache_dir:
        cfg["llm"]["cache_dir"] = str(args.cache_dir.resolve())
    llm = LLMClient.from_config(cfg["llm"])
    if cfg["llm"].get("api_key"):
        parser.error("set LLM_API_KEY via environment so credentials are not written to frozen configs")
    db = TravelDB(args.data_root / "travelplanner.sqlite")
    revisions = read(ROOT / "data/splits/revisions_dev.json")
    tasks = {t["task_id"]: t for t in read(ROOT / "data/splits/three_day_dev.json")}
    train, holdout = partition(sorted(set(tasks).intersection(revisions)), args.seed, args.dev_count, args.selection_count)
    wanted = {tasks[t]["index"]: t for t in train + holdout}
    with (args.data_root / "travelplanner/validation.jsonl").open() as f:
        rows = {wanted[i]: json.loads(line) for i, line in enumerate(f) if i in wanted}
    if len(rows) != len(wanted):
        raise ValueError("missing a requested dev query in local TravelPlanner validation data")
    for t, row in rows.items():
        if hashlib.sha1(row["query"].encode()).hexdigest()[:10] != tasks[t]["query_sha1"]:
            raise ValueError(f"query mismatch for frozen dev task {t}")
    manifest = {**source_id(), "development": train, "selection": holdout, "criterion": CRITERION,
                "scorer": SCORER_VERSION, "seed": args.seed, "config": cfg, "model": llm.model,
                "endpoint_sha256": digest(llm.base_url), "extra_body": llm.extra_body, "incumbent": POLICY_SYSTEM,
                "data_sha256": digest([(k, rows[k], revisions[k]) for k in train + holdout])}
    if (out / "manifest.json").exists() and read(out / "manifest.json") != manifest:
        raise ValueError("this output directory belongs to another setup; resume with identical inputs or set --out")
    save(out / "manifest.json", manifest)

    def run(group, phase, config):
        h = Harness(config, db=db, llm=llm, trace_dir=out / "traces", run_id=phase)
        return h, [run_dialogue(h, t, rows[t], revisions[t], out / phase, explore=phase == "development") for t in group]

    h, dev = run(train, "development", cfg)
    cand = propose(h, dev, out)
    new_cfg = policy_config(cfg, cand["suffix"], args.k)
    _, old = run(holdout, "selection-original", cfg)
    _, new = run(holdout, "selection-candidate", new_cfg)
    summary = compare(old, new, sum(len(d["pairs"]) for d in dev))
    summary.update(candidate_id=cand["version"], original_id=digest(POLICY_SYSTEM)[:12],
                   selected_suffix=cand["suffix"] if summary["selected"] == "candidate" else "")
    for arm, config in (("original", cfg), ("candidate", new_cfg),
                        ("selected", new_cfg if summary["selected"] == "candidate" else cfg)):
        (out / f"{arm}.yaml").write_text(yaml.safe_dump(config, sort_keys=False))
        suffix = config["params"]["policy"]["prompt_suffix"]
        (out / f"{arm}-prompt.txt").write_text(POLICY_SYSTEM + ("\n\n" + suffix if suffix else "") + "\n")
    costs = {}
    for phase, entries in (("development", dev), ("selection_original", old), ("selection_candidate", new)):
        costs[phase] = dict(sum_usage([r["usage"] for d in entries for r in d["records"]]))
    costs["forks"] = dict(sum_usage([r["usage"] for d in dev for p in d["pairs"] for r in p["branches"].values()]))
    costs["reflection"] = cand["usage"]
    summary["phase_llm_usage"] = costs
    save(out / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False))


def sum_usage(rows: list[dict]) -> Counter:
    total = Counter()
    for r in rows:
        total.update(r)
    return total


if __name__ == "__main__":
    main()
