"""Malformed references in the synthetic two-city database still produce a full report."""

import pytest

from contracts.schemas import Constraint
from modules.d_harness.validator import ReferenceValidator


@pytest.mark.parametrize(
    ("field", "expected", "wrong_ids", "unverified"),
    [
        ("breakfast", "restaurant", ("attraction_0", "accommodation_1", "F0000001"),
         {"entity_city", "unique_restaurants"}),
        ("attractions", "attraction", ("restaurant_0", "accommodation_1", "F0000001"),
         {"entity_city", "unique_attractions"}),
        ("accommodation", "accommodation", ("attraction_0", "restaurant_0", "F0000001"),
         {"entity_city", "min_nights", "house_rule", "room_type"}),
        ("transportation", "flight", ("attraction_0", "restaurant_0", "accommodation_1"),
         {"transport_route", "ext_flight_date"}),
    ],
)
def test_all_cross_kind_references(mini_db, spec, flight_plan, field, expected, wrong_ids, unverified):
    spec.constraints.extend([
        Constraint(id="room", type="room_type", value="private room"),
        Constraint(id="house", type="house_rule", value="pets"),
    ])
    for entity_id in wrong_ids:
        plan = flight_plan.model_copy(deep=True)
        day = plan.day(1 if field == "transportation" else 2)
        slot = f"day{day.day}.{field}"
        if field == "transportation":
            day.transportation.flight_id = entity_id
        else:
            setattr(day, field, [entity_id] if field == "attractions" else entity_id)
        report = ReferenceValidator(mini_db).validate(spec, plan)
        assert report.verdict == "violation"
        assert report.violated_slots == [slot]
        errors = [r for r in report.checks if r.check == "entity_exists" and r.status == "fail"]
        assert [(r.slot, r.actual, r.expected) for r in errors] == [(slot, entity_id, expected)]
        assert unverified <= {r.check for r in report.checks if r.slot == slot and r.status == "unknown"}
        budget = next(r for r in report.checks if r.check == "budget")
        if field == "attractions":
            assert report.recomputed_cost == 840 and budget.status == "pass"
        else:
            assert report.recomputed_cost is None and budget.status == "unknown"
            assert slot in budget.message


def test_shared_id_typed_per_slot_in_both_traversal_orders(mini_db, spec, flight_plan):
    # Wrong reference precedes the valid meal. A later attraction uses the same ID again.
    flight_plan.day(1).transportation.flight_id = "restaurant_2"
    flight_plan.day(3).attractions = ["restaurant_2"]
    spec.constraints.append(Constraint(id="food", type="cuisine", value=["Italian"]))
    report = ReferenceValidator(mini_db).validate(spec, flight_plan)
    assert report.violated_slots == ["day1.transportation", "day3.attractions"]
    assert {r.slot: r.expected for r in report.checks if r.check == "entity_exists"} == {
        "day1.transportation": "flight", "day3.attractions": "attraction",
    }
    assert next(r for r in report.checks if r.check == "cuisine").status == "pass"


def test_wrong_kind_meal_does_not_assert_an_unverifiable_cuisine(mini_db, spec, plan):
    plan.day(2).lunch = "attraction_0"
    spec.constraints.append(Constraint(id="food", type="cuisine", value=["Italian"]))
    report = ReferenceValidator(mini_db).validate(spec, plan)
    cuisine = next(r for r in report.checks if r.check == "cuisine")
    assert cuisine.status == "unknown" and "day2.lunch" in cuisine.message
    assert report.verdict == "violation" and report.violated_slots == ["day2.lunch"]


@pytest.mark.parametrize("ticket", [None, "", "F9999999", "unresolved:unlisted"])
def test_missing_flight_record(mini_db, spec, flight_plan, ticket):
    flight_plan.day(1).transportation.flight_id = ticket
    report = ReferenceValidator(mini_db).validate(spec, flight_plan)
    assert report.violated_slots == ["day1.transportation"]
    assert report.recomputed_cost is None
    assert {r.check for r in report.checks if r.slot == "day1.transportation" and r.status == "unknown"} == {
        "transport_route", "ext_flight_date",
    }


def test_ticket_with_wrong_route_and_date_is_a_known_flight(mini_db, spec, flight_plan):
    flight_plan.day(1).transportation.flight_id = "F0000003"
    report = ReferenceValidator(mini_db).validate(spec, flight_plan)
    assert report.recomputed_cost == 880
    assert {r.check for r in report.checks if r.status == "fail"} == {"transport_route", "ext_flight_date"}
    assert report.violated_slots == ["day1.transportation"]


@pytest.mark.parametrize("mode", ["self-driving", "taxi"])
def test_ground_leg_with_flight_ticket(mini_db, spec, plan, mode):
    plan.day(1).transportation.mode = mode
    plan.day(1).transportation.flight_id = "F0000001"
    report = ReferenceValidator(mini_db).validate(spec, plan)
    assert report.verdict == "violation" and report.recomputed_cost is None
    assert any(r.check == "transport_route" and r.status == "fail" and r.slot == "day1.transportation"
               for r in report.checks)
