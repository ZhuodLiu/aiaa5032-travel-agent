"""Validator fidelity on natural LLM plans (RQ-D1, no fault injection).

Scores the plans in TravelPlanner's postprocess/example_evaluation.jsonl
(LLM-generated, mostly invalid) twice: the official evaluator reads the
original strings, D's validator reads the parsed, id-based plan. They are
compared per official check category; disagreements are written out for
manual analysis.

A category counts as flagged by D when one of the D checks implementing the
same rule *fails*. D checks that return *unknown* where the official
evaluator passes are counted separately: those are vacuous passes on the
official side (nothing was checked), not disagreements about a rule.

    python scripts/validator_fidelity.py            # all 180 plans
    python scripts/validator_fidelity.py --days 3   # three-day tasks only
    python scripts/validator_fidelity.py --validator llm_judge   # verdict agreement only; needs an LLM
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from common.config import load_config
from common.db import TravelDB
from common.llm import LLMClient
from common.official import official_check
from contracts.interfaces import TaskContext
from contracts.registry import build
from contracts.schemas import CheckResult
from mocks.oracle_constraints import OracleConstraintManager
from modules.d_harness.official_parser import PlanParser

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "third_party" / "TravelPlanner" / "postprocess" / "example_evaluation.jsonl"

Pred = Callable[[CheckResult], bool]


def check(name: str, msg: str | None = None, slot: str | None = None) -> Pred:
    return lambda c: c.check == name and (msg is None or msg in c.message) and (slot is None or c.slot == slot)


# official category -> D checks implementing the same rule
MAPPING: dict[str, list[Pred]] = {
    "is_valid_information_in_sandbox": [check("entity_exists"), check("transport_route", "different route"),
                                        check("transport_route", "distance record"),
                                        check("transport_route", "not in the sandbox")],
    "is_valid_information_in_current_city": [check("entity_city"), check("transport_route", "day's route")],
    "is_reasonable_visiting_city": [check("route", "start at the origin"), check("route", "return to the origin"),
                                    check("route", "revisited"), check("route", "unknown city")],
    "is_valid_restaurants": [check("unique_restaurants")],
    "is_valid_attractions": [check("unique_attractions")],
    "is_valid_accommodation": [check("min_nights")],
    # the official evaluator requires day-1 transport and a day-1 departure from the origin; D's route
    # check covers the case where day 1 is not a travel day at all
    "is_valid_transportation": [check("transport_conflict"), check("complete", slot="day1.transportation"),
                                check("route", "start at the origin")],
    "is_not_absent": [check("days"), check("complete"), check("route", "visited cities"),
                      check("route", "start at the origin")],
    "valid_cost": [check("budget")],
    "valid_room_rule": [check("house_rule")],
    "valid_cuisine": [check("cuisine")],
    "valid_room_type": [check("room_type")],
    "valid_transportation": [check("transportation")],
}
DESTINATION = [check("ext_destination")]  # the official evaluator checks the destination state for 5/7-day trips


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=None, help="only tasks with this many days")
    ap.add_argument("--validator", default="reference", help="reference | llm_judge | llm_judge_thinking (verdicts only)")
    ap.add_argument("--workers", type=int, default=1, help="concurrent validator calls (use ~16 for LLM judges)")
    args = ap.parse_args()

    db = TravelDB()
    validator = build("validator", args.validator, db=db, llm=LLMClient.from_config(load_config("full").get("llm")))
    parser, oracle = PlanParser(db), OracleConstraintManager()
    per_category = args.validator == "reference"  # category mapping is defined for D's own checks
    rows = [json.loads(line) for line in (ROOT / "data" / "travelplanner" / "validation.jsonl").open()]
    examples = [json.loads(line) for line in EXAMPLES.open()]

    per_cat: dict[str, Counter] = defaultdict(Counter)
    overall: Counter = Counter()
    disagreements: list[dict[str, Any]] = []
    items = []
    for ex in examples:
        i = ex["idx"] - 1
        row = rows[i]
        if args.days and row["days"] != args.days:
            continue
        tid = f"validation-{i:03d}"
        spec = oracle.update(row["query"], None, TaskContext(task_id=tid, turn=0, meta={"task": row})).spec
        parsed = parser.parse(ex["plan"], task_id=tid, n_days=row["days"]) if ex["plan"] else None
        items.append((ex, row, spec, parsed))
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        reports = list(pool.map(lambda it: validator.validate(it[2], it[3].plan) if it[3] else None, items))

    for (ex, row, _spec, parsed), report in zip(items, reports, strict=True):
        off = official_check(row, ex["plan"] or [])
        overall["plans"] += 1
        if parsed is None:
            overall["empty"] += 1
            continue
        overall["with_unresolved_entities"] += parsed.unresolved > 0
        overall["with_unknown_transport"] += any(d.transportation and d.transportation.mode == "unknown"
                                                 for d in parsed.plan.days)
        overall[f"official_{'pass' if off['pass'] else 'fail'}__D_{report.verdict}"] += 1
        overall["tokens"] += report.extras.get("tokens", 0)
        if not per_category:
            continue

        for part in ("commonsense", "hard"):
            for cat, (value, msg) in (off[part] or {}).items():
                if value is None:
                    continue
                preds = MAPPING[cat] + (DESTINATION if cat == "is_reasonable_visiting_city" and row["days"] > 3 else [])
                hits = [c for c in report.checks if any(p(c) for p in preds)]
                d_fail = any(c.status == "fail" for c in hits)
                d_unknown = any(c.status == "unknown" for c in hits)
                o_fail = value is False
                if o_fail and not d_fail and d_unknown:
                    per_cat[cat]["official_flags_D_unknown"] += 1  # D does not pass it either
                elif o_fail == d_fail:
                    per_cat[cat]["both_flag" if o_fail else "both_pass"] += 1
                else:
                    per_cat[cat]["official_only" if o_fail else "D_only"] += 1
                    disagreements.append({
                        "idx": ex["idx"], "days": row["days"], "category": cat, "official_says": value,
                        "official_msg": msg, "D": [c.model_dump(exclude_none=True) for c in hits if c.status != "pass"],
                        "parse_issues": parsed.issues,
                    })
                if not o_fail and not d_fail and d_unknown:
                    per_cat[cat]["official_vacuous_D_unknown"] += 1

    out = ROOT / "runs" / f"{time.strftime('%Y%m%d-%H%M%S')}-fidelity{args.days or ''}-{args.validator}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "disagreements.jsonl").write_text("".join(json.dumps(d, ensure_ascii=False) + "\n" for d in disagreements))
    (out / "summary.json").write_text(json.dumps({"overall": overall, "per_category": per_cat}, indent=2))

    print(f"plans: {overall['plans']} (empty {overall['empty']}, with unresolved entities "
          f"{overall['with_unresolved_entities']}, with unknown transport {overall['with_unknown_transport']})")
    print("verdicts (official / D):", {k: v for k, v in overall.items() if k.startswith("official_")})
    print(f"\n{'official category':38s} {'n':>4s} {'agree':>6s} {'both':>5s} {'off only':>8s} {'D only':>7s} "
          f"{'D unknown':>9s}")
    for cat in MAPPING:
        c = per_cat.get(cat)
        if not c:
            continue
        decided = c["both_flag"] + c["both_pass"] + c["official_only"] + c["D_only"]
        unknown = c["official_flags_D_unknown"] + c["official_vacuous_D_unknown"]
        print(f"{cat:38s} {decided + c['official_flags_D_unknown']:4d} "
              f"{(c['both_flag'] + c['both_pass']) / decided:6.1%} {c['both_flag']:5d} "
              f"{c['official_only']:8d} {c['D_only']:7d} {unknown:9d}")
    print("agree = share of plans where both evaluators reach a verdict and agree; "
          "D unknown = D cannot verify (official flagged it, or passed it vacuously)")
    print(f"\n{len(disagreements)} disagreements -> {out / 'disagreements.jsonl'}")


if __name__ == "__main__":
    main()
