"""Convert our id-based Plan into TravelPlanner's string format so the
official evaluator can score it.

The official evaluator resolves entities by ``"Name, City"`` substring match
(first row wins). Names that are substrings of another name in the same city
can resolve to a different row; ValidationReport.extras lists those.
"""

from __future__ import annotations

from typing import Any

from common.db import TravelDB
from contracts.schemas import DayPlan, Plan, RequestSpec, Transport

UNRESOLVED = "unresolved:"  # marker written by official_parser.py for text it could not resolve


def _transport(t: Transport | None, db: TravelDB) -> str:
    if t is None:
        return "-"
    if t.mode == "flight":
        fid = t.flight_id or ""
        if fid.startswith(UNRESOLVED):  # keep what the plan said, so the official scorer judges it as written
            return f"Flight Number: {fid[len(UNRESOLVED):]}, from {t.origin} to {t.dest}"
        return db.official_string(fid) or "-"
    if t.mode == "unknown":
        return f"Unknown transport, from {t.origin} to {t.dest}"
    leg = db.ground(t.origin, t.dest)
    label = "Self-driving" if t.mode == "self-driving" else "Taxi"
    if leg is None or not leg.feasible:
        return f"{label}, from {t.origin} to {t.dest}, no valid information."
    cost = TravelDB.ground_cost(leg, t.mode, 1)
    return f"{label}, from {t.origin} to {t.dest}, duration: {leg.duration}, distance: {leg.distance_km:g} km, cost: {cost}"


def _name(entity_id: str | None, db: TravelDB) -> str:
    if not entity_id:
        return "-"
    if entity_id.startswith(UNRESOLVED):
        return entity_id[len(UNRESOLVED):]
    return db.official_string(entity_id) or "-"


def day_to_official(d: DayPlan, db: TravelDB) -> dict[str, Any]:
    return {
        "days": d.day,
        "current_city": d.current_city,
        "transportation": _transport(d.transportation, db),
        "breakfast": _name(d.breakfast, db),
        # trailing ";" matters: the official parser does split(";")[:-1]
        "attraction": "".join(f"{_name(a, db)};" for a in d.attractions) or "-",
        "lunch": _name(d.lunch, db),
        "dinner": _name(d.dinner, db),
        "accommodation": _name(d.accommodation, db),
    }


def to_official(plan: Plan, db: TravelDB) -> list[dict[str, Any]]:
    return [day_to_official(d, db) for d in plan.days]


LOCAL_KEYS = {"house_rule": "house rule", "cuisine": "cuisine", "room_type": "room type",
              "transportation": "transportation"}


def spec_to_query(spec: RequestSpec, level: str = "medium") -> dict[str, Any]:
    """A TravelPlanner query row carrying the spec's active hard constraints,
    so the official evaluator scores against the same requirements. Locks,
    exclusions and other dynamic constraints have no official equivalent."""
    local: dict[str, Any] = {v: None for v in LOCAL_KEYS.values()}
    for c in spec.active(hard=True):
        if c.type in LOCAL_KEYS:
            local[LOCAL_KEYS[c.type]] = c.value
    t = spec.trip
    return {"org": t.org, "dest": t.dest, "days": t.days, "visiting_city_number": t.visiting_city_number,
            "date": list(t.dates), "people_number": t.people_number, "local_constraint": local,
            "budget": spec.budget() if spec.budget() is not None else 10**9, "level": level}
