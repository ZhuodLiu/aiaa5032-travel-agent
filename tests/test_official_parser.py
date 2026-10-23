"""Round trips between our typed plans and TravelPlanner's string format."""

from __future__ import annotations

from modules.d_harness.official_format import to_official
from modules.d_harness.official_parser import PlanParser, parse_text_plan


def test_round_trip_through_official_format(mini_db, plan, flight_plan):
    parser = PlanParser(mini_db)
    for p in (plan, flight_plan):
        res = parser.parse(to_official(p, mini_db), task_id="t", n_days=3)
        assert res.issues == [] and res.unresolved == 0
        assert res.plan.slots() == p.slots()


def test_names_resolve_like_the_official_evaluator(mini_db):
    # "Wok" is a substring of "Wok and Pie" -> first Beta row containing it
    assert mini_db.resolve("restaurant", "Wok", "Beta") == "restaurant_3"
    assert mini_db.resolve("restaurant", "Golden Dragon", "Alpha") is None  # wrong city


def test_unresolved_entities_are_kept_and_reported(mini_db):
    days = [
        {"current_city": "from Alpha to Beta", "transportation": "Flight Number: F9999999, from Alpha to Beta",
         "breakfast": "-", "attraction": "-", "lunch": "-", "dinner": "Nowhere Grill, Beta; Cost: 12",
         "accommodation": "Cozy Room, Beta"},
    ]
    res = PlanParser(mini_db).parse(days, task_id="t", n_days=3)
    d1 = res.plan.days[0]
    assert d1.dinner.startswith("unresolved:") and d1.transportation.flight_id.startswith("unresolved:")
    assert d1.accommodation == "accommodation_1"
    assert res.unresolved == 2 and len(res.issues) == 2


def test_transport_without_a_sandbox_mode_becomes_unknown(mini_db):
    days = [{"current_city": "from Alpha to Beta", "transportation": "Rental Car, from Alpha to Beta, Cost: 60",
             "breakfast": "-", "attraction": "-", "lunch": "-", "dinner": "-", "accommodation": "Cozy Room, Beta"},
            {"current_city": "from Beta to Alpha",
             "transportation": "Flight Number: F0000003, from Beta to Gamma; Flight Number: F0000001, from Gamma to Alpha",
             "breakfast": "-", "attraction": "-", "lunch": "-", "dinner": "-", "accommodation": "-"}]
    res = PlanParser(mini_db).parse(days, task_id="t", n_days=2)
    t1, t2 = res.plan.days[0].transportation, res.plan.days[1].transportation
    assert (t1.mode, t1.origin, t1.dest) == ("unknown", "Alpha", "Beta")
    assert (t2.flight_id, t2.dest) == ("F0000003", "Gamma")  # first leg only, and reported
    assert any("several legs" in i for i in res.issues)


def test_parse_direct_prompt_text(mini_db):
    text = """Travel Plan:
Day 1:
Current City: from Alpha to Beta
Transportation: Self-driving, from Alpha to Beta, duration: 5 hours 10 mins, distance: 500 km, cost: 25
Breakfast: -
Attraction: -
Lunch: -
Dinner: Golden Dragon, Beta
Accommodation: Cozy Room, Beta

Day 2:
Current City: Beta
Transportation: -
Breakfast: Burger Barn, Beta
Attraction: Old Fort, Beta;City Museum, Beta.
Lunch: Trattoria, Beta
Dinner: Taqueria, Beta
Accommodation: Cozy Room, Beta
"""
    days = parse_text_plan(text)
    assert [d["days"] for d in days] == [1, 2]
    res = PlanParser(mini_db).parse(days, task_id="t", n_days=3)
    assert res.plan.days[0].transportation.mode == "self-driving"
    assert res.plan.days[1].attractions == ["attraction_0", "attraction_1"]  # trailing "." tolerated
    assert any("trailing ';'" in i for i in res.issues)


def test_lenient_mode_recovers_copied_reference_lines(mini_db):
    days = [{"current_city": "Beta", "transportation": "-", "attraction": "Old Fort, Beta;",
             "breakfast": "Golden Dragon, Beta; Cuisines: Chinese; Average Cost: 20; Rating: 4.5",
             "lunch": "-", "dinner": "-", "accommodation": "-"}]
    strict = PlanParser(mini_db).parse(days, task_id="t", n_days=1)
    lenient = PlanParser(mini_db, lenient=True).parse(days, task_id="t", n_days=1)
    assert strict.plan.days[0].breakfast.startswith("unresolved:")
    assert lenient.plan.days[0].breakfast == "restaurant_0"
    assert any("lenient" in i for i in lenient.issues)


def test_unresolved_entities_survive_official_formatting(mini_db):
    from modules.d_harness.official_format import to_official

    days = [{"current_city": "from Alpha to Beta", "transportation": "Flight Number: F9999999, from Alpha to Beta",
             "breakfast": "-", "attraction": "-", "lunch": "-", "dinner": "Nowhere Grill, Beta",
             "accommodation": "Cozy Room, Beta"}]
    plan = PlanParser(mini_db).parse(days, task_id="t", n_days=1).plan
    unit = to_official(plan, mini_db)[0]
    assert unit["dinner"] == "Nowhere Grill, Beta"
    assert unit["transportation"].startswith("Flight Number: F9999999, from Alpha to Beta")
