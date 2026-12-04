"""Check the actual itinerary and database bill after an explicit lodging revision."""

import pytest

from common.config import load_config
from common.trace import read_trace
from contracts.registry import build
from contracts.schemas import Constraint, RepairScope
from modules.d_harness.harness import Harness
from modules.d_harness.validator import ReferenceValidator


def test_nightly_cost_and_same_property_are_checked_independently(mini_db, spec, plan):
    spec.constraints.extend([
        Constraint(id="cap", type="lodging_budget", value=260),
        Constraint(id="stay", type="same_accommodation", value=True),
    ])
    plan.day(1).accommodation = "accommodation_0"  # $200 + $80, below trip budget but above lodging cap
    validator = ReferenceValidator(mini_db)
    checks = {c.check: c for c in validator.validate(spec, plan).checks}
    assert checks["lodging_budget"].actual == 280 and checks["lodging_budget"].status == "fail"
    assert checks["same_accommodation"].status == "fail"
    assert checks["budget"].status == "pass"
    candidates = build("retriever", "retrieval_mvp", db=mini_db).retrieve(spec, 10)
    solver = build("planner", "z3", db=mini_db)
    actual = solver.solve(spec, candidates, plan, RepairScope(level=1), 5)
    assert actual.status == "feasible" and validator.validate(spec, actual.plan).verdict == "pass"
    assert [actual.plan.day(i).accommodation for i in (1, 2)] == ["accommodation_1"] * 2
    # A bound lower than the cheapest available two-night bill is infeasible.
    spec.active("lodging_budget")[0].value = 159
    assert solver.solve(spec, candidates, None, RepairScope(level=0), 5).status == "infeasible"
    plan.day(2).accommodation = None
    assert next(c.status for c in validator.validate(spec, plan).checks if c.check == "lodging_budget") == "unknown"


@pytest.mark.parametrize("message", [
    "两晚住宿加起来最多 260 美元。请按这个总额安排，其他开销照旧。",
    "The two nights are at the same hotel. Please switch both nights to a different hotel and keep me in one place for the whole stay.",
], ids=["cap-only-on-accommodation", "switch-all-nights-to-one-property"])
def test_lodging_revisions_from_chat_reach_a_verified_plan(mini_db, tmp_path, message):
    cfg = load_config("full_rules")
    cfg["features"].update(revision_guard=True, precise_revisions=True)
    session = Harness(cfg, db=mini_db, trace_dir=tmp_path).session("scoped-chat")
    first = session.handle_turn("Plan a trip from Alpha to Beta for two people, for three days starting March 1, 2022. Budget $2,000.")
    assert first.outcome == "success"
    old = first.plan.day(1).accommodation
    assert first.plan.day(2).accommodation == old
    result = session.handle_turn(message)
    assert result.outcome == "success" and result.validation.verdict == "pass"
    assert result.spec.budget() == 2000 and not result.questions
    if message.startswith("两"):
        assert result.spec.lodging_budget() == 260
        bill = sum(mini_db.stay_cost(mini_db.get(result.plan.day(i).accommodation), 2) for i in (1, 2))
        assert bill <= 260
        followup = session.handle_turn("Set the total budget to $1,900.")
        assert followup.outcome == "success" and followup.spec.lodging_budget() == 260
    else:
        new = result.plan.day(1).accommodation
        assert old in result.spec.excluded() and new != old and result.plan.day(2).accommodation == new
        assert result.spec.active("same_accommodation", hard=True)
    evidence = [e["data"] for e in read_trace(session.trace_path) if e["kind"] == "revision_guard"]
    assert evidence[0]["reason"] == "explicit_revision_recovered" and evidence[0]["replayed_ops"]
