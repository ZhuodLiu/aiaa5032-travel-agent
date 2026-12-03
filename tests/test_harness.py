"""End-to-end harness tests with the mock modules on the mini world.

Turn 0 (k=3 candidates per pool): cheapest feasible plan, then the
preference upgrade moves to the best-rated hotel -> $690. The turn-1 cut to
$600 with the hotel locked can only be met by a targeted expansion of the
restaurant pool followed by a local (level-1) repair of one meal.
"""

from __future__ import annotations

import pytest

from common.trace import read_trace, verify_chain
from modules.d_harness import Harness


@pytest.fixture
def session(mini_db, mini_cfg, task, tmp_path):
    h = Harness(mini_cfg, db=mini_db, trace_dir=tmp_path, run_id="test")
    return h.session("mini-001", meta={"task": task})


def test_initial_plan(session, task):
    r = session.handle_turn(task["query"])
    assert r.outcome == "success", r.message
    assert r.validation.verdict == "pass"
    assert r.validation.recomputed_cost <= 1000


def test_revision_cycle(session, task):
    r0 = session.handle_turn(task["query"])
    hotel = r0.plan.day(1).accommodation

    # budget cut that the current candidates cannot meet -> widen 1..3, expand restaurants, repair locally
    assert r0.validation.recomputed_cost == 690
    r1 = session.handle_turn("Budget is now $600, keep the hotel.",
                             meta={"revision": [{"op": "set_budget", "value": 600}, {"op": "lock", "field": "accommodation"}]})
    assert r1.outcome == "success", r1.message
    assert r1.validation.recomputed_cost <= 600
    assert r1.plan.day(1).accommodation == hotel and r1.plan.day(2).accommodation == hotel
    assert r1.budget.expansions == 1
    assert len(r1.changed_slots) == 1  # Z3 changes one meal; tied meal assignments may vary
    assert r1.changed_slots[0].startswith("day2.")

    # replace one entity: exactly that slot changes
    lunch = r1.plan.day(2).lunch
    r2 = session.handle_turn("Replace the lunch on day 2.", meta={"revision": [{"op": "exclude", "slot": "day2.lunch"}]})
    assert r2.outcome == "success", r2.message
    assert r2.changed_slots == ["day2.lunch"]
    assert r2.plan.day(2).lunch != lunch

    # an impossible budget fails with an honest, scoped explanation
    r3 = session.handle_turn("Make it $100.", meta={"revision": [{"op": "set_budget", "value": 100}]})
    assert r3.outcome == "failure"
    assert r3.extras["kind"] == "infeasible"
    assert r3.extras["proved"] is True  # Z3 exhaustively proved infeasibility in the supplied candidates
    assert session.accepted_plan.plan_version == r2.plan.plan_version  # the user keeps the last good plan


def test_clarification(session, task):
    session.handle_turn(task["query"])
    r = session.handle_turn("A bit cheaper?", meta={"revision": [{"op": "ambiguous", "question": "How much cheaper?"}]})
    assert r.outcome == "clarify"
    assert r.questions == ["How much cheaper?"]


def test_trace_is_hash_chained(session, task):
    session.handle_turn(task["query"])
    events = read_trace(session.trace_path)
    assert [e["kind"] for e in events][:5] == ["parse", "retrieve", "solve", "validate", "decide"]
    assert verify_chain(session.trace_path)
    lines = session.trace_path.read_text().splitlines()
    session.trace_path.write_text("\n".join(lines[:2] + lines[3:]) + "\n")  # drop one event
    assert not verify_chain(session.trace_path)


def test_fixed_workflow_does_not_loop(mini_db, mini_cfg, task, tmp_path):
    mini_cfg["features"]["validation_feedback"] = False
    s = Harness(mini_cfg, db=mini_db, trace_dir=tmp_path, run_id="fixed").session("mini-002", meta={"task": task})
    s.handle_turn(task["query"])
    r = s.handle_turn("Budget is now $400.", meta={"revision": [{"op": "set_budget", "value": 400}]})
    assert r.outcome == "failure" and r.extras["kind"] == "fixed_workflow"
    assert r.budget.expansions == 0
