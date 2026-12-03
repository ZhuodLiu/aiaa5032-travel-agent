from __future__ import annotations

from contracts.registry import build
from contracts.schemas import Constraint, RepairScope
from modules.c_planner import Z3Planner
from modules.d_harness.validator import ReferenceValidator


def solve(db, spec, candidates, prev=None, scope=None):
    planner = build("planner", "z3", db=db)
    return planner.solve(spec, candidates, prev, scope or RepairScope(level=0), 5)


def test_fresh_plan_is_exact_and_valid(mini_db, spec):
    spec.trip.dates = ["2022-03-01", "2022-03-02", "2022-03-03"]
    retriever = build("retriever", "fixed_topk", db=mini_db)
    candidates = retriever.retrieve(spec, 3)

    result = solve(mini_db, spec, candidates)
    assert result.status == "feasible"
    assert result.optimal is True and result.total_cost == 690
    assert isinstance(build("planner", "z3", db=mini_db), Z3Planner)
    assert ReferenceValidator(mini_db).validate(spec, result.plan).verdict == "pass"


def test_budget_infeasibility_is_proved_in_candidates(mini_db, spec):
    spec.trip.dates = ["2022-03-01", "2022-03-02", "2022-03-03"]
    spec.active("budget")[-1].value = 1
    retriever = build("retriever", "fixed_topk", db=mini_db)
    candidates = retriever.retrieve(spec, 3)

    result = solve(mini_db, spec, candidates)
    assert result.status == "infeasible"
    assert result.conflict is not None
    assert result.conflict.constraint_ids == ["c1"]
    assert "restaurant:Beta" in result.conflict.pool_keys


def test_cuisine_room_and_house_rules_are_enforced(mini_db, spec):
    spec.trip.dates = ["2022-03-01", "2022-03-02", "2022-03-03"]
    spec.constraints += [
        Constraint(id="c2", type="cuisine", value=["Chinese", "Mexican"]),
        Constraint(id="c3", type="room_type", value="private room"),
        Constraint(id="c4", type="house_rule", value="smoking"),
    ]
    retriever = build("retriever", "fixed_topk", db=mini_db)
    candidates = retriever.retrieve(spec, 6)

    result = solve(mini_db, spec, candidates)
    assert result.status == "feasible"
    report = ReferenceValidator(mini_db).validate(spec, result.plan)
    assert report.verdict == "pass", [c for c in report.checks if c.status != "pass"]
    assert result.plan.day(1).accommodation == "accommodation_1"


def test_repair_changes_only_the_requested_slot(mini_db, spec, plan):
    spec.trip.dates = ["2022-03-01", "2022-03-02", "2022-03-03"]
    spec.constraints.append(Constraint(id="c2", type="exclude_entity", value=plan.day(2).lunch))
    retriever = build("retriever", "fixed_topk", db=mini_db)
    candidates = retriever.retrieve(spec, 6)

    result = solve(
        mini_db,
        spec,
        candidates,
        prev=plan,
        scope=RepairScope(level=1, editable_slots=["day2.lunch"]),
    )
    assert result.status == "feasible"
    assert result.changed_slots == ["day2.lunch"]
    assert result.plan.day(2).lunch != plan.day(2).lunch


def test_solver_reports_unsupported_route_shape(mini_db, spec):
    spec.trip.visiting_city_number = 2
    candidates = build("retriever", "fixed_topk", db=mini_db).retrieve(spec, 3)
    result = solve(mini_db, spec, candidates)
    assert result.status == "error"


def test_lock_never_relaxes_hard_filters(mini_db, spec):
    spec.trip.dates = ["2022-03-01", "2022-03-02", "2022-03-03"]
    spec.constraints += [
        Constraint(id="c2", type="lock", value={"slot": "day1.accommodation", "value": "accommodation_2"}),
        Constraint(id="c3", type="lock", value={"slot": "day2.accommodation", "value": "accommodation_2"}),
    ]
    candidates = build("retriever", "fixed_topk", db=mini_db).retrieve(spec, 6)

    result = solve(mini_db, spec, candidates)
    assert result.status == "infeasible"
    assert "accommodation:Beta" in result.conflict.pool_keys


def test_four_cuisines_use_optional_travel_day_meal(mini_db, spec):
    spec.trip.dates = ["2022-03-01", "2022-03-02", "2022-03-03"]
    spec.constraints.append(
        Constraint(id="c2", type="cuisine", value=["Chinese", "Italian", "American", "Mexican"])
    )
    candidates = build("retriever", "retrieval_mvp", db=mini_db).retrieve(spec, 6)

    result = solve(mini_db, spec, candidates)
    assert result.status == "feasible"
    report = ReferenceValidator(mini_db).validate(spec, result.plan)
    assert report.verdict == "pass", [c for c in report.checks if c.status != "pass"]


def test_level0_fresh_solve_with_prev_plan_allows_rebuilding(mini_db, spec, plan):
    spec.trip.dates = ["2022-03-01", "2022-03-02", "2022-03-03"]
    spec.constraints.append(Constraint(id="c2", type="exclude_entity", value=plan.day(2).lunch))
    candidates = build("retriever", "retrieval_mvp", db=mini_db).retrieve(spec, 6)

    result = solve(mini_db, spec, candidates, prev=plan, scope=RepairScope(level=0))
    assert result.status == "feasible"
    assert result.plan.day(2).lunch != plan.day(2).lunch
    assert ReferenceValidator(mini_db).validate(spec, result.plan).verdict == "pass"
