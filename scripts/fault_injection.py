"""Fault-injection experiment for the validator (module D).

1. Plan each task of a split with a harness config and keep plans the
   validator accepts (seed plans).
2. Apply every fault operator in modules/d_harness/faults.py.
3. Score each clean and faulty plan with (a) the validator under test and (b)
   the official TravelPlanner evaluator, and report recall per fault type and
   false alarms. "right check" = flagged for the injected reason (for the LLM
   judge: the matching rule number).

    python scripts/fault_injection.py --split dev
    python scripts/fault_injection.py --split dev --validator llm_judge   # needs an LLM endpoint
"""

from __future__ import annotations

import argparse
import json
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from common.config import load_config
from common.db import TravelDB
from common.llm import LLMClient
from common.official import official_check
from contracts.registry import build
from modules.d_harness import Harness
from modules.d_harness.faults import Fault, inject_all
from modules.d_harness.judge import JUDGE_RULE_OF_CHECK
from modules.d_harness.official_format import spec_to_query, to_official

ROOT = Path(__file__).resolve().parents[1]
SPLITS = {"dev": "three_day_dev.json", "eval": "three_day_eval.json"}


def right_check(report, fault: Fault | None) -> bool:
    """Did the validator flag the fault for the right reason? (always true on clean plans)"""
    if fault is None:
        return True
    if fault.expect_status == "unknown":
        return report.verdict == "insufficient_info"
    flagged = {c.check for c in report.checks if c.status in ("fail", "unknown")}
    if fault.expect in flagged:
        return True
    rule = JUDGE_RULE_OF_CHECK.get(fault.expect)  # LLM judge: rule numbers instead of check names
    return rule is not None and f"judge_rule_{rule}" in flagged


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="dev")
    ap.add_argument("--config", default="full", help="config used to produce the seed plans")
    ap.add_argument("--validator", default="reference", help="validator under test: reference | llm_judge")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--workers", type=int, default=1, help="concurrent validator calls (use ~16 for LLM judges)")
    args = ap.parse_args()

    db = TravelDB()
    llm = LLMClient.from_config(load_config(args.config).get("llm"))
    validator = build("validator", args.validator, db=db, llm=llm)
    with (ROOT / "data" / "travelplanner" / "validation.jsonl").open(encoding="utf-8") as f:
        rows = [json.loads(line) for line in f]
    split = ROOT / "data" / "splits" / SPLITS.get(args.split, args.split)
    tasks = json.loads(split.read_text())[: args.limit]
    run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-faults-{args.validator}"
    harness = Harness(args.config, db=db, trace_dir=ROOT / "runs" / "traces", run_id=run_id)

    cases: list[tuple[dict[str, Any], str, Any, Any, Fault | None, bool]] = []
    for t in tasks:
        res = harness.session(t["task_id"], meta={"task": rows[t["index"]]}).handle_turn(rows[t["index"]]["query"])
        if res.outcome != "success" or res.plan is None or res.spec is None:
            continue
        cases.append((t, "clean", res.spec, res.plan, None, True))
        cases += [(t, f.name, f.spec, f.plan, f, f.official_scope) for f in inject_all(db, res.spec, res.plan)]

    def judge(case: tuple) -> Any:
        _, _, spec, plan, _, _ = case
        return validator.validate(spec, plan)

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        reports = list(pool.map(judge, cases))

    records: list[dict[str, Any]] = []
    for (t, name, spec, plan, fault, official_scope), report in zip(cases, reports, strict=True):
        off = official_check(spec_to_query(spec, t["level"]), to_official(plan, db))
        records.append({
            "task_id": t["task_id"], "fault": name, "official_scope": official_scope,
            "validator_verdict": report.verdict,
            "validator_detects": report.verdict != "pass",
            "validator_right_check": right_check(report, fault),
            "official_detects": not off["pass"],
            "validator_tokens": report.extras.get("tokens", 0),
            "validator_flags": sorted({c.check for c in report.checks if c.status != "pass"}),
        })

    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by[r["fault"]].append(r)
    print(f"{'fault':24s} {'n':>3s}  {'validator':>9s}  {'right check':>11s}  {'official':>8s}  official rule exists")
    table = {}
    for name, rs in by.items():
        n = len(rs)
        v = sum(r["validator_detects"] for r in rs) / n
        rc = sum(r["validator_right_check"] for r in rs) / n
        o = sum(r["official_detects"] for r in rs) / n
        label = "(false alarm rate)" if name == "clean" else ""
        print(f"{name:24s} {n:3d}  {v:9.0%}  {rc:11.0%}  {o:8.0%}  {'yes' if rs[0]['official_scope'] else 'no'} {label}")
        table[name] = {"n": n, "validator": v, "validator_right_check": rc, "official": o,
                       "official_rule_exists": rs[0]["official_scope"]}
    tokens = sum(r["validator_tokens"] for r in records)
    if tokens:
        print(f"validator LLM tokens: {tokens} total, {tokens / len(records):.0f} per plan")
    out = ROOT / "runs" / run_id
    out.mkdir(parents=True, exist_ok=True)
    (out / "records.jsonl").write_text("\n".join(json.dumps(r) for r in records) + "\n")
    (out / "summary.json").write_text(json.dumps({"validator": args.validator, "per_fault": table}, indent=2))
    print(f"results: {out}")


if __name__ == "__main__":
    main()
