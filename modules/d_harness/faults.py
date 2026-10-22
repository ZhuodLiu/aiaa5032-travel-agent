"""Fault injection (module D): turn a valid (spec, plan) pair into a faulty one
with a known expected detection, to measure validator precision/recall and to
compare with the official evaluator (proposal §4.5).

Each operator returns ``Fault`` or None when it does not apply to the plan.
Operators mutate copies; the source pair is never changed. ``expect`` is the
validator check that must report the fault ("fail", or "unknown" for
insufficient-information faults).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from common import rules
from common.db import TravelDB
from contracts.schemas import Constraint, Plan, RequestSpec, Transport

MEALS = ("breakfast", "lunch", "dinner")


@dataclass
class Fault:
    name: str
    spec: RequestSpec
    plan: Plan
    expect: str  # validator check name that should flag it
    expect_status: str = "fail"  # "fail" | "unknown"
    official_scope: bool = True  # False: the requirement has no official equivalent (locks, ext_*)
    note: str = ""


def _copy(spec: RequestSpec, plan: Plan) -> tuple[RequestSpec, Plan]:
    return spec.model_copy(deep=True), plan.model_copy(deep=True)


def _full_days(plan: Plan) -> list[int]:
    return [d.day for d in plan.days if not d.is_travel_day()]


def _next_id(spec: RequestSpec) -> str:
    return f"c{1 + max((int(c.id[1:]) for c in spec.constraints if c.id[1:].isdigit()), default=0)}"


def duplicate_restaurant(db: TravelDB, spec: RequestSpec, plan: Plan) -> Fault | None:
    s, p = _copy(spec, plan)
    days = _full_days(p)
    if not days or not p.day(days[0]).breakfast:
        return None
    d = p.day(days[0])
    d.dinner = d.breakfast
    return Fault("duplicate_restaurant", s, p, "unique_restaurants")


def missing_meal(db: TravelDB, spec: RequestSpec, plan: Plan) -> Fault | None:
    s, p = _copy(spec, plan)
    days = _full_days(p)
    if not days:
        return None
    p.day(days[0]).lunch = None
    return Fault("missing_meal", s, p, "complete")


def wrong_city_meal(db: TravelDB, spec: RequestSpec, plan: Plan) -> Fault | None:
    s, p = _copy(spec, plan)
    days = _full_days(p)
    used = set(p.entity_ids())
    other = [r["id"] for r in db.restaurants(spec.trip.org, limit=20) if r["id"] not in used]
    if not days or not other:
        return None
    p.day(days[0]).lunch = other[0]
    return Fault("wrong_city_meal", s, p, "entity_city")


def hallucinated_entity(db: TravelDB, spec: RequestSpec, plan: Plan) -> Fault | None:
    s, p = _copy(spec, plan)
    days = _full_days(p)
    if not days:
        return None
    p.day(days[0]).dinner = "restaurant_999999"
    return Fault("hallucinated_entity", s, p, "entity_exists")


def over_budget(db: TravelDB, spec: RequestSpec, plan: Plan) -> Fault | None:
    from modules.d_harness.validator import ReferenceValidator

    cost = ReferenceValidator(db).validate(spec, plan).recomputed_cost
    if cost is None or spec.budget() is None:
        return None
    s, p = _copy(spec, plan)
    b = s.active("budget")[-1]
    b.value = cost - 1
    return Fault("over_budget", s, p, "budget", note="budget set to recomputed cost - 1")


def wrong_flight_date(db: TravelDB, spec: RequestSpec, plan: Plan) -> Fault | None:
    s, p = _copy(spec, plan)
    for d in p.days:
        t = d.transportation
        if t is None or t.mode != "flight":
            continue
        want = spec.trip.dates[d.day - 1]
        alt = db.query("SELECT id FROM flights WHERE origin = ? AND dest = ? AND date != ? ORDER BY date, id LIMIT 1",
                       (t.origin, t.dest, want))
        if alt:
            t.flight_id = alt[0]["id"]
            return Fault("wrong_flight_date", s, p, "ext_flight_date", official_scope=False,
                         note="official eval never checks flight dates")
    return None


def mode_conflict(db: TravelDB, spec: RequestSpec, plan: Plan) -> Fault | None:
    s, p = _copy(spec, plan)
    first, last = p.days[0], p.days[-1]
    if not first.transportation or not last.transportation:
        return None
    leg = db.ground(last.transportation.origin, last.transportation.dest)
    if first.transportation.mode != "flight" or leg is None or not leg.feasible:
        return None
    last.transportation = Transport(mode="self-driving", origin=last.transportation.origin,
                                    dest=last.transportation.dest)
    return Fault("mode_conflict", s, p, "transport_conflict")


def min_nights(db: TravelDB, spec: RequestSpec, plan: Plan) -> Fault | None:
    s, p = _copy(spec, plan)
    nights = sum(1 for d in p.days if d.accommodation)
    alt = db.query("SELECT id FROM accommodations WHERE city = ? AND min_nights > ? ORDER BY id LIMIT 1",
                   (spec.trip.dest, nights))
    if not alt or nights == 0:
        return None
    for d in p.days:
        if d.accommodation:
            d.accommodation = alt[0]["id"]
    return Fault("min_nights", s, p, "min_nights")


def room_type(db: TravelDB, spec: RequestSpec, plan: Plan) -> Fault | None:
    acc = next((d.accommodation for d in plan.days if d.accommodation), None)
    row = db.get(acc) if acc else None
    if row is None or spec.active("room_type"):
        return None
    s, p = _copy(spec, plan)
    value = "shared room" if row["room_type"] != "Shared room" else "not shared room"
    s.constraints.append(Constraint(id=_next_id(s), type="room_type", value=value, source="fault injection"))
    return Fault("room_type", s, p, "room_type", note=f"plan hotel is {row['room_type']}")


def cuisine(db: TravelDB, spec: RequestSpec, plan: Plan) -> Fault | None:
    if spec.active("cuisine"):
        return None
    covered: set[str] = set()
    all_c = ["American", "Chinese", "French", "Indian", "Italian", "Mediterranean", "Mexican", "Seafood"]
    for d in plan.days:
        for m in MEALS:
            rid = getattr(d, m)
            row = db.get(rid) if rid else None
            if row and row["city"] != spec.trip.org:
                covered |= rules.cuisines_matched(all_c, row["cuisines"])
    missing = [c for c in all_c if c not in covered]
    if not missing:
        return None
    s, p = _copy(spec, plan)
    s.constraints.append(Constraint(id=_next_id(s), type="cuisine", value=[missing[0]], source="fault injection"))
    return Fault("cuisine", s, p, "cuisine")


def wrong_destination(db: TravelDB, spec: RequestSpec, plan: Plan) -> Fault | None:
    if spec.trip.visiting_city_number != 1:
        return None
    other = next((c for c in sorted(db.cities()) if c not in (spec.trip.dest, spec.trip.org)), None)
    if other is None:
        return None
    s, p = _copy(spec, plan)
    s.trip.dest = other  # the user asked for `other`; the plan still goes to the old city
    return Fault("wrong_destination", s, p, "ext_destination", official_scope=False,
                 note="official eval checks the destination only for 5/7-day trips")


def locked_item_changed(db: TravelDB, spec: RequestSpec, plan: Plan) -> Fault | None:
    acc_slots = [f"day{d.day}.accommodation" for d in plan.days if d.accommodation]
    if not acc_slots:
        return None
    cur = plan.slot_value(acc_slots[0])
    alt = db.query("SELECT id FROM accommodations WHERE city = ? AND id != ? AND min_nights <= ? ORDER BY price LIMIT 1",
                   (spec.trip.dest, cur, len(acc_slots)))
    if not alt:
        return None
    s, p = _copy(spec, plan)
    for slot in acc_slots:
        s.constraints.append(Constraint(id=_next_id(s), type="lock", value={"slot": slot, "value": cur},
                                        source="fault injection"))
    for d in p.days:
        if d.accommodation:
            d.accommodation = alt[0]["id"]
    return Fault("locked_item_changed", s, p, "lock", official_scope=False, note="locks have no official equivalent")


def unsupported_constraint(db: TravelDB, spec: RequestSpec, plan: Plan) -> Fault | None:
    s, p = _copy(spec, plan)
    s.constraints.append(Constraint(id=_next_id(s), type="preference", value={"field": "opening_hours"}, hard=True,
                                    source="fault injection"))
    return Fault("unsupported_constraint", s, p, "unsupported_constraint", expect_status="unknown",
                 official_scope=False, note="a hard requirement nobody can check must not pass silently")


OPERATORS: list[Callable[[TravelDB, RequestSpec, Plan], Fault | None]] = [
    duplicate_restaurant, missing_meal, wrong_city_meal, hallucinated_entity, over_budget, wrong_flight_date,
    mode_conflict, min_nights, room_type, cuisine, wrong_destination, locked_item_changed, unsupported_constraint,
]


def inject_all(db: TravelDB, spec: RequestSpec, plan: Plan) -> list[Fault]:
    return [f for op in OPERATORS if (f := op(db, spec, plan)) is not None]
