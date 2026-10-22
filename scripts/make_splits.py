"""Freeze the course-project task splits (proposal §6.1).

* three_day_dev.json  — 20 three-day validation tasks (7 easy / 7 medium / 6 hard)
* three_day_eval.json — the remaining 40
* unsat_seed.json     — the 12 infeasible 3-day queries from LLM_Formal_Travel_Planner
* revisions_smoke.json — two scripted revision turns for the first 5 dev tasks.
  A harness smoke fixture only; the evaluation revision set is built by the
  team from FlexTravelBench (proposal §6.1).

Each entry keeps the validation index and a hash of the query text so a split
can be checked against the dataset later. Seeded; re-running is a no-op.
"""

from __future__ import annotations

import ast
import csv
import hashlib
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VAL = ROOT / "data" / "travelplanner" / "validation.jsonl"
UNSAT = ROOT / "third_party" / "LLM_Formal_Travel_Planner" / "travelplanner_unsat.csv"
OUT = ROOT / "data" / "splits"
SEED = 5032
DEV_PER_LEVEL = {"easy": 7, "medium": 7, "hard": 6}


def task_id(split: str, idx: int) -> str:
    return f"{split}-{idx:03d}"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rows = [json.loads(line) for line in VAL.open(encoding="utf-8")]
    three = [(i, r) for i, r in enumerate(rows) if r["days"] == 3]
    assert len(three) == 60, len(three)

    rng = random.Random(SEED)
    dev, ev = [], []
    for level, n_dev in DEV_PER_LEVEL.items():
        group = [(i, r) for i, r in three if r["level"] == level]
        rng.shuffle(group)
        dev += group[:n_dev]
        ev += group[n_dev:]

    def entry(i: int, r: dict) -> dict:
        lc = r["local_constraint"]
        lc = ast.literal_eval(lc) if isinstance(lc, str) else lc
        return {
            "task_id": task_id("validation", i),
            "index": i,
            "level": r["level"],
            "people_number": r["people_number"],
            "budget": r["budget"],
            "local_constraint": lc,
            "query_sha1": hashlib.sha1(r["query"].encode()).hexdigest()[:10],
        }

    (OUT / "three_day_dev.json").write_text(json.dumps([entry(i, r) for i, r in sorted(dev)], indent=1))
    (OUT / "three_day_eval.json").write_text(json.dumps([entry(i, r) for i, r in sorted(ev)], indent=1))

    if UNSAT.exists():
        with UNSAT.open(encoding="utf-8") as f:
            unsat = [ast.literal_eval(row["query"]) for row in csv.DictReader(f)]
        (OUT / "unsat_seed.json").write_text(
            json.dumps([{"task_id": f"unsat-{k:02d}", **q} for k, q in enumerate(unsat)], indent=1)
        )

    smoke = {
        task_id("validation", i): [
            {"text": "Please cut the budget by 20%, but keep the hotel.",
             "ops": [{"op": "scale_budget", "factor": 0.8}, {"op": "lock", "field": "accommodation"}]},
            {"text": "I don't like the lunch on day 2, please replace it.",
             "ops": [{"op": "exclude", "slot": "day2.lunch"}]},
        ]
        for i, _ in sorted(dev)[:5]
    }
    (OUT / "revisions_smoke.json").write_text(json.dumps(smoke, indent=1))
    print(f"dev {len(dev)}, eval {len(ev)}, unsat {len(unsat) if UNSAT.exists() else 'n/a'}, "
          f"smoke scenarios {len(smoke)} -> {OUT}")


if __name__ == "__main__":
    main()
