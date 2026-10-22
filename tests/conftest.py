"""A tiny hand-made world (two cities) so tests run without the 600 MB
database. Tests that need the real database are marked ``db`` and skipped
when data/travelplanner.sqlite is absent (CI)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from common.config import load_config
from common.db import DEFAULT_DB, SCHEMA, TravelDB
from contracts.schemas import Constraint, DayPlan, Plan, RequestSpec, Transport, TripFrame

FLIGHTS = [
    ("F0000001", 100, "08:00", "10:00", "2 hours", "2022-03-01", "Alpha", "Beta", 500.0),
    ("F0000002", 300, "12:00", "14:00", "2 hours", "2022-03-01", "Alpha", "Beta", 500.0),
    ("F0000003", 120, "18:00", "20:00", "2 hours", "2022-03-03", "Beta", "Alpha", 500.0),
    ("F0000004", 50, "18:00", "20:00", "2 hours", "2022-03-02", "Beta", "Alpha", 500.0),
]
RESTAURANTS = [  # id, row, name, city, cuisines, avg_cost, rating
    ("restaurant_0", 0, "Golden Dragon", "Beta", "Chinese", 20, 4.5),
    ("restaurant_1", 1, "Burger Barn", "Beta", "American, Fast Food", 15, 4.0),
    ("restaurant_2", 2, "Trattoria", "Beta", "Italian, Pizza", 40, 4.8),
    ("restaurant_3", 3, "Wok and Pie", "Beta", "Chinese, Pizza", 60, 4.9),
    ("restaurant_4", 4, "Corner Cafe", "Beta", "Cafe, Tea", 10, 3.0),
    ("restaurant_5", 5, "Taqueria", "Beta", "Mexican", 25, 4.1),
    ("restaurant_6", 6, "Home Diner", "Alpha", "Chinese", 5, 3.5),
]
ATTRACTIONS = [  # id, row, name, city, lat, lon, address, phone, website
    ("attraction_0", 0, "Old Fort", "Beta", 0.0, 0.0, "1 Fort Rd", "-", "-"),
    ("attraction_1", 1, "City Museum", "Beta", 0.0, 0.0, "2 Main St", "-", "-"),
    ("attraction_2", 2, "River Park", "Beta", 0.0, 0.0, "3 River Rd", "-", "-"),
]
ACCOMMODATIONS = [  # id, row, name, city, room_type, price, min_nights, rating, house_rules, max_occupancy
    ("accommodation_0", 0, "Grand Loft", "Beta", "Entire home/apt", 200, 1, 4.9, "No smoking", 4),
    ("accommodation_1", 1, "Cozy Room", "Beta", "Private room", 80, 1, 4.0, "No parties", 2),
    ("accommodation_2", 2, "Bunk Bed", "Beta", "Shared room", 30, 3, 3.0, "No pets", 1),
]
DISTANCES = [("Alpha", "Beta", "5 hours 10 mins", 500.0), ("Beta", "Alpha", "5 hours 10 mins", 500.0)]
CITIES = [("Alpha", "StateA"), ("Beta", "StateB"), ("Gamma", "StateC")]

TASK = {
    "org": "Alpha", "dest": "Beta", "days": 3, "visiting_city_number": 1,
    "date": "['2022-03-01', '2022-03-02', '2022-03-03']", "people_number": 2,
    "local_constraint": "{'house rule': None, 'cuisine': None, 'room type': None, 'transportation': None}",
    "budget": 1000, "query": "Plan a 3-day trip from Alpha to Beta for 2 people, budget $1,000.", "level": "easy",
}


@pytest.fixture(scope="session")
def mini_db(tmp_path_factory: pytest.TempPathFactory) -> TravelDB:
    path = Path(tmp_path_factory.mktemp("db")) / "mini.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    for table, rows in [("flights", FLIGHTS), ("restaurants", RESTAURANTS), ("attractions", ATTRACTIONS),
                        ("accommodations", ACCOMMODATIONS), ("distances", DISTANCES), ("cities", CITIES)]:
        conn.executemany(f"INSERT INTO {table} VALUES ({','.join('?' * len(rows[0]))})", rows)
    conn.commit()
    conn.close()
    return TravelDB(path)


@pytest.fixture
def task() -> dict:
    return dict(TASK)


@pytest.fixture
def mini_cfg() -> dict:
    cfg = load_config("full")
    cfg["params"] = {"retriever": {"k": 3}, "policy": {"expansion_k": 10}}
    return cfg


@pytest.fixture
def spec() -> RequestSpec:
    return RequestSpec(
        task_id="t", turn=0, constraint_version=1,
        trip=TripFrame(org="Alpha", dest="Beta", days=3, dates=["2022-03-01", "2022-03-02", "2022-03-03"],
                       people_number=2),
        constraints=[Constraint(id="c1", type="budget", value=1000)],
    )


@pytest.fixture
def plan() -> Plan:
    """A valid plan in the mini world: total 2*25 + 2*80 + 2*(20+40+60) = 450."""
    return Plan(task_id="t", plan_version=1, days=[
        DayPlan(day=1, current_city="from Alpha to Beta",
                transportation=Transport(mode="self-driving", origin="Alpha", dest="Beta"),
                accommodation="accommodation_1"),
        DayPlan(day=2, current_city="Beta", breakfast="restaurant_0", lunch="restaurant_2", dinner="restaurant_3",
                attractions=["attraction_0"], accommodation="accommodation_1"),
        DayPlan(day=3, current_city="from Beta to Alpha",
                transportation=Transport(mode="self-driving", origin="Beta", dest="Alpha")),
    ])


@pytest.fixture
def flight_plan(plan: Plan) -> Plan:
    """The same trip by air: 2*(100+120) + 2*80 + 2*(20+40+60) = 840."""
    p = plan.model_copy(deep=True)
    p.day(1).transportation = Transport(mode="flight", origin="Alpha", dest="Beta", flight_id="F0000001")
    p.day(3).transportation = Transport(mode="flight", origin="Beta", dest="Alpha", flight_id="F0000003")
    return p


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if DEFAULT_DB.exists():
        return
    skip = pytest.mark.skip(reason="real database not built (scripts/build_db.py)")
    for item in items:
        if "db" in item.keywords:
            item.add_marker(skip)
