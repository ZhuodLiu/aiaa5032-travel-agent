"""Read-only access to the TravelPlanner database by entity id.

The SQLite file is built once by scripts/build_db.py from the official CSVs,
with the same ``dropna()`` filtering the official evaluator applies, so the
entity universe here is exactly what evaluation/eval.py can see.

Cost rules mirror evaluation/hard_constraint.py::get_total_cost exactly.
"""

from __future__ import annotations

import math
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "travelplanner.sqlite"

KIND_TABLE = {
    "flight": "flights",
    "restaurant": "restaurants",
    "attraction": "attractions",
    "accommodation": "accommodations",
}

SCHEMA = """
CREATE TABLE flights (
    id TEXT PRIMARY KEY, price INTEGER, dep_time TEXT, arr_time TEXT, elapsed TEXT,
    date TEXT, origin TEXT, dest TEXT, distance REAL);
CREATE INDEX ix_flights_route ON flights(origin, dest, date, price);
CREATE TABLE restaurants (
    id TEXT PRIMARY KEY, row INTEGER, name TEXT, city TEXT, cuisines TEXT, avg_cost INTEGER, rating REAL);
CREATE INDEX ix_rest_city ON restaurants(city, avg_cost);
CREATE TABLE accommodations (
    id TEXT PRIMARY KEY, row INTEGER, name TEXT, city TEXT, room_type TEXT, price INTEGER,
    min_nights INTEGER, rating REAL, house_rules TEXT, max_occupancy INTEGER);
CREATE INDEX ix_acc_city ON accommodations(city, price);
CREATE TABLE attractions (
    id TEXT PRIMARY KEY, row INTEGER, name TEXT, city TEXT, lat REAL, lon REAL,
    address TEXT, phone TEXT, website TEXT);
CREATE INDEX ix_attr_city ON attractions(city);
CREATE TABLE distances (origin TEXT, dest TEXT, duration TEXT, distance_km REAL, PRIMARY KEY (origin, dest));
CREATE TABLE cities (city TEXT PRIMARY KEY, state TEXT);
"""


def kind_of(entity_id: str) -> str:
    if entity_id.startswith("F") and entity_id[1:].isdigit():
        return "flight"
    kind, _, _ = entity_id.partition("_")
    if kind not in KIND_TABLE:
        raise ValueError(f"cannot infer entity kind from id {entity_id!r}")
    return kind


@dataclass(frozen=True)
class GroundLeg:
    origin: str
    dest: str
    distance_km: float | None
    duration: str | None

    @property
    def feasible(self) -> bool:
        return self.distance_km is not None and self.duration is not None and "day" not in self.duration


class TravelDB:
    def __init__(self, path: str | Path = DEFAULT_DB):
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"{path} not found; run scripts/build_db.py first")
        self.path = path
        self._local = threading.local()
        self._cities: dict[str, str] | None = None

    @property
    def conn(self) -> sqlite3.Connection:
        """One read-only connection per thread, so concurrent experiments are safe."""
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
            c.row_factory = sqlite3.Row
            self._local.conn = c
        return c

    # ------------------------------------------------------------- lookups
    def get(self, entity_id: str) -> dict[str, Any] | None:
        kind = kind_of(entity_id)
        row = self.conn.execute(f"SELECT * FROM {KIND_TABLE[kind]} WHERE id = ?", (entity_id,)).fetchone()
        return dict(row) if row else None

    def exists(self, entity_id: str) -> bool:
        try:
            return self.get(entity_id) is not None
        except ValueError:  # malformed id, e.g. "-" or free text written by an LLM
            return False

    def cities(self) -> dict[str, str]:
        """city -> state"""
        if self._cities is None:
            self._cities = {r["city"]: r["state"] for r in self.conn.execute("SELECT city, state FROM cities")}
        return self._cities

    def query(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute(sql, params)]

    def flights(self, origin: str, dest: str, date: str, limit: int | None = None, order: str = "price") -> list[dict]:
        sql = "SELECT * FROM flights WHERE origin = ? AND dest = ? AND date = ? ORDER BY " + {
            "price": "price, id",
            "dep_time": "dep_time, id",
        }[order]
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.query(sql, (origin, dest, date))

    def restaurants(self, city: str, limit: int | None = None, order: str = "avg_cost") -> list[dict]:
        sql = "SELECT * FROM restaurants WHERE city = ? ORDER BY " + {
            "avg_cost": "avg_cost, id",
            "rating": "rating DESC, id",
        }[order]
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.query(sql, (city,))

    def attractions(self, city: str, limit: int | None = None) -> list[dict]:
        sql = "SELECT * FROM attractions WHERE city = ? ORDER BY id"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.query(sql, (city,))

    def accommodations(self, city: str, limit: int | None = None, order: str = "price") -> list[dict]:
        sql = "SELECT * FROM accommodations WHERE city = ? ORDER BY " + {
            "price": "price, id",
            "rating": "rating DESC, id",
        }[order]
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.query(sql, (city,))

    def ground(self, origin: str, dest: str) -> GroundLeg | None:
        row = self.conn.execute(
            "SELECT * FROM distances WHERE origin = ? AND dest = ?", (origin, dest)
        ).fetchone()
        if row is None:
            return None
        return GroundLeg(origin, dest, row["distance_km"], row["duration"])

    # --------------------------------------------------------------- costs
    # These replicate evaluation/hard_constraint.py::get_total_cost. Do not
    # "fix" them: the official scorer is the reference.
    @staticmethod
    def ground_cost(leg: GroundLeg, mode: str, people: int) -> int | None:
        if not leg.feasible:
            return None
        km = leg.distance_km
        assert km is not None
        if mode == "self-driving":
            return int(km * 0.05) * math.ceil(people / 5)
        if mode == "taxi":
            return int(km) * math.ceil(people / 4)
        raise ValueError(mode)

    @staticmethod
    def flight_cost(flight: dict, people: int) -> int:
        return int(flight["price"]) * people

    @staticmethod
    def meal_cost(restaurant: dict, people: int) -> int:
        return int(restaurant["avg_cost"]) * people

    @staticmethod
    def stay_cost(accommodation: dict, people: int) -> int:
        """Per night."""
        return int(accommodation["price"]) * math.ceil(people / int(accommodation["max_occupancy"]))

    # ------------------------------------------------- official formatting
    def official_string(self, entity_id: str) -> str | None:
        """Render an entity the way TravelPlanner's evaluator expects it,
        e.g. ``"Catfish Charlie's, Myrtle Beach"``. Flights get the full
        ``"Flight Number: F…, from X to Y, Departure Time: …, Arrival Time: …"``."""
        try:
            row = self.get(entity_id)
        except ValueError:  # malformed id (e.g. an unresolved marker from the plan parser)
            return None
        if row is None:
            return None
        if kind_of(entity_id) == "flight":
            return (
                f"Flight Number: {row['id']}, from {row['origin']} to {row['dest']}, "
                f"Departure Time: {row['dep_time']}, Arrival Time: {row['arr_time']}"
            )
        return f"{row['name']}, {row['city']}"

    def resolve(self, kind: str, name: str, city: str) -> str | None:
        """Resolve "Name, City" the way the official evaluator does: the first
        row (CSV order) in `city` whose name contains `name` as a substring."""
        if kind == "flight":
            return name if self.exists(name) else None
        row = self.conn.execute(
            f"SELECT id FROM {KIND_TABLE[kind]} WHERE city = ? AND instr(name, ?) > 0 ORDER BY rowid LIMIT 1",
            (city, name),
        ).fetchone()
        return row["id"] if row else None

    def name_is_ambiguous(self, entity_id: str) -> bool:
        """True if the official evaluator's ``str.contains(name) & city`` lookup
        could resolve this entity to a different row (first match wins there)."""
        kind = kind_of(entity_id)
        if kind == "flight":
            return False
        row = self.get(entity_id)
        if row is None:
            return False
        first = self.conn.execute(
            f"SELECT id FROM {KIND_TABLE[kind]} WHERE city = ? AND instr(name, ?) > 0 ORDER BY rowid LIMIT 1",
            (row["city"], row["name"]),
        ).fetchone()
        return first is None or first["id"] != entity_id
