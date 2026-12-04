"""Blind, contract-based challenge cases for an independently accepted clean seed.

The author is an AI agent, not an external human reviewer. Only contracts/schemas.py,
common/db.py and raw SQLite records were consulted for design. No validator output
or fault catalogue is used to select cases or decide their expected verdict.

Frozen applicability rules (one case per eligible family and seed, in day/meal order):
* All families require a matching task ID, distinct endpoints, a single destination,
  three increasing ISO dates and exactly three plan days numbered 1, 2, 3 in order.
* Identity and duplicate-day need only the shared conditions.
* Entity-type substitution requires a real meal in a named city of its day and an
  attraction in the same city. The original restaurant ID cannot be that attraction.
* Each flight case requires a real ticket agreeing with its claimed route and day.
  Use an existing same-route ticket on another date, or a reverse-route ticket on
  the correct date, respectively. Each family can select a different source leg.
* Lock substitution needs a real meal as above, an unlocked slot and another real
  restaurant in the same city not already used or excluded.
* The withdrawn exclusion control requires a real meal as above. Adding a withdrawn
  constraint has no effect on active constraints or on the seed plan.

The caller supplies a known-good seed. The positive labels are validity-preserving
relative to that seed. Skips do not produce test cases, and are not passes.
"""
from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Any, Literal, TypedDict

from common.db import TravelDB
from contracts.schemas import Constraint, Plan, RequestSpec


class ExternalCase(TypedDict):
    name: str
    spec: RequestSpec
    plan: Plan
    expected: Literal["pass", "violation"]
    witness: dict[str, Any]


def _applicable(spec: RequestSpec, plan: Plan) -> bool:
    trip = spec.trip
    if (plan.task_id != spec.task_id or trip.days != 3 or trip.visiting_city_number != 1
            or trip.org == trip.dest or len(trip.dates) != 3 or [d.day for d in plan.days] != [1, 2, 3]):
        return False
    try:
        a, b, c = (date.fromisoformat(s) for s in trip.dates)
    except ValueError:
        return False
    return a < b < c


def _case(name: str, spec: RequestSpec, plan: Plan, expected: Literal["pass", "violation"],
          **witness: Any) -> ExternalCase:
    return {"name": name, "spec": spec.model_copy(deep=True), "plan": plan.model_copy(deep=True),
            "expected": expected, "witness": witness}


def _with_constraint(spec: RequestSpec, constraint: Constraint) -> RequestSpec:
    new = spec.model_copy(deep=True)
    used = {c.id for c in new.constraints}
    while constraint.id in used:
        constraint.id += "_"
    new.constraints.append(constraint)
    return new


def _flight_cases(spec: RequestSpec, plan: Plan, db: TravelDB) -> Iterator[ExternalCase]:
    emitted: set[str] = set()
    fields = "id, origin, dest, date"
    for d in plan.days:
        leg = d.transportation
        if not leg or leg.mode != "flight" or not leg.flight_id or leg.origin == leg.dest:
            continue
        day_date = spec.trip.dates[d.day - 1]
        old = db.query(f"SELECT {fields} FROM flights WHERE id=? AND origin=? AND dest=? AND date=?",
                       (leg.flight_id, leg.origin, leg.dest, day_date))
        if not old:
            continue
        variants = [
            ("ticket_same_route_wrong_date", "date != ?", leg.origin, leg.dest),
            ("ticket_reverse_route_same_date", "date = ?", leg.dest, leg.origin),
        ]
        for name, condition, origin, dest in variants:
            if name in emitted:
                continue
            found = db.query(f"SELECT {fields} FROM flights WHERE origin=? AND dest=? AND {condition} "
                             "ORDER BY date, id LIMIT 1", (origin, dest, day_date))
            if not found:
                continue
            case = _case(name, spec, plan, "violation", slot=f"day{d.day}.transportation",
                         claimed_origin=leg.origin, claimed_dest=leg.dest, required_date=day_date,
                         original_ticket=old[0], supplied_ticket=found[0])
            case["plan"].day(d.day).transportation.flight_id = found[0]["id"]
            emitted.add(name)
            yield case


def _meal_cases(spec: RequestSpec, plan: Plan, db: TravelDB) -> Iterator[ExternalCase]:
    emitted: set[str] = set()
    used = set(plan.entity_ids()) | spec.excluded()
    for day in plan.days:
        for field in ("breakfast", "lunch", "dinner"):
            original = getattr(day, field)
            meals = db.query("SELECT id, city FROM restaurants WHERE id=?", (original,))
            if not meals or meals[0]["city"] not in day.cities():
                continue
            city = meals[0]["city"]
            slot = f"day{day.day}.{field}"
            if "withdrawn_exclusion" not in emitted:
                changed = _with_constraint(spec, Constraint(id="external_withdrawn", type="exclude_entity",
                                           value=original, status="withdrawn", turn=spec.turn))
                yield _case("withdrawn_exclusion", changed, plan, "pass", slot=slot,
                            constraint=changed.constraints[-1].model_dump(), selected_id=original,
                            active_constraints_unchanged=True)
                emitted.add("withdrawn_exclusion")
            if "attraction_in_meal_slot" not in emitted:
                found = db.query("SELECT id, city FROM attractions WHERE city=? ORDER BY id LIMIT 1", (city,))
                if found:
                    wrong = found[0]
                    # Prove the replacement ID does not resolve in the required table.
                    if not db.query("SELECT id FROM restaurants WHERE id=?", (wrong["id"],)):
                        case = _case("attraction_in_meal_slot", spec, plan, "violation", slot=slot,
                                     required_table="restaurants", actual_table="attractions",
                                     original=meals[0], replacement=wrong)
                        setattr(case["plan"].day(day.day), field, wrong["id"])
                        yield case
                        emitted.add("attraction_in_meal_slot")
            if "locked_meal_substitution" not in emitted and slot not in spec.locks():
                alternatives = db.query("SELECT id, city FROM restaurants WHERE city=? ORDER BY id", (city,))
                other = next((r for r in alternatives if r["id"] not in used), None)
                if other:
                    changed = _with_constraint(spec, Constraint(id="external_lock", type="lock",
                                               value={"slot": slot, "value": original}, turn=spec.turn))
                    case = _case("locked_meal_substitution", changed, plan, "violation", slot=slot,
                                 constraint=changed.constraints[-1].model_dump(), original=meals[0],
                                 replacement=other)
                    setattr(case["plan"].day(day.day), field, other["id"])
                    yield case
                    emitted.add("locked_meal_substitution")
            if len(emitted) == 3:
                return


def external_cases(spec: RequestSpec, plan: Plan, db: TravelDB) -> Iterator[ExternalCase]:
    """Yield independent case dictionaries (Pydantic spec/plan, JSON-compatible evidence)."""
    if not _applicable(spec, plan):
        return
    yield _case("clean_identity", spec, plan, "pass", transformation="identity")
    case = _case("duplicate_day_number", spec, plan, "violation",
                 required_days=[1, 2, 3], supplied_days=[1, 1, 3], missing_day=2)
    case["plan"].days[1].day = 1
    yield case
    yield from _flight_cases(spec, plan, db)
    yield from _meal_cases(spec, plan, db)
