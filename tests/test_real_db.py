"""Checks against the real database and the official evaluator (local only;
skipped in CI). Slow: the official evaluator loads the CSVs (~10 s)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def dev_rows():
    rows = [json.loads(line) for line in (ROOT / "data" / "travelplanner" / "validation.jsonl").open()]
    dev = json.loads((ROOT / "data" / "splits" / "three_day_dev.json").read_text())
    return [(t, rows[t["index"]]) for t in dev[:3]]


def test_harness_plans_pass_the_official_evaluator(dev_rows, tmp_path):
    from common.official import official_check
    from modules.d_harness import Harness
    from modules.d_harness.official_format import to_official

    h = Harness("full", trace_dir=tmp_path, run_id="realdb")
    for t, row in dev_rows:
        r = h.session(t["task_id"], meta={"task": row}).handle_turn(row["query"])
        assert r.outcome == "success", (t["task_id"], r.message)
        off = official_check(row, to_official(r.plan, h.db))
        assert off["pass"], (t["task_id"], off)


def test_official_flags_what_it_has_rules_for(dev_rows, tmp_path):
    from common.official import official_check
    from modules.d_harness import Harness, faults
    from modules.d_harness.official_format import spec_to_query, to_official

    h = Harness("full", trace_dir=tmp_path, run_id="realdb-faults")
    t, row = dev_rows[0]
    r = h.session(t["task_id"], meta={"task": row}).handle_turn(row["query"])
    for fault in faults.inject_all(h.db, r.spec, r.plan):
        if fault.official_scope:
            off = official_check(spec_to_query(fault.spec, t["level"]), to_official(fault.plan, h.db))
            assert not off["pass"], fault.name
