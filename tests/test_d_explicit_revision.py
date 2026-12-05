"""A rejected/over-clarified proposal must only be rescued by a fully grounded edit."""

import pytest

from contracts.schemas import (
    Constraint,
    ConstraintDelta,
    ConstraintUpdate,
    DayPlan,
    Plan,
    RequestSpec,
    Transport,
    TripFrame,
)
from modules.d_harness.explicit_revision import recover_explicit_revision


@pytest.fixture
def context():
    previous = RequestSpec(
        task_id="unit",
        turn=1,
        constraint_version=2,
        trip=TripFrame(
            org="Alpha",
            dest="Beta",
            days=3,
            people_number=1,
            dates=["2023-07-03", "2023-07-04", "2023-07-05"],
        ),
        constraints=[
            Constraint(id="c1", type="budget", value=1600),
            Constraint(id="c2", type="house_rule", value="pets"),
        ],
    )
    proposal = ConstraintUpdate(
        spec=previous.model_copy(update={"turn": 2, "ambiguities": ["Which one?"]}),
        delta=ConstraintDelta(),
        extras={"cost": {"llm_calls": 1}},
    )
    plan = Plan(
        task_id="unit",
        plan_version=1,
        days=[
            DayPlan(day=1, current_city="Beta", accommodation="a1", dinner="r1"),
            DayPlan(
                day=2,
                current_city="Beta",
                accommodation="a1",
                dinner="r2",
                lunch="r4",
                attractions=["t1", "t2"],
            ),
            DayPlan(day=3, current_city="Alpha"),
        ],
    )
    return previous, proposal, plan


@pytest.mark.parametrize(
    "text,expect",
    [
        ("Please set the total budget to $1,500.", 1500),
        ("Can we reduce our budget by 25 percent?", 1200),
        ("We can add another $300 to the budget.", 1900),
        ("预算改为1500美元。", 1500),
        ("请把总预算减少20%。", 1280),
    ],
)
def test_recover_budget_preserves_unrelated_constraints_and_provenance(context, text, expect):
    p, a, plan = context
    update = recover_explicit_revision(text, p, a, plan)
    assert update is not None and update.spec.turn == 2 and update.spec.budget() == expect
    assert update.extras["cost"] == a.extras["cost"] and update.extras["ops"][0]["source"] in text
    assert [c.value for c in update.spec.active("house_rule")] == ["pets"]
    assert p.budget() == 1600 and a.spec.ambiguities == ["Which one?"]


@pytest.mark.parametrize(
    "text,slot,kind",
    [
        ("I don't like the dinner on day 1, please replace it.", "day1.dinner", "exclude"),
        ("Pick a different restaurant for lunch on day 2.", "day2.lunch", "exclude"),
        ("换掉第2天的午餐。", "day2.lunch", "exclude"),
        ("We loved the dinner on day 2, please keep it.", "day2.dinner", "lock"),
        ("Keep day 2 lunch.", "day2.lunch", "lock"),
    ],
)
def test_ground_relative_slot_to_shown_plan(context, text, slot, kind):
    p, a, plan = context
    update = recover_explicit_revision(text, p, a, plan)
    assert update is not None
    if kind == "exclude":
        assert update.spec.excluded() == {plan.slot_value(slot)}
    else:
        assert update.spec.locks() == {slot: plan.slot_value(slot)}


@pytest.mark.parametrize(
    "text",
    [
        "Please cut the budget by 20%, but keep the hotel.",
        "保留酒店，同时把总预算降低20%。",
    ],
)
def test_compound_complete_coverage(context, text):
    p, a, plan = context
    update = recover_explicit_revision(text, p, a, plan)
    assert update and update.spec.budget() == 1280
    assert update.spec.locks() == {"day1.accommodation": "a1", "day2.accommodation": "a1"}


def test_releasing_locks_requires_explicit_permission(context):
    p, a, plan = context
    locked = recover_explicit_revision("Keep the hotel.", p, a, plan).spec
    assert recover_explicit_revision("Please find a different hotel.", locked, a, plan) is None
    update = recover_explicit_revision("Unlock the hotel and choose a different hotel.", locked, a, plan)
    assert update and update.spec.locks() == {} and update.spec.excluded() == {"a1"}
    assert (
        recover_explicit_revision("Do not unlock the hotel; find a different hotel.", locked, a, plan) is None
    )


@pytest.mark.parametrize(
    "text",
    [
        "Change the hotel and keep me in one property for all nights.",
        "Please replace lunch on day 3.",  # no meal at the named slot
        "Please replace the attraction on day 2.",  # multiple attractions, singular reference
        "I don't like the attractions on day 2, please replace it.",
        "I don't like the dinner on day 2, please replace them.",
        "Please drop the dinner on day 2.",  # removal is not replacement
        "Change lunch on day 1 or day 2.",
        "If possible: keep the hotel.",
        "Keep the hotel and make sure parking is free.",
        "Give us a hotel under $75 and cut the total budget by $20.",
        "Set the total budget to $1,000 and set the total budget to $3,000.",
        "If the budget is $1,600, please keep the hotel.",
        "The budget is $1,200?",
        "Set the total budget to $1,200 per person.",
        "Reduce the budget by 20% for the first night.",
        "Maybe keep the hotel, and cut the total budget by 20%.",
        "Change the hotel for both nights.",
        "Set the total budget to $1,100. Shared rooms are fine?",
        "I didn't ask to reduce the budget by $125.",
        "Keep the hotel unless it costs more than $150.",
        "降低总预算25%但保留酒店的阳台。",
        "Keep the hotel, but ...",
        "再便宜点。",
        "住宿总价260美元。",
    ],
)
def test_uncertain_or_unsupported_meaning_stays_blocked(context, text):
    assert recover_explicit_revision(text, *context) is None


def test_hotel_reference_and_flights_must_ground_to_plan(context):
    p, a, plan = context
    plan.days[1].accommodation = "other"
    assert recover_explicit_revision("Find a different hotel.", p, a, plan) is None
    assert recover_explicit_revision("Keep both flights.", p, a, plan) is None
    assert recover_explicit_revision("Replace dinner on day 1.", p, a, None) is None


def test_grounded_room_relaxation_preserves_the_remaining_requirements(context):
    p, a, plan = context
    p.constraints.append(Constraint(id="c3", type="room_type", value="not shared room"))
    update = recover_explicit_revision("Shared rooms are fine now, and keep the hotel.", p, a, plan)
    assert update and update.spec.active("room_type") == []
    assert update.spec.budget() == 1600 and len(update.spec.locks()) == 2
    assert [c.value for c in update.spec.active("house_rule")] == ["pets"]
    assert p.active("room_type")[0].value == "not shared room"
    assert recover_explicit_revision("If shared rooms are fine, keep the hotel.", p, a, plan) is None


def test_reject_competing_typed_operations(context):
    assert recover_explicit_revision("We do not want to fly, but flying is fine again.", *context) is None


def test_keep_actual_flights_and_reject_contradictory_ban(context):
    p, a, plan = context
    plan.days[0].transportation = Transport(mode="flight", origin="Alpha", dest="Beta", flight_id="f1")
    plan.days[2].transportation = Transport(mode="flight", origin="Beta", dest="Alpha", flight_id="f2")
    update = recover_explicit_revision("Keep both flights.", p, a, plan)
    assert update and update.spec.locks() == {
        "day1.transportation": plan.slot_value("day1.transportation"),
        "day3.transportation": plan.slot_value("day3.transportation"),
    }
    assert recover_explicit_revision("Keep both flights, but we do not want to fly.", p, a, plan) is None


def test_room_requirement_and_unknown_scope(context):
    p, a, plan = context
    update = recover_explicit_revision("Private rooms only, please.", p, a, plan)
    assert update and [c.value for c in update.spec.active("room_type")] == ["private room"]
    assert recover_explicit_revision("Private rooms only, on day 2.", p, a, plan) is None


def test_entities_and_permissions_remain_in_requested_scope(context):
    p, a, plan = context
    plan.days[1].dinner = plan.days[0].dinner
    assert recover_explicit_revision("Please replace day 1 dinner.", p, a, plan) is None
    plan.days[1].accommodation = "another-property"
    assert recover_explicit_revision("Unlock the hotel.", p, a, plan) is None
    plan.task_id = "a different trip"
    assert recover_explicit_revision("Keep day 2 lunch.", p, a, plan) is None


def test_relative_budget_needs_an_existing_hard_total(context):
    p, a, plan = context
    p.constraints[0].hard = False
    assert recover_explicit_revision("Reduce the budget by 20%.", p, a, plan) is None
    p.constraints.pop(0)
    assert recover_explicit_revision("Reduce the budget by 20%.", p, a, plan) is None
    assert recover_explicit_revision("Set the total budget to $900.", p, a, plan).spec.budget() == 900


def test_plural_pronoun_can_exclude_all_grounded_attractions(context):
    update = recover_explicit_revision("I don't like the attractions on day 2, swap them.", *context)
    assert update and update.spec.excluded() == {"t1", "t2"}
