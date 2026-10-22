"""Regenerate contracts/examples/*.json from the real database: one success,
failure and edge case per interface, so module owners can code against
concrete payloads. Re-run after any schema change (tests parse every file).

    python scripts/export_examples.py
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from common.config import load_config
from contracts.interfaces import TaskContext
from contracts.schemas import BudgetState, ExpansionTarget, RepairScope
from modules.d_harness import Harness, faults
from modules.d_harness.policy import RulePolicy

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "contracts" / "examples"


def dump(name: str, model) -> None:
    (OUT / f"{name}.json").write_text(model.model_dump_json(indent=2, exclude_none=False) + "\n")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(ROOT / "runs" / "traces" / "examples", ignore_errors=True)  # deterministic trace names
    rows = [json.loads(line) for line in (ROOT / "data" / "travelplanner" / "validation.jsonl").open()]
    dev = json.loads((ROOT / "data" / "splits" / "three_day_dev.json").read_text())
    cfg = load_config("full")
    cfg["params"] = {"retriever": {"k": 5}, "policy": {"expansion_k": 5}}  # small pools keep the files readable
    h = Harness(cfg, trace_dir=ROOT / "runs" / "traces", run_id="examples")
    db = h.db
    # a hard task (richest constraints) that the loop can solve with small pools
    for entry in [t for t in dev if t["level"] == "hard"]:
        row = rows[entry["index"]]
        tid = entry["task_id"]
        s = h.session(tid, meta={"task": row})
        if s.handle_turn(row["query"]).outcome == "success":
            break
    else:
        raise SystemExit("no hard dev task solvable with k=5")
    state = s.state()
    cand, sr = state["candidates"], state["solve"]

    # A
    up0 = h.a.update(row["query"], None, TaskContext(task_id=tid, turn=0, meta={"task": row}))
    dump("a_update_initial", up0)
    up1 = h.a.update("Cut the budget by 20% but keep the hotel.", up0.spec,
                     TaskContext(task_id=tid, turn=1, plan=sr.plan,
                                 meta={"revision": [{"op": "scale_budget", "factor": 0.8},
                                                    {"op": "lock", "field": "accommodation"}]}))
    dump("a_update_revision", up1)
    dump("a_update_ambiguous", h.a.update("Make it a bit cheaper.", up0.spec, TaskContext(
        task_id=tid, turn=1, plan=sr.plan, meta={"revision": [{"op": "ambiguous", "question": "How much cheaper?"}]})))

    # B
    dump("b_candidates", cand)
    key = next(k for k in cand.pools if k.startswith("restaurant:"))
    dump("b_candidates_expanded", h.b.expand(up0.spec, cand, [ExpansionTarget(pool_key=key, reason="budget", k=3)]))

    # C
    dump("c_solve_feasible", sr)
    tight = up0.spec.model_copy(deep=True)
    tight.active("budget")[-1].value = 50
    infeasible = h.c.solve(tight, cand, None, RepairScope(level=0), 15)
    dump("c_solve_infeasible", infeasible)
    repair = h.c.solve(up1.spec, cand, sr.plan, RepairScope(level=1), 15)
    dump("c_solve_repair", repair)
    multi = up0.spec.model_copy(deep=True)
    multi.trip.visiting_city_number = 2
    dump("c_solve_error", h.c.solve(multi, cand, None, RepairScope(level=0), 15))

    # D
    dump("d_validation_pass", h.d.validate(up0.spec, sr.plan))
    bad = faults.duplicate_restaurant(db, up0.spec, sr.plan)
    bad = faults.locked_item_changed(db, bad.spec, bad.plan)
    dump("d_validation_violation", h.d.validate(bad.spec, bad.plan, sr.plan))
    unk = faults.unsupported_constraint(db, up0.spec, sr.plan)
    dump("d_validation_insufficient", h.d.validate(unk.spec, unk.plan))
    view = {"budget": BudgetState(), "solve": infeasible, "validation": None, "scope_level": 0,
            "candidates": cand, "has_prev": False, "broad_done": False, "planner_exact": False}
    dump("d_next_action_expand", RulePolicy().decide(view))
    turn = s.handle_turn("Cut the budget by 20% but keep the hotel.", meta={
        "revision": [{"op": "scale_budget", "factor": 0.8}, {"op": "lock", "field": "accommodation"}]})
    turn.trace_path = str(Path(turn.trace_path).relative_to(ROOT))  # no machine-specific paths in the repo
    dump("d_turn_result", turn)
    print(f"wrote {len(list(OUT.glob('*.json')))} examples to {OUT} (task {tid})")


if __name__ == "__main__":
    main()
