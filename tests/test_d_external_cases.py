"""Check construction and witnesses, without importing or executing any judge."""
import importlib.util
import sqlite3
from pathlib import Path

import pytest

from common.db import SCHEMA, TravelDB
from contracts.schemas import Constraint, DayPlan, Plan, RequestSpec, Transport, TripFrame

# Load the challenge file in isolation so package initialization cannot import a judge.
challenge_path = Path(__file__).resolve().parents[1] / "modules/d_harness/external_cases.py"
module_spec = importlib.util.spec_from_file_location("external_cases_blind", challenge_path)
challenge = importlib.util.module_from_spec(module_spec)
module_spec.loader.exec_module(challenge)
external_cases = challenge.external_cases


@pytest.fixture
def seed(tmp_path):
    path = tmp_path / "travel.sqlite"
    connection = sqlite3.connect(path)
    connection.executescript(SCHEMA)
    dates = ["2022-04-04", "2022-04-05", "2022-04-06"]
    connection.executemany("INSERT INTO flights(id, origin, dest, date) VALUES(?,?,?,?)", [
        ("F11", "A", "B", dates[0]), ("F12", "A", "B", dates[1]),
        ("F13", "B", "A", dates[0]), ("F14", "B", "A", dates[2]),
    ])
    connection.executemany("INSERT INTO restaurants(id, city) VALUES(?,?)",
                           [(f"restaurant_{i}", "B") for i in range(10)])
    connection.executemany("INSERT INTO attractions(id, city) VALUES(?,?)",
                           [(f"attraction_{i}", "B") for i in range(3)])
    connection.execute("INSERT INTO accommodations(id, city) VALUES('accommodation_0','B')")
    connection.commit()
    connection.close()
    trip = TripFrame(org="A", dest="B", days=3, dates=dates, people_number=1)
    spec = RequestSpec(task_id="test", turn=1, constraint_version=1, trip=trip)
    days = []
    for i, city in enumerate(("from A to B", "B", "from B to A")):
        days.append(DayPlan(day=i+1, current_city=city, breakfast=f"restaurant_{i*3}",
                            lunch=f"restaurant_{i*3+1}", dinner=f"restaurant_{i*3+2}",
                            attractions=[f"attraction_{i}"],
                            accommodation="accommodation_0" if i < 2 else None))
    days[0].transportation = Transport(mode="flight", origin="A", dest="B", flight_id="F11")
    days[2].transportation = Transport(mode="flight", origin="B", dest="A", flight_id="F14")
    return spec, Plan(task_id="test", plan_version=1, days=days), TravelDB(path)


def test_construction_and_ground_truth(seed):
    spec, plan, db = seed
    before = spec.model_dump(), plan.model_dump()
    cases = list(external_cases(spec, plan, db))
    by_name = {case["name"]: case for case in cases}
    assert len(cases) == len(by_name) == 7
    assert set(by_name) == {"clean_identity", "withdrawn_exclusion", "duplicate_day_number",
                            "ticket_same_route_wrong_date", "ticket_reverse_route_same_date",
                            "attraction_in_meal_slot", "locked_meal_substitution"}
    assert {c["name"] for c in cases if c["expected"] == "pass"} == {"clean_identity", "withdrawn_exclusion"}
    assert by_name["clean_identity"]["spec"] == spec
    assert by_name["clean_identity"]["plan"] == plan
    control = by_name["withdrawn_exclusion"]
    assert control["spec"].active() == spec.active()
    assert control["plan"] == plan
    assert control["spec"].constraints[-1].value in plan.entity_ids()
    assert [d.day for d in by_name["duplicate_day_number"]["plan"].days] == [1, 1, 3]

    for name in ("ticket_same_route_wrong_date", "ticket_reverse_route_same_date"):
        case = by_name[name]
        leg = case["plan"].day(1).transportation
        row = db.query("SELECT id, origin, dest, date FROM flights WHERE id=?", (leg.flight_id,))[0]
        assert row == case["witness"]["supplied_ticket"]
        assert (leg.origin, leg.dest) == ("A", "B")
        expected_route = ("A", "B") if name == "ticket_same_route_wrong_date" else ("B", "A")
        assert (row["origin"], row["dest"]) == expected_route
        assert (row["date"] == spec.trip.dates[0]) == (name == "ticket_reverse_route_same_date")
        assert case["plan"].changed_slots(plan) == ["day1.transportation"]

    case = by_name["attraction_in_meal_slot"]
    new_id = case["plan"].day(1).breakfast
    assert db.query("SELECT city FROM attractions WHERE id=?", (new_id,)) == [{"city": "B"}]
    assert not db.query("SELECT id FROM restaurants WHERE id=?", (new_id,))
    assert case["plan"].changed_slots(plan) == ["day1.breakfast"]

    case = by_name["locked_meal_substitution"]
    new_id = case["plan"].day(1).breakfast
    assert case["spec"].locks()["day1.breakfast"] == plan.day(1).breakfast != new_id
    assert db.query("SELECT city FROM restaurants WHERE id=?", (new_id,)) == [{"city": "B"}]
    assert new_id not in plan.entity_ids()
    assert case["plan"].changed_slots(plan) == ["day1.breakfast"]
    assert (spec.model_dump(), plan.model_dump()) == before
    # Mutating one yielded object must not alter any sibling or seed.
    control["plan"].days.clear()
    assert len(plan.days) == len(by_name["clean_identity"]["plan"].days) == 3


def test_nonapplicability(seed):
    spec, plan, db = seed
    spec.trip.dates.reverse()
    assert list(external_cases(spec, plan, db)) == []
    spec.trip.dates.reverse()
    plan.task_id = "another"
    assert list(external_cases(spec, plan, db)) == []
    plan.task_id = spec.task_id
    plan.days[0].day = 2
    assert list(external_cases(spec, plan, db)) == []


def test_missing_database_witnesses_omit_families(seed):
    spec, plan, db = seed
    for day in plan.days:
        day.transportation = None
        day.breakfast = day.lunch = day.dinner = None
    assert {c["name"] for c in external_cases(spec, plan, db)} == {"clean_identity", "duplicate_day_number"}


def test_existing_lock_and_constraint_ids(seed):
    spec, plan, db = seed
    spec.constraints.append(Constraint(id="external_lock", type="lock",
                                       value={"slot": "day1.breakfast", "value": plan.day(1).breakfast}))
    spec.constraints.append(Constraint(id="external_withdrawn", type="exclude_entity",
                                       value="restaurant_88", status="withdrawn"))
    by_name = {c["name"]: c for c in external_cases(spec, plan, db)}
    lock_case = by_name["locked_meal_substitution"]
    assert lock_case["witness"]["slot"] == "day1.lunch"
    assert set(lock_case["spec"].locks()) == {"day1.breakfast", "day1.lunch"}
    assert len(set(c.id for c in lock_case["spec"].constraints)) == 3
    assert by_name["withdrawn_exclusion"]["spec"].constraints[-1].id == "external_withdrawn_"
