"""Validator tests on the mini world: the clean plan passes, and every fault
operator is caught by the check it targets (a miniature fault-injection set)."""

from __future__ import annotations

import pytest

from contracts.schemas import Constraint, Transport
from modules.d_harness import faults
from modules.d_harness.validator import ReferenceValidator


def failing(report):
    return {c.check for c in report.checks if c.status == "fail"}


def test_clean_plans_pass(mini_db, spec, plan, flight_plan):
    for p, cost in [(plan, 450), (flight_plan, 840)]:
        r = ReferenceValidator(mini_db).validate(spec, p)
        assert r.verdict == "pass", [c for c in r.checks if c.status != "pass"]
        assert r.recomputed_cost == cost


@pytest.mark.parametrize("op", faults.OPERATORS, ids=lambda f: f.__name__)
def test_fault_operator_is_detected(op, mini_db, spec, plan, flight_plan):
    applied = [f for p in (plan, flight_plan) if (f := op(mini_db, spec, p)) is not None]
    assert applied, f"{op.__name__} applies to neither mini plan"
    for fault in applied:
        r = ReferenceValidator(mini_db).validate(fault.spec, fault.plan)
        flagged = {c.check for c in r.checks if c.status == fault.expect_status}
        assert fault.expect in flagged, (fault.name, [c for c in r.checks if c.status != "pass"])
        assert r.verdict == ("insufficient_info" if fault.expect_status == "unknown" else "violation")


def test_reports_every_violation_not_just_the_first(mini_db, spec, plan):
    p = plan.model_copy(deep=True)
    p.day(2).lunch = "restaurant_0"  # duplicate of breakfast
    p.day(2).dinner = "restaurant_6"  # restaurant in the origin city
    p.day(2).attractions = ["attraction_0", "attraction_0"]
    r = ReferenceValidator(mini_db).validate(spec, p)
    assert {"unique_restaurants", "entity_city", "unique_attractions"} <= failing(r)
    assert set(r.violated_slots) >= {"day2.lunch", "day2.dinner", "day2.attractions"}


def test_flight_date_is_checked(mini_db, spec, plan):
    p = plan.model_copy(deep=True)
    p.day(1).transportation = Transport(mode="flight", origin="Alpha", dest="Beta", flight_id="F0000001")
    p.day(3).transportation = Transport(mode="flight", origin="Beta", dest="Alpha", flight_id="F0000004")  # 03-02
    r = ReferenceValidator(mini_db).validate(spec, p)
    assert failing(r) == {"ext_flight_date"}


def test_missing_data_is_never_a_vacuous_pass(mini_db, spec, plan):
    p = plan.model_copy(deep=True)
    p.day(2).dinner = "restaurant_404"
    r = ReferenceValidator(mini_db).validate(spec, p)
    budget = next(c for c in r.checks if c.check == "budget")
    assert budget.status == "unknown"  # the official scorer would add 0 and pass the budget
    assert r.recomputed_cost is None
    assert r.verdict == "violation"  # entity_exists fails


def test_unknown_transport_mode_is_not_a_vacuous_pass(mini_db, spec, plan):
    # e.g. an LLM wrote "Rental Car, from Alpha to Beta": the official evaluator neither checks
    # nor prices such a leg; D reports it as outside the sandbox and the budget as unverifiable
    p = plan.model_copy(deep=True)
    p.day(1).transportation = Transport(mode="unknown", origin="Alpha", dest="Beta")
    spec.constraints.append(Constraint(id="c2", type="transportation", value="no flight"))
    r = ReferenceValidator(mini_db).validate(spec, p)
    assert "transport_route" in failing(r)
    statuses = {c.check: c.status for c in r.checks if c.check in ("budget", "transportation")}
    assert statuses == {"budget": "unknown", "transportation": "unknown"}
    assert r.verdict == "violation"


@pytest.mark.parametrize("value, ok", [("private room", True), ("entire room", False), ("not shared room", True)])
def test_room_type_rules(mini_db, spec, plan, value, ok):
    spec.constraints.append(Constraint(id="c2", type="room_type", value=value))
    r = ReferenceValidator(mini_db).validate(spec, plan)
    assert ("room_type" in failing(r)) is (not ok)


def test_cuisine_ignores_meals_at_origin(mini_db, spec, plan):
    p = plan.model_copy(deep=True)
    p.day(1).dinner = "restaurant_6"  # Chinese, but in Alpha (the origin)
    p.day(2).breakfast = "restaurant_4"  # drop both Chinese places in Beta
    p.day(2).dinner = "restaurant_5"
    spec.constraints.append(Constraint(id="c2", type="cuisine", value=["Chinese"]))
    r = ReferenceValidator(mini_db).validate(spec, p)
    assert "cuisine" in failing(r)
