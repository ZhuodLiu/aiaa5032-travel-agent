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


def check(text, previous, current, plan=None, history=None, *, precise=False):
    before, after = previous.model_dump(), current.model_dump()
    result = revision_guard(text, previous, ConstraintUpdate(spec=current, delta=ConstraintDelta()), plan, history,
                            precise=precise)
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


@pytest.mark.parametrize("message,before,after,allowed", [
    ("Shared rooms are fine now, and you can change the hotel.", "not shared room", None, True),
    ("Shared rooms are fine now.", "not shared room", "shared room", False),
    ("Shared rooms are fine now.", "entire room", None, False),
    ("I no longer need a private room.", "private room", None, True),
    ("I no longer need a private room.", "private room", "shared room", False),
    ("The room type no longer matters.", "entire room", None, True),
    ("Any type of room is fine.", "private room", None, True),
    ("Book a whole apartment instead.", "private room", "entire room", True),
    ("Book a whole apartment instead.", "private room", None, False),
    ("Do not book a whole apartment.", "private room", "entire room", False),
    ("Switch to a private room.", "shared room", "private room", True),
    ("Switch to a private room.", "shared room", "not shared room", False),
    ("Only on the first night, a private room would be fine.", "entire room", "private room", False),
    ("Shared rooms would be fine if the hotel is downtown.", "not shared room", None, False),
    ("Private rooms only, please.", "not shared room", "private room", True),
    ("房型不限。", "private room", None, True),
    ("合住房间也可以了。", "not shared room", None, True),
    ("请换成整套公寓。", "private room", "entire room", True),
    ("If it is near the station, book a whole apartment.", "private room", "entire room", False),
    ("Only on the first night, switch to a whole home.", "private room", "entire room", False),
    ("I don't mind sharing a room now.", "not shared room", None, True),
    ("I don't mind sharing a room now.", "not shared room", "shared room", False),
    ("I no longer need a private room; book a whole apartment.", "private room", "entire room", True),
    ("Any room type is fine, except I still need a private room.", "entire room", None, False),
    ("不要换成整套公寓。", "private room", "entire room", False),
])
def test_room_release_matches_requested_new_state(message, before, after, allowed):
    old = state(requirement("room_type", before))
    new = state(requirement("room_type", after)) if after else state()
    assert check(message, old, new, precise=True) == (None if allowed else "unconfirmed_constraint_change")


def test_explicit_room_release_does_not_authorize_other_hard_constraint_loss():
    old = state(requirement("room_type", "not shared room"), requirement("house_rule", "pets"))
    assert check("Shared rooms are fine now.", old, state(), precise=True) == "unconfirmed_constraint_change"


def test_frozen_rule_remains_available_as_a_comparison():
    old = state(requirement("room_type", "not shared room"))
    assert check("Shared rooms are fine now.", old, state()) == "unconfirmed_constraint_change"
    assert check("Shared rooms are fine now.", old, state(), precise=True) is None


@pytest.fixture
def shown_itinerary():
    return Plan(task_id="example", plan_version=1, days=[
        DayPlan(day=1, current_city="B", accommodation="h", lunch="restaurant_0"),
        DayPlan(day=2, current_city="B", accommodation="h", breakfast="restaurant_1", dinner="restaurant_2",
                attractions=["attraction_1", "attraction_2"]),
    ])


@pytest.mark.parametrize("text,expected", [
    ("I didn't enjoy the lunch on day 1, please swap it.", None),
    ("We loved the dinner on day 2, please keep it.", None),
    ("我不喜欢第二日早餐，请换掉它。", None),
    ("我很喜欢这家酒店，请保留它。", None),
    ("I loved our hotel. Please keep it.", None),
    ("I enjoyed this hotel, please keep it.", None),
    ("My lunch on day 1 and the dinner on day 2, please change it.", "unresolved_item"),
    ("I dislike day 1 and day 2 breakfast, please replace it.", "unresolved_item"),
    ("I dislike breakfasts in hotels, please replace it.", "unresolved_item"),
    ("I'm not referring to the lunch on day 1, please swap it.", "unresolved_item"),
    ("The lunch on day 1 is optional. Please replace it.", "unresolved_item"),
    ("The breakfast on day 1, please replace it.", "unresolved_item"),
    ("The attraction on day 2, please replace it.", "unresolved_item"),
    ("第二天的早餐和晚餐，请换掉它。", "unresolved_item"),
])
def test_current_message_must_identify_one_shown_item(text, expected, shown_itinerary):
    # An older, unambiguous discussion cannot rescue a contradictory current reference.
    older = [{"role": "user", "text": "Please replace the hotel."}]
    assert check(text, state(), state(), shown_itinerary, older) == expected


def test_hotel_reference_respects_multiple_stays_and_user_locks(shown_itinerary):
    text = "I disliked this hotel, please replace it."
    locks = [requirement("lock", {"slot": f"day{i}.accommodation", "value": "h"}) for i in (1, 2)]
    prev = state(*locks)
    assert check(text, prev, prev, shown_itinerary) == "locked_replacement"
    shown_itinerary.days[1].accommodation = "another-hotel"
    assert check(text, state(), state(), shown_itinerary) == "unresolved_item"
