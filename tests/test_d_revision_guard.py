"""Adversarial proposed updates, using only hand-authored user turns."""
import pytest

from contracts.schemas import (
    Constraint,
    ConstraintDelta,
    ConstraintUpdate,
    DayPlan,
    Plan,
    RequestSpec,
    TripFrame,
)
from modules.d_harness.revision_guard import revision_guard


def requirement(kind, value):
    return Constraint(id=f"{kind}:{value}", type=kind, value=value)


def state(*constraints):
    return RequestSpec(task_id="example", trip=TripFrame(org="A", dest="B", days=2,
                       dates=["2022-01-01", "2022-01-02"], people_number=1),
                       turn=1, constraint_version=2, constraints=list(constraints))


def check(text, previous, current, plan=None, history=None):
    before, after = previous.model_dump(), current.model_dump()
    result = revision_guard(text, previous, ConstraintUpdate(spec=current, delta=ConstraintDelta()), plan, history)
    assert previous.model_dump() == before and current.model_dump() == after
    return result[0] if result else None


@pytest.mark.parametrize("text,expected", [
    ("Could we make the trip a bit cheaper?", "unspecified_budget"),
    ("便宜一点。", "unspecified_budget"),
    ("Lower the budget, by $50.", None),
    ("Make it cheaper by cutting the budget in half.", None),
    ("Keep that one.", "unresolved_item"),
    ("We need free parking.", "unverifiable_amenity"),
    ("我们希望酒店有健身房。", "unverifiable_amenity"),
    ("We don't want a hotel with a pool.", None),
    ("The gym is optional.", None),
])
def test_new_request_requires_grounding(text, expected):
    assert check(text, state(), state()) == expected


def test_existing_question_and_unambiguous_antecedent():
    plan = Plan(task_id="example", plan_version=1, days=[DayPlan(day=1, current_city="B", accommodation="h")])
    proposal = state()
    proposal.ambiguities = ["Which night?"]
    assert check("Keep that one.", state(), proposal, plan) is None
    assert check("Keep that one.", state(), state(), plan, [{"role": "user", "text": "Please replace the hotel."}]) is None
    prev = state(requirement("budget", 500))
    prev.ambiguities = ["What total budget should I use, or by what amount or percentage should I change it?"]
    assert check("Yes", prev, state(requirement("budget", 350))) == "missing_clarification_detail"


@pytest.mark.parametrize("text,drop,expected", [
    ("Please unlock the hotel.", [1, 2], None),
    ("Do not unlock the hotel.", [1, 2], "unconfirmed_unlock"),
    ("不要解锁酒店。", [1, 2], "unconfirmed_unlock"),
    ("Unlock the second night's hotel.", [2], None),
    ("Unlock the second night's hotel.", [1, 2], "unconfirmed_unlock"),
    ("解锁第2天的酒店。", [2], None),
    ("解锁第2天的酒店。", [1, 2], "unconfirmed_unlock"),
])
def test_release_must_address_dropped_locks(text, drop, expected):
    locks = [requirement("lock", {"slot": f"day{i}.accommodation", "value": f"h{i}"}) for i in (1, 2)]
    assert check(text, state(*locks), state(*(v for i, v in enumerate(locks, 1) if i not in drop))) == expected


def test_prior_confirmation_is_scoped_to_the_named_lock():
    lock = requirement("lock", {"slot": "day1.accommodation", "value": "h1"})
    prev = state(lock)
    prev.ambiguities = ["You previously locked day1.accommodation. Should I release that lock?"]
    assert check("Yes.", prev, state()) is None
    prev.ambiguities = ["You requested a change to the budget. What amount should I use?"]
    assert check("Yes.", prev, state()) == "unconfirmed_unlock"


def test_previous_hard_requirements_are_reviewed_at_value_level():
    pets, smoking = requirement("house_rule", "pets"), requirement("house_rule", "smoking")
    avoid = requirement("exclude_entity", "restaurant_2")
    prev = state(pets, smoking, avoid)
    assert check("Drop the smoking requirement.", prev, state(pets, avoid)) is None
    assert check("Drop the smoking requirement.", prev, state(avoid)) == "unconfirmed_constraint_change"
    assert check("Drop the smoking requirement.", prev, state(pets)) == "unconfirmed_constraint_change"
    assert check("Allow restaurant_2 again.", prev, state(pets, smoking)) is None
    assert check("No longer require French cuisine.", state(requirement("cuisine", ["French", "Italian"])),
                 state(requirement("cuisine", ["Italian"]))) is None


def test_modifying_a_cap_does_not_authorize_dropping_it():
    prev = state(requirement("budget", 100))
    assert check("Set the budget to $150.", prev, state()) == "unconfirmed_constraint_change"
    assert check("Set the budget to $150.", prev, state(requirement("budget", 150))) is None
    assert check("Remove the budget cap.", prev, state()) is None
    assert check("The hotel is $150.", prev, state(requirement("budget", 150))) == "unconfirmed_constraint_change"
