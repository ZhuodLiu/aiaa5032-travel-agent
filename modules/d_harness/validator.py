"""Reference validator (module D): independent, evidence-based plan checking.

* Re-reads every entity from the database by id; never trusts values carried
  in the plan or the planner's own cost estimate.
* Recomputes cost with the official TravelPlanner rules (common/db.py).
* Reports *every* violation with slot, actual and expected value (the
  official evaluator stops at the first one per category).
* Anti-vacuity: a check that has nothing to look at, or data it cannot read,
  reports "unknown" -> verdict ``insufficient_info``, never "pass".

Check names follow the official categories; ``ext_*`` checks go beyond the
official rules (flight date, destination city) and are reported separately.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from common import rules
from common.db import TravelDB, kind_of
from contracts.registry import register
from contracts.schemas import CheckResult, Plan, RequestSpec, ValidationReport

MEALS = ("breakfast", "lunch", "dinner")
SUPPORTED = {"lodging_budget", "same_accommodation", "budget", "transportation", "house_rule", "room_type", "cuisine", "lock", "exclude_entity"}
SLOT_KIND = {"breakfast": "restaurant", "lunch": "restaurant", "dinner": "restaurant",
             "attractions": "attraction", "accommodation": "accommodation"}


class _Ctx:
    def __init__(self, db: TravelDB, spec: RequestSpec, plan: Plan):
        self.db, self.spec, self.plan, self.trip = db, spec, plan, spec.trip
        self._rows: dict[str, dict | None] = {}
        self.missing: list[str] = []

    def row(self, entity_id: str, expected_kind: str | None = None) -> dict | None:
        """Cache the raw lookup by ID; its eligibility depends on the referencing slot."""
        if entity_id not in self._rows:
            try:
                self._rows[entity_id] = self.db.get(entity_id)
            except ValueError:  # malformed id
                self._rows[entity_id] = None
        record = self._rows[entity_id]
        if record is not None and expected_kind is not None and kind_of(entity_id) != expected_kind:
            return None
        return record

    def entities(self) -> list[tuple[str, str, str]]:
        """(slot, expected kind, id) for every entity reference in the plan."""
        out = []
        for d in self.plan.days:
            if d.transportation and d.transportation.mode == "flight":
                out.append((f"day{d.day}.transportation", "flight", d.transportation.flight_id or ""))
            for f in MEALS + ("accommodation",):
                v = getattr(d, f)
                if v:
                    out.append((f"day{d.day}.{f}", SLOT_KIND[f], v))
            out += [(f"day{d.day}.attractions", "attraction", a) for a in d.attractions]
        return out


def _family(name: str, problems: list[CheckResult], checked: int, what: str) -> list[CheckResult]:
    if problems:
        return problems
    if checked == 0:
        return [CheckResult(check=name, status="unknown", message=f"nothing to check ({what})")]
    return [CheckResult(check=name, status="pass", message=f"{checked} {what} checked")]


@register("validator", "reference")
class ReferenceValidator:
    def __init__(self, db: TravelDB, **_: Any):
        self.db = db

    def validate(self, spec: RequestSpec, plan: Plan, prev_plan: Plan | None = None) -> ValidationReport:
        ctx = _Ctx(self.db, spec, plan)
        checks: list[CheckResult] = []
        steps: list[Callable[[_Ctx], list[CheckResult]]] = [
            self._days, self._route, self._destination, self._complete, self._entity_exists,
            self._transport_route, self._flight_date, self._transport_conflict, self._entity_city,
            self._unique, self._min_nights, self._budget, self._room_type, self._house_rule, self._cuisine,
            self._transportation, self._locks, self._excluded, self._lodging_requirements, self._unsupported,
        ]
        for step in steps:
            checks += step(ctx)
        cost = self._recompute_cost(ctx)[0]
        fails = [c for c in checks if c.status == "fail"]
        unknown = [c for c in checks if c.status == "unknown"]
        verdict = "violation" if fails else "insufficient_info" if unknown else "pass"
        extras: dict[str, Any] = {
            "ambiguous_official_names": [i for _, k, i in ctx.entities() if k != "flight" and ctx.row(i, k)
                                         and self.db.name_is_ambiguous(i)],
            "soft_constraints_ignored": [c.id for c in spec.active(hard=False)],
        }
        if prev_plan is not None:
            extras["changed_slots"] = plan.changed_slots(prev_plan)
        return ValidationReport(
            task_id=spec.task_id, plan_version=plan.plan_version, verdict=verdict, checks=checks,
            recomputed_cost=cost, violated_slots=sorted({c.slot for c in fails if c.slot}),
            missing_data=sorted(set(ctx.missing)), extras=extras,
        )

    # ---------------------------------------------------- structural checks
    def _lodging_requirements(self, c: _Ctx) -> list[CheckResult]:
        constraints = [rule for rule in c.spec.active(hard=True)
                       if rule.type in {"lodging_budget", "same_accommodation"}]
        if not constraints:
            return []
        by_day = {day.day: day.accommodation for day in c.plan.days}
        ids = [by_day.get(n) for n in range(1, c.trip.days)]
        rows = [c.row(entity_id, "accommodation") if entity_id else None for entity_id in ids]
        checks = []
        for rule in constraints:
            if not rows or any(row is None for row in rows):
                checks.append(CheckResult(check=rule.type, constraint_id=rule.id, status="unknown",
                                          expected=rule.value, message="a required night lacks a verified lodging record"))
                continue
            if rule.type == "lodging_budget":
                actual = sum(c.db.stay_cost(row, c.trip.people_number) for row in rows if row is not None)
                ok = actual <= rule.value
            else:
                actual = ids
                ok = len(set(ids)) == 1
            checks.append(CheckResult(check=rule.type, constraint_id=rule.id, actual=actual,
                                      expected=rule.value, status="pass" if ok else "fail"))
        return checks

    def _days(self, c: _Ctx) -> list[CheckResult]:
        nums = [d.day for d in c.plan.days]
        ok = nums == list(range(1, c.trip.days + 1))
        return [CheckResult(check="days", status="pass" if ok else "fail", actual=nums,
                            expected=list(range(1, c.trip.days + 1)))]

    def _route(self, c: _Ctx) -> list[CheckResult]:
        seq = [city for d in c.plan.days for city in d.cities()]
        p: list[CheckResult] = []
        if not seq:
            return [CheckResult(check="route", status="fail", message="plan has no days")]
        if seq[0] != c.trip.org:
            p.append(CheckResult(check="route", status="fail", slot="day1.current_city", actual=seq[0],
                                 expected=c.trip.org, message="trip must start at the origin"))
        if seq[-1] != c.trip.org:
            p.append(CheckResult(check="route", status="fail", slot=f"day{len(c.plan.days)}.current_city",
                                 actual=seq[-1], expected=c.trip.org, message="trip must return to the origin"))
        runs = [x for i, x in enumerate(seq) if i == 0 or seq[i - 1] != x]
        inner = runs[1:-1]
        if len(inner) != len(set(inner)) or c.trip.org in inner:
            p.append(CheckResult(check="route", status="fail", actual=runs, message="a city is revisited"))
        unknown_cities = sorted({x for x in seq if x not in c.db.cities()})
        if unknown_cities:
            p.append(CheckResult(check="route", status="fail", actual=unknown_cities, message="unknown city"))
        visited = set(seq) - {c.trip.org}
        if len(visited) != c.trip.visiting_city_number:
            p.append(CheckResult(check="route", status="fail", actual=sorted(visited),
                                 expected=c.trip.visiting_city_number, message="wrong number of visited cities"))
        return _family("route", p, len(seq), "route cities")

    def _destination(self, c: _Ctx) -> list[CheckResult]:
        # Official eval checks the destination state only for 5/7-day trips; a
        # 3-day plan to the wrong city passes there.
        visited = sorted({x for d in c.plan.days for x in d.cities()} - {c.trip.org})
        if c.trip.visiting_city_number == 1:
            ok = visited == [c.trip.dest]
        else:
            ok = bool(visited) and all(c.db.cities().get(x) == c.trip.dest for x in visited)
        return [CheckResult(check="ext_destination", status="pass" if ok else "fail", actual=visited,
                            expected=c.trip.dest)]

    def _complete(self, c: _Ctx) -> list[CheckResult]:
        p: list[CheckResult] = []
        n = len(c.plan.days)
        for d in c.plan.days:
            if d.is_travel_day() and d.transportation is None:
                p.append(CheckResult(check="complete", status="fail", slot=f"day{d.day}.transportation",
                                     message="travel day without transportation"))
            if not d.is_travel_day():
                if not d.attractions:
                    p.append(CheckResult(check="complete", status="fail", slot=f"day{d.day}.attractions",
                                         message="full day without attractions"))
                for m in MEALS:
                    if not getattr(d, m):
                        p.append(CheckResult(check="complete", status="fail", slot=f"day{d.day}.{m}",
                                             message="full day missing a meal"))
            if d.day != n and not d.accommodation:
                p.append(CheckResult(check="complete", status="fail", slot=f"day{d.day}.accommodation",
                                     message="no accommodation before the last day"))
        return _family("complete", p, n, "days")

    def _entity_exists(self, c: _Ctx) -> list[CheckResult]:
        p = []
        ents = c.entities()
        for slot, kind, i in ents:
            if not i or c.row(i) is None:
                p.append(CheckResult(check="entity_exists", status="fail", slot=slot, actual=i,
                                     message=f"{kind} not in the database"))
            elif kind_of(i) != kind:
                p.append(CheckResult(check="entity_exists", status="fail", slot=slot, actual=i,
                                     expected=kind, message="wrong entity kind for this slot"))
        return _family("entity_exists", p, len(ents), "entity references")

    # ---------------------------------------------------------- transport
    def _transport_route(self, c: _Ctx) -> list[CheckResult]:
        p, n = [], 0
        for d in c.plan.days:
            t = d.transportation
            if t is None:
                continue
            n += 1
            slot = f"day{d.day}.transportation"
            cities = d.cities()
            if not d.is_travel_day() or [t.origin, t.dest] != cities:
                p.append(CheckResult(check="transport_route", status="fail", slot=slot, actual=[t.origin, t.dest],
                                     expected=cities, message="transport does not match the day's route"))
            if t.mode == "unknown":
                p.append(CheckResult(check="transport_route", status="fail", slot=slot, actual=t.mode,
                                     message="transport mode not in the sandbox (no flight number, "
                                             "self-driving or taxi)"))
            elif t.mode == "flight":
                r = c.row(t.flight_id or "", "flight")
                if r is None:
                    p.append(CheckResult(check="transport_route", status="unknown", slot=slot,
                                         actual=t.flight_id, message="flight record unavailable"))
                elif (r["origin"], r["dest"]) != (t.origin, t.dest):
                    p.append(CheckResult(check="transport_route", status="fail", slot=slot,
                                         actual=[r["origin"], r["dest"]], expected=[t.origin, t.dest],
                                         message="flight flies a different route"))
            else:
                if t.flight_id is not None:
                    p.append(CheckResult(check="transport_route", status="fail", slot=slot, actual=t.flight_id,
                                         message="ground transportation references a flight ticket"))
                leg = c.db.ground(t.origin, t.dest)
                if leg is None or not leg.feasible:
                    c.missing.append(f"ground:{t.origin}->{t.dest}")
                    p.append(CheckResult(check="transport_route", status="fail", slot=slot,
                                         actual=f"{t.mode} {t.origin}->{t.dest}",
                                         message="no usable distance record for this ground leg"))
        return _family("transport_route", p, n, "transport legs")

    def _flight_date(self, c: _Ctx) -> list[CheckResult]:
        # Official eval matches flight number + cities but never the date.
        p, n = [], 0
        for d in c.plan.days:
            t = d.transportation
            if t is None or t.mode != "flight":
                continue
            r = c.row(t.flight_id or "", "flight")
            if r is None or not 1 <= d.day <= len(c.trip.dates):
                p.append(CheckResult(check="ext_flight_date", status="unknown", slot=f"day{d.day}.transportation",
                                     actual=t.flight_id, message="flight record or travel date unavailable"))
                continue
            n += 1
            if r["date"] != c.trip.dates[d.day - 1]:
                p.append(CheckResult(check="ext_flight_date", status="fail", slot=f"day{d.day}.transportation",
                                     actual=r["date"], expected=c.trip.dates[d.day - 1]))
        if not p and n == 0:
            return [CheckResult(check="ext_flight_date", status="pass", message="no flights")]
        return _family("ext_flight_date", p, n, "flights")

    def _transport_conflict(self, c: _Ctx) -> list[CheckResult]:
        modes = {d.transportation.mode for d in c.plan.days if d.transportation} - {"unknown"}
        bad = rules.modes_conflict(modes)
        return [CheckResult(check="transport_conflict", status="fail" if bad else "pass", actual=sorted(modes),
                            message="self-driving cannot be combined with flights or taxis" if bad else "")]

    # ------------------------------------------------------------- places
    def _entity_city(self, c: _Ctx) -> list[CheckResult]:
        p, n = [], 0
        for d in c.plan.days:
            cities = d.cities()
            refs = [(f"day{d.day}.{m}", "restaurant", getattr(d, m)) for m in MEALS if getattr(d, m)]
            refs += [(f"day{d.day}.attractions", "attraction", a) for a in d.attractions]
            if d.accommodation:
                refs.append((f"day{d.day}.accommodation", "accommodation", d.accommodation))
            for slot, kind, i in refs:
                r = c.row(i, kind)
                if r is None:
                    p.append(CheckResult(check="entity_city", status="unknown", slot=slot, actual=i,
                                         message=f"{kind} record unavailable"))
                    continue
                n += 1
                if kind == "accommodation" and r["city"] != cities[-1]:
                    p.append(CheckResult(check="entity_city", status="fail", slot=slot, actual=r["city"],
                                         expected=cities[-1],
                                         message="accommodation must be in the city where the day ends"))
                elif r["city"] not in cities:
                    p.append(CheckResult(check="entity_city", status="fail", slot=slot, actual=r["city"],
                                         expected=cities))
        return _family("entity_city", p, n, "located entities")

    def _unique(self, c: _Ctx) -> list[CheckResult]:
        p: list[CheckResult] = []
        seen_r: dict[str, str] = {}
        seen_a: dict[str, str] = {}
        for d in c.plan.days:
            for m in MEALS:
                v = getattr(d, m)
                if not v:
                    continue
                if c.row(v, "restaurant") is None:
                    p.append(CheckResult(check="unique_restaurants", status="unknown", slot=f"day{d.day}.{m}",
                                         actual=v, message="restaurant record unavailable"))
                elif v in seen_r:
                    p.append(CheckResult(check="unique_restaurants", status="fail", slot=f"day{d.day}.{m}", actual=v,
                                         message=f"already used at {seen_r[v]}"))
                else:
                    seen_r[v] = f"day{d.day}.{m}"
            for a in d.attractions:
                if c.row(a, "attraction") is None:
                    p.append(CheckResult(check="unique_attractions", status="unknown", slot=f"day{d.day}.attractions",
                                         actual=a, message="attraction record unavailable"))
                elif a in seen_a:
                    p.append(CheckResult(check="unique_attractions", status="fail", slot=f"day{d.day}.attractions",
                                         actual=a, message=f"already visited at {seen_a[a]}"))
                else:
                    seen_a[a] = f"day{d.day}.attractions"
        if p:
            return p
        return [CheckResult(check="unique_restaurants", status="pass", message=f"{len(seen_r)} restaurants"),
                CheckResult(check="unique_attractions", status="pass", message=f"{len(seen_a)} attractions")]

    def _min_nights(self, c: _Ctx) -> list[CheckResult]:
        p, runs = [], []
        for d in c.plan.days:
            if runs and d.accommodation and runs[-1][0] == d.accommodation:
                runs[-1][2] += 1
            elif d.accommodation:
                runs.append([d.accommodation, f"day{d.day}.accommodation", 1])
        for aid, slot, nights in runs:
            r = c.row(aid, "accommodation")
            if r is None:
                p.append(CheckResult(check="min_nights", status="unknown", slot=slot, actual=aid,
                                     message="accommodation record unavailable"))
            elif nights < r["min_nights"]:
                p.append(CheckResult(check="min_nights", status="fail", slot=slot, actual=nights,
                                     expected=r["min_nights"]))
        return _family("min_nights", p, len(runs), "stays")

    # --------------------------------------------------- user constraints
    def _recompute_cost(self, c: _Ctx) -> tuple[int | None, list[str]]:
        total, missing = 0, []
        people = c.trip.people_number
        for d in c.plan.days:
            t = d.transportation
            if t is not None:
                if t.mode == "unknown" or (t.mode != "flight" and t.flight_id is not None):
                    missing.append(f"day{d.day}.transportation")  # cannot be priced
                elif t.mode == "flight":
                    r = c.row(t.flight_id or "", "flight")
                    if r is None:
                        missing.append(f"day{d.day}.transportation")
                    else:
                        total += TravelDB.flight_cost(r, people)
                else:
                    leg = c.db.ground(t.origin, t.dest)
                    cost = TravelDB.ground_cost(leg, t.mode, people) if leg else None
                    if cost is None:
                        missing.append(f"day{d.day}.transportation")
                    else:
                        total += cost
            for m in MEALS:
                v = getattr(d, m)
                if v:
                    r = c.row(v, "restaurant")
                    if r is None:
                        missing.append(f"day{d.day}.{m}")
                    else:
                        total += TravelDB.meal_cost(r, people)
            if d.accommodation:
                r = c.row(d.accommodation, "accommodation")
                if r is None:
                    missing.append(f"day{d.day}.accommodation")
                else:
                    total += TravelDB.stay_cost(r, people)
        return (None if missing else total), missing

    def _budget(self, c: _Ctx) -> list[CheckResult]:
        budget = c.spec.budget()
        if budget is None:
            return []
        ids = [x.id for x in c.spec.active("budget")]
        total, missing = self._recompute_cost(c)
        if total is None:
            # The official scorer silently adds 0 for unknown items here.
            return [CheckResult(check="budget", status="unknown", constraint_id=ids[-1], expected=budget,
                                message=f"cost cannot be computed; unreadable items: {missing}")]
        return [CheckResult(check="budget", status="pass" if total <= budget else "fail", constraint_id=ids[-1],
                            actual=total, expected=budget)]

    def _accommodation_rule(self, c: _Ctx, type_: str, name: str, ok: Callable[[str, dict], bool]) -> list[CheckResult]:
        out: list[CheckResult] = []
        for con in c.spec.active(type_, hard=True):
            p, n = [], 0
            for d in c.plan.days:
                if not d.accommodation:
                    continue
                r = c.row(d.accommodation, "accommodation")
                if r is None:
                    p.append(CheckResult(check=name, status="unknown", constraint_id=con.id,
                                         slot=f"day{d.day}.accommodation", actual=d.accommodation,
                                         message="accommodation record unavailable"))
                    continue
                n += 1
                if not ok(con.value, r):
                    p.append(CheckResult(check=name, status="fail", slot=f"day{d.day}.accommodation",
                                         constraint_id=con.id, actual=r["room_type"] if name == "room_type"
                                         else r["house_rules"], expected=con.value))
            out += _family(name, p, n, "accommodation nights")
        return out

    def _room_type(self, c: _Ctx) -> list[CheckResult]:
        return self._accommodation_rule(c, "room_type", "room_type", lambda v, r: rules.room_type_ok(v, r["room_type"]))

    def _house_rule(self, c: _Ctx) -> list[CheckResult]:
        return self._accommodation_rule(c, "house_rule", "house_rule",
                                        lambda v, r: rules.house_rule_ok(v, r["house_rules"]))

    def _cuisine(self, c: _Ctx) -> list[CheckResult]:
        out = []
        for con in c.spec.active("cuisine", hard=True):
            covered: set[str] = set()
            unresolved = []
            for d in c.plan.days:
                for m in MEALS:
                    v = getattr(d, m)
                    if not v:
                        continue
                    r = c.row(v, "restaurant")
                    if r is None:
                        unresolved.append(f"day{d.day}.{m}")
                    elif r["city"] != c.trip.org:  # official: meals at the origin don't count
                        covered |= rules.cuisines_matched(con.value, r["cuisines"])
            missing = [x for x in con.value if x not in covered]
            if missing and unresolved:
                out.append(CheckResult(check="cuisine", status="unknown", constraint_id=con.id,
                                       actual=sorted(covered), expected=con.value,
                                       message=f"unresolved restaurant records at {unresolved}"))
                continue
            out.append(CheckResult(check="cuisine", status="fail" if missing else "pass", constraint_id=con.id,
                                   actual=sorted(covered), expected=con.value,
                                   message=f"missing: {missing}" if missing else ""))
        return out

    def _transportation(self, c: _Ctx) -> list[CheckResult]:
        out = []
        for con in c.spec.active("transportation", hard=True):
            if con.value not in rules.TRANSPORT_FORBIDDEN:
                out.append(CheckResult(check="transportation", status="unknown", constraint_id=con.id,
                                       actual=con.value, message="unsupported transportation constraint"))
                continue
            legs = [d for d in c.plan.days if d.transportation]
            p = [CheckResult(check="transportation", status="fail", slot=f"day{d.day}.transportation",
                             constraint_id=con.id, actual=d.transportation.mode, expected=con.value)
                 for d in legs if d.transportation.mode != "unknown"
                 and not rules.transport_allowed(con.value, d.transportation.mode)]
            p += [CheckResult(check="transportation", status="unknown", slot=f"day{d.day}.transportation",
                              constraint_id=con.id, actual="unknown", expected=con.value,
                              message="transport mode unknown; cannot verify")
                  for d in legs if d.transportation.mode == "unknown"]
            out += p or [CheckResult(check="transportation", status="pass", constraint_id=con.id)]
        return out

    def _locks(self, c: _Ctx) -> list[CheckResult]:
        out = []
        for con in c.spec.active("lock"):
            slot, want = con.value["slot"], con.value["value"]
            try:
                got = c.plan.slot_value(slot)
            except (KeyError, AttributeError, ValueError):
                got = None
            out.append(CheckResult(check="lock", status="pass" if got == want else "fail", slot=slot,
                                   constraint_id=con.id, actual=got, expected=want))
        return out

    def _excluded(self, c: _Ctx) -> list[CheckResult]:
        out = []
        for con in c.spec.active("exclude_entity"):
            hits = [slot for slot, _, i in c.entities() if i == con.value]
            out += [CheckResult(check="exclude", status="fail", slot=s, constraint_id=con.id, actual=con.value)
                    for s in hits] or [CheckResult(check="exclude", status="pass", constraint_id=con.id)]
        return out

    def _unsupported(self, c: _Ctx) -> list[CheckResult]:
        return [CheckResult(check="unsupported_constraint", status="unknown", constraint_id=con.id, actual=con.type,
                            message="hard constraint type this validator cannot check")
                for con in c.spec.active(hard=True) if con.type not in SUPPORTED]
