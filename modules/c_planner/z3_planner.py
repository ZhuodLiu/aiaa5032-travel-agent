"""Exact single-destination planner for the supplied candidate pools.

The model is finite: every transport, meal, hotel and attraction choice comes
from module B's candidates (plus a locked entity when necessary). Z3 therefore
proves infeasibility within those candidates and the requested repair scope.
The objective is lexicographic: changes first, preferences second, cost last.
"""

from __future__ import annotations

import time
from typing import Any

from z3 import And, Bool, If, Implies, Int, Not, Optimize, Or, Sum, sat, unknown

from common import rules
from common.db import TravelDB
from contracts.registry import register
from contracts.schemas import (
    CandidateSet,
    Capabilities,
    Conflict,
    DayPlan,
    Plan,
    RepairScope,
    RequestSpec,
    SolveResult,
    Transport,
)

MEALS = ("breakfast", "lunch", "dinner")
SUPPORTED = {
    "budget",
    "lodging_budget",
    "same_accommodation",
    "transportation",
    "house_rule",
    "room_type",
    "cuisine",
    "lock",
    "exclude_entity",
    "preference",
}


@register("planner", "z3")
class Z3Planner:
    capabilities = Capabilities(
        name="z3",
        exact=True,
        supports_locks=True,
        supports_min_change=True,
        supports_repair_scope=True,
    )

    def __init__(self, db: TravelDB, **_: Any):
        self.db = db

    def solve(
        self,
        spec: RequestSpec,
        candidates: CandidateSet,
        prev_plan: Plan | None,
        scope: RepairScope,
        time_limit_s: float,
    ) -> SolveResult:
        started = time.monotonic()

        def elapsed_ms() -> int:
            return int((time.monotonic() - started) * 1000)

        if (
            spec.trip.visiting_city_number != 1
            or spec.trip.days < 3
            or len(spec.trip.dates) < spec.trip.days
        ):
            return SolveResult(
                task_id=spec.task_id,
                status="error",
                scope=scope,
                message="Z3 planner supports dated single-destination trips of at least three days",
            )
        unsupported = [c for c in spec.active(hard=True) if c.type not in SUPPORTED]
        unsupported += [
            c
            for c in spec.active(hard=True)
            if (
                c.type == "room_type"
                and c.value not in rules.ROOM_TYPE_SQL
                or c.type == "house_rule"
                and c.value not in rules.HOUSE_RULE_FORBIDDEN
                or c.type == "transportation"
                and c.value not in rules.TRANSPORT_FORBIDDEN
            )
        ]
        if unsupported:
            return SolveResult(
                task_id=spec.task_id,
                status="error",
                scope=scope,
                message=f"unsupported hard constraints: {[c.type for c in unsupported]}",
            )
        if time_limit_s <= 0:
            return SolveResult(task_id=spec.task_id, status="timeout", scope=scope,
                               message="solver time limit is not positive")

        repair = prev_plan is not None and scope.level > 0
        editable = self._editable_slots(spec, prev_plan, scope) if repair else None
        model = _Formulation(self.db, spec, candidates, prev_plan, scope, editable)
        if model.impossible:
            return self._failure(model, scope, elapsed_ms())

        model.optimize.set(timeout=max(1, int(time_limit_s * 1000)))
        if prev_plan is not None and repair:
            model.optimize.minimize(Sum(list(model.changed.values())))
        if model.preference_terms:
            model.optimize.maximize(Sum(model.preference_terms))
        model.optimize.minimize(model.cost)

        check = model.optimize.check()
        if check == sat:
            plan = model.plan(prev_plan.plan_version + 1 if prev_plan else 1)
            return SolveResult(
                task_id=spec.task_id,
                status="feasible",
                plan=plan,
                total_cost=model.total_cost(plan),
                changed_slots=plan.changed_slots(prev_plan),
                preference_score=model.preference_score(plan),
                optimal=True,
                scope=RepairScope(
                    level=scope.level,
                    editable_slots=sorted(editable) if editable is not None else None,
                    frozen_slots=scope.frozen_slots,
                    feedback=scope.feedback,
                ),
                solver_time_ms=elapsed_ms(),
            )
        if check == unknown:
            status = "timeout" if elapsed_ms() >= int(time_limit_s * 1000) else "unknown"
            return SolveResult(
                task_id=spec.task_id,
                status=status,
                scope=scope,
                message=f"Z3 returned unknown ({model.optimize.reason_unknown()})",
                solver_time_ms=elapsed_ms(),
            )
        return self._failure(model, scope, elapsed_ms())

    # ------------------------------------------------------------------
    def _editable_slots(self, spec: RequestSpec, prev: Plan, scope: RepairScope) -> set[str]:
        all_slots = self._all_slots(spec.trip.days)
        if scope.level >= 3:
            editable = set(all_slots)
        else:
            dirty = self._dirty_slots(spec, prev)
            editable = dirty | set(scope.editable_slots or [])
            if scope.level >= 2:
                dirty_days = {slot.split(".", 1)[0] for slot in dirty if slot.startswith("day")}
                editable |= {slot for slot in all_slots if slot.split(".", 1)[0] in dirty_days}
                if any(slot.endswith(".transportation") for slot in dirty):
                    editable |= {"day1.transportation", f"day{spec.trip.days}.transportation"}
                if any(slot.endswith(".accommodation") for slot in dirty):
                    editable |= {slot for slot in all_slots if slot.endswith(".accommodation")}
        return editable - set(spec.locks()) - set(scope.frozen_slots)

    def _dirty_slots(self, spec: RequestSpec, plan: Plan) -> set[str]:
        trip = spec.trip
        n = trip.days
        locks = spec.locks()
        excluded = spec.excluded()
        dirty: set[str] = set()
        cost_slots = {
            "day1.transportation",
            f"day{n}.transportation",
            *(f"day{d}.{meal}" for d in range(1, n + 1) for meal in MEALS),
            *(f"day{d}.accommodation" for d in range(1, n)),
        }

        for slot, want in locks.items():
            try:
                if plan.slot_value(slot) != want:
                    dirty.add(slot)
            except (AttributeError, KeyError, ValueError):
                dirty.add(slot)

        for day in plan.days:
            if day.is_travel_day() and day.transportation is None:
                dirty.add(f"day{day.day}.transportation")
            if not day.is_travel_day():
                for meal in MEALS:
                    if not getattr(day, meal):
                        dirty.add(f"day{day.day}.{meal}")
                if not day.attractions:
                    dirty.add(f"day{day.day}.attractions")
            if day.day != n and not day.accommodation:
                dirty.add(f"day{day.day}.accommodation")

        for slot, value in plan.slots().items():
            if self._ids(value) & excluded:
                dirty.add(slot)

        for day in plan.days:
            transport = day.transportation
            if transport is None:
                continue
            slot = f"day{day.day}.transportation"
            if transport.mode == "unknown":
                dirty.add(slot)
            elif transport.mode == "flight":
                row = self._row(transport.flight_id)
                expected_date = trip.dates[day.day - 1] if day.day <= len(trip.dates) else None
                if (
                    row is None
                    or (row["origin"], row["dest"], row["date"])
                    != (transport.origin, transport.dest, expected_date)
                ):
                    dirty.add(slot)
            else:
                leg = self.db.ground(transport.origin, transport.dest)
                if leg is None or not leg.feasible:
                    dirty.add(slot)
            for constraint in spec.active("transportation"):
                if constraint.value in rules.TRANSPORT_FORBIDDEN and not rules.transport_allowed(
                    constraint.value, transport.mode
                ):
                    dirty.add(slot)

        modes = {
            day.transportation.mode
            for day in plan.days
            if day.transportation is not None and day.transportation.mode != "unknown"
        }
        if rules.modes_conflict(modes):
            dirty |= {"day1.transportation", f"day{n}.transportation"}

        for day in plan.days:
            if not day.accommodation or (row := self._row(day.accommodation)) is None:
                continue
            slot = f"day{day.day}.accommodation"
            if row["city"] != trip.dest or row["min_nights"] > n - 1:
                dirty.add(slot)
            if any(not rules.room_type_ok(c.value, row["room_type"]) for c in spec.active("room_type")):
                dirty.add(slot)
            if any(not rules.house_rule_ok(c.value, row["house_rules"]) for c in spec.active("house_rule")):
                dirty.add(slot)

        runs: list[list[Any]] = []
        for day in plan.days:
            if day.accommodation and runs and runs[-1][0] == day.accommodation:
                runs[-1][1].append(f"day{day.day}.accommodation")
            elif day.accommodation:
                runs.append([day.accommodation, [f"day{day.day}.accommodation"]])
        for accommodation_id, slots in runs:
            row = self._row(accommodation_id)
            if row is not None and len(slots) < row["min_nights"]:
                dirty |= set(slots)

        lodging_cap = spec.lodging_budget()
        if lodging_cap is not None or spec.active("same_accommodation", hard=True):
            slots = {f"day{day}.accommodation" for day in range(1, n)}
            ids = [plan.slot_value(slot) for slot in sorted(slots)]
            rows = [self._row(entity_id) for entity_id in ids]
            if (spec.active("same_accommodation", hard=True) and len(set(ids)) != 1) or (
                lodging_cap is not None and (
                    any(row is None for row in rows)
                    or sum(TravelDB.stay_cost(row, trip.people_number) for row in rows if row) > lodging_cap
                )
            ):
                dirty |= slots

        required_cuisines = {
            cuisine for constraint in spec.active("cuisine") for cuisine in constraint.value
        }
        covered: set[str] = set()
        for day in plan.days:
            for meal in MEALS:
                row = self._row(getattr(day, meal))
                if row is not None and row["city"] != trip.org:
                    covered |= rules.cuisines_matched(list(required_cuisines), row["cuisines"])
        if not required_cuisines <= covered:
            dirty |= {f"day{day.day}.{meal}" for day in plan.days for meal in MEALS}

        budget = spec.budget()
        if budget is not None:
            cost = self._plan_cost(plan, people=trip.people_number)
            if cost is not None and cost > budget:
                dirty |= cost_slots
        return {slot for slot in dirty if slot in self._all_slots(n)}

    def _failure(self, model: _Formulation, scope: RepairScope, solver_time_ms: int) -> SolveResult:
        if model.impossible:
            _, _, detail = model.impossible[0]
            slots = sorted({slot for slot, _, _ in model.impossible})
            pools = list(dict.fromkeys(pool for _, pool, _ in model.impossible))
        else:
            detail = "Z3 found no feasible plan within the supplied candidates and repair scope"
            if model.spec.budget() is not None:
                slots = sorted(
                    slot
                    for slot in (model.editable or model.all_slots)
                    if not slot.endswith(".attractions")
                )
            else:
                slots = sorted(model.editable or model.all_slots)
            pools = self._pools_for_slots(slots, model.spec.trip.dest)
        constraints = [c.id for c in model.spec.active(hard=True)]
        return SolveResult(
            task_id=model.spec.task_id,
            status="infeasible",
            scope=scope,
            conflict=Conflict(
                constraint_ids=constraints,
                slots=slots,
                pool_keys=pools,
                message=detail,
            ),
            message=detail,
            solver_time_ms=solver_time_ms,
        )

    # ------------------------------------------------------------------
    def _row(self, entity_id: str | None) -> dict[str, Any] | None:
        if not entity_id:
            return None
        try:
            return self.db.get(entity_id)
        except ValueError:
            return None

    @staticmethod
    def _ids(value: Any) -> set[str]:
        if isinstance(value, str):
            return {value}
        if isinstance(value, list):
            return {str(item) for item in value}
        if isinstance(value, dict) and value.get("flight_id"):
            return {str(value["flight_id"])}
        return set()

    @staticmethod
    def _all_slots(days: int) -> set[str]:
        return {
            "day1.transportation",
            f"day{days}.transportation",
            *(f"day{d}.{meal}" for d in range(1, days + 1) for meal in MEALS),
            *(f"day{d}.accommodation" for d in range(1, days)),
            *(f"day{d}.attractions" for d in range(2, days)),
        }

    @staticmethod
    def _pools_for_slots(slots: list[str] | set[str], dest: str) -> list[str]:
        pools: list[str] = []
        for slot in slots:
            if slot.endswith(".transportation"):
                pools += ["flight:out", "flight:back"]
            elif slot.endswith((".breakfast", ".lunch", ".dinner")):
                pools.append(f"restaurant:{dest}")
            elif slot.endswith(".accommodation"):
                pools.append(f"accommodation:{dest}")
            elif slot.endswith(".attractions"):
                pools.append(f"attraction:{dest}")
        return list(dict.fromkeys(pools))

    def _plan_cost(self, plan: Plan, people: int) -> int | None:
        total = 0
        for day in plan.days:
            transport = day.transportation
            if transport is not None:
                if transport.mode == "flight":
                    row = self._row(transport.flight_id)
                    if row is None:
                        return None
                    total += TravelDB.flight_cost(row, people)
                else:
                    leg = self.db.ground(transport.origin, transport.dest)
                    cost = TravelDB.ground_cost(leg, transport.mode, people) if leg else None
                    if cost is None:
                        return None
                    total += cost
            for meal in MEALS:
                row = self._row(getattr(day, meal))
                if row is not None:
                    total += TravelDB.meal_cost(row, people)
            if day.accommodation and (row := self._row(day.accommodation)) is not None:
                total += TravelDB.stay_cost(row, people)
        return total


class _Formulation:
    def __init__(
        self,
        db: TravelDB,
        spec: RequestSpec,
        candidates: CandidateSet,
        prev: Plan | None,
        scope: RepairScope,
        editable: set[str] | None,
    ):
        self.db = db
        self.spec = spec
        self.candidates = candidates
        self.prev = prev
        self.scope = scope
        self.editable = editable
        self.trip = spec.trip
        self.n = self.trip.days
        self.all_slots = Z3Planner._all_slots(self.n)
        self.locks = spec.locks()
        self.excluded = spec.excluded()
        self.impossible: list[tuple[str, str, str]] = []
        self.optimize = Optimize()
        self.changed: dict[str, Any] = {}
        self.preference_terms: list[Any] = []
        self.cost_terms: list[Any] = []
        self._rows: dict[str, dict[str, Any] | None] = {}
        self._meal_vars: dict[str, Any] = {}
        self._meal_options: dict[str, list[str | None]] = {}
        self._acc_vars: dict[str, Any] = {}
        self._acc_options: list[str] = []
        self._transport_vars: dict[str, Any] = {}
        self._transport_options: dict[str, list[Transport]] = {}
        self._attr_vars: dict[str, Any] = {}
        self._attr_options: list[str] = []

        self._build_transport()
        self._build_meals()
        self._build_accommodation()
        self._build_attractions()
        budget = spec.budget()
        if budget is not None:
            self.optimize.add(Sum(self.cost_terms) <= budget)
        self.cost = Sum(self.cost_terms) if self.cost_terms else 0

    def _build_transport(self) -> None:
        for day, pool_key in ((1, "flight:out"), (self.n, "flight:back")):
            slot = f"day{day}.transportation"
            origin, dest = (
                (self.trip.org, self.trip.dest)
                if day == 1
                else (self.trip.dest, self.trip.org)
            )
            options: list[Transport] = []
            if "flight" not in self._forbidden_modes():
                for entity_id in [*self._pool_ids(pool_key), *self._locked_flight_ids(slot)]:
                    row = self._row(entity_id)
                    if (
                        row is not None
                        and entity_id not in self.excluded
                        and (row["origin"], row["dest"], row["date"])
                        == (origin, dest, self.trip.dates[day - 1])
                    ):
                        self._append_unique(
                            options,
                            Transport(mode="flight", origin=origin, dest=dest, flight_id=entity_id),
                        )
            leg = self.db.ground(origin, dest)
            if leg is not None and leg.feasible:
                for mode in ("self-driving", "taxi"):
                    if mode not in self._forbidden_modes():
                        self._append_unique(options, Transport(mode=mode, origin=origin, dest=dest))
            variable = Int(f"transport_{day}")
            self._require_options(slot, pool_key, options)
            self.optimize.add(Or([variable == i for i in range(len(options))]))
            self._fix_or_track(slot, variable, options, key=pool_key)
            self._transport_vars[slot] = variable
            self._transport_options[slot] = options
            for i, option in enumerate(options):
                cost = self._transport_price(option)
                if cost is not None:
                    self.cost_terms.append(If(variable == i, cost, 0))

        out = self._transport_vars["day1.transportation"]
        back = self._transport_vars[f"day{self.n}.transportation"]
        out_options = self._transport_options["day1.transportation"]
        back_options = self._transport_options[f"day{self.n}.transportation"]
        for i, first in enumerate(out_options):
            for j, second in enumerate(back_options):
                if rules.modes_conflict({first.mode, second.mode}):
                    self.optimize.add(Not(And(out == i, back == j)))

    def _build_meals(self) -> None:
        valid = [
            entity_id
            for entity_id in self._pool_ids(f"restaurant:{self.trip.dest}")
            if (
                (row := self._row(entity_id)) is not None
                and entity_id not in self.excluded
                and row["city"] == self.trip.dest
            )
        ]
        for constraint in self.spec.active("lock"):
            slot, value = constraint.value["slot"], constraint.value["value"]
            if slot.endswith((".breakfast", ".lunch", ".dinner")) and isinstance(value, str):
                row = self._row(value)
                if row is not None and value not in self.excluded and row["city"] == self.trip.dest:
                    valid.append(value)
        valid = list(dict.fromkeys(valid))

        cuisines = {
            cuisine for constraint in self.spec.active("cuisine") for cuisine in constraint.value
        }

        for day in range(1, self.n + 1):
            for meal in MEALS:
                slot = f"day{day}.{meal}"
                required = 2 <= day < self.n
                previous = self._prev_meal(day, meal)
                keep_optional = bool(
                    self.locks.get(slot)
                    or (
                        self.prev is not None
                        and previous is not None
                        and slot not in self._readonly_slots
                    )
                    or (bool(cuisines) and slot not in self._readonly_slots)
                )
                options: list[str | None] = [] if required else [None]
                options.extend(valid)
                if not required and not keep_optional:
                    options = [None]
                variable = Int(f"meal_{day}_{meal}")
                self._require_options(slot, f"restaurant:{self.trip.dest}", options)
                self.optimize.add(Or([variable == i for i in range(len(options))]))
                self._fix_or_track(slot, variable, options, key=f"restaurant:{self.trip.dest}")
                self._meal_vars[slot] = variable
                self._meal_options[slot] = options
                for i, entity_id in enumerate(options):
                    row = self._row(entity_id)
                    if row is None:
                        continue
                    price = TravelDB.meal_cost(row, self.trip.people_number)
                    rating = int(round(float(row["rating"]) * 100))
                    self.cost_terms.append(If(variable == i, price, 0))
                    if required:
                        self.preference_terms.append(If(variable == i, rating, 0))

        meals = list(self._meal_vars)
        for i, first in enumerate(meals):
            for second in meals[i + 1 :]:
                first_var, second_var = self._meal_vars[first], self._meal_vars[second]
                for first_index, first_id in enumerate(self._meal_options[first]):
                    if first_id is None:
                        continue
                    for second_index, second_id in enumerate(self._meal_options[second]):
                        if second_id == first_id:
                            self.optimize.add(Not(And(first_var == first_index, second_var == second_index)))

        for cuisine in cuisines:
            choices = []
            for slot, variable in self._meal_vars.items():
                for i, entity_id in enumerate(self._meal_options[slot]):
                    row = self._row(entity_id)
                    if (
                        row is not None
                        and row["city"] != self.trip.org
                        and cuisine in rules.cuisines_matched([cuisine], row["cuisines"])
                    ):
                        choices.append(variable == i)
            self.optimize.add(Or(choices))

    def _build_accommodation(self) -> None:
        options = [
            entity_id
            for entity_id in self._pool_ids(f"accommodation:{self.trip.dest}")
            if self._accommodation_ok(entity_id)
        ]
        for constraint in self.spec.active("lock"):
            slot, value = constraint.value["slot"], constraint.value["value"]
            if slot.endswith(".accommodation") and isinstance(value, str) and self._accommodation_ok(value):
                options.append(value)
        self._acc_options = list(dict.fromkeys(options))
        first_lodging_term = len(self.cost_terms)

        for day in range(1, self.n):
            slot = f"day{day}.accommodation"
            variable = Int(f"accommodation_{day}")
            self._require_options(slot, f"accommodation:{self.trip.dest}", self._acc_options)
            self.optimize.add(Or([variable == i for i in range(len(self._acc_options))]))
            self._fix_or_track(slot, variable, self._acc_options, key=f"accommodation:{self.trip.dest}")
            self._acc_vars[slot] = variable
            for i, entity_id in enumerate(self._acc_options):
                row = self._row(entity_id)
                if row is None:
                    continue
                price = TravelDB.stay_cost(row, self.trip.people_number)
                rating = int(round(float(row["rating"]) * 100))
                self.cost_terms.append(If(variable == i, price, 0))
                self.preference_terms.append(If(variable == i, rating, 0))

        nights = [self._acc_vars[f"day{day}.accommodation"] for day in range(1, self.n)]
        if (lodging_cap := self.spec.lodging_budget()) is not None:
            self.optimize.add(Sum(self.cost_terms[first_lodging_term:]) <= lodging_cap)
        if self.spec.active("same_accommodation", hard=True):
            self.optimize.add([night == nights[0] for night in nights[1:]])
        for start in range(len(nights)):
            for i, entity_id in enumerate(self._acc_options):
                row = self._row(entity_id)
                if row is None:
                    continue
                is_start = And(nights[start] == i, Or(start == 0, nights[start - 1] != i))
                needed = max(1, int(row["min_nights"]))
                if start + needed > len(nights):
                    self.optimize.add(Not(is_start))
                else:
                    self.optimize.add(
                        Implies(
                            is_start,
                            And([nights[start + offset] == i for offset in range(1, needed)]),
                        )
                    )

    def _build_attractions(self) -> None:
        options = [
            entity_id
            for entity_id in self._pool_ids(f"attraction:{self.trip.dest}")
            if (
                (row := self._row(entity_id)) is not None
                and entity_id not in self.excluded
                and row["city"] == self.trip.dest
            )
        ]
        for constraint in self.spec.active("lock"):
            slot, value = constraint.value["slot"], constraint.value["value"]
            if slot.endswith(".attractions") and isinstance(value, list) and len(value) == 1:
                row = self._row(value[0])
                if row is not None and row["city"] == self.trip.dest and value[0] not in self.excluded:
                    options.append(value[0])
        self._attr_options = list(dict.fromkeys(options))

        for day in range(2, self.n):
            slot = f"day{day}.attractions"
            variable = Int(f"attraction_{day}")
            self._require_options(slot, f"attraction:{self.trip.dest}", self._attr_options)
            self.optimize.add(Or([variable == i for i in range(len(self._attr_options))]))
            self._fix_or_track(slot, variable, self._attr_options, key=f"attraction:{self.trip.dest}")
            self._attr_vars[slot] = variable

        slots = list(self._attr_vars)
        for i, first in enumerate(slots):
            for second in slots[i + 1 :]:
                self.optimize.add(self._attr_vars[first] != self._attr_vars[second])

    def _fix_or_track(
        self,
        slot: str,
        variable: Any,
        options: list[Any],
        key: str,
    ) -> None:
        old = self._previous_value(slot)
        old_index = self._option_index(options, old)
        if self.prev is not None and slot.endswith(".attractions") and isinstance(old, list):
            old_index = self._option_index(options, old[0]) if len(old) == 1 else None
        changed = Bool(f"changed_{slot.replace('.', '_')}")
        if self.prev is not None:
            self.optimize.add(changed == (old_index is None or variable != old_index))
            self.changed[slot] = changed

        lock = self._normalize_value(slot, self.locks.get(slot))
        if lock is not None:
            index = self._option_index(options, lock)
            if index is None:
                self.impossible.append((slot, key, f"locked value for {slot} is invalid"))
            else:
                self.optimize.add(variable == index)
        elif self.prev is not None and self.editable is not None and slot not in self.editable:
            if old_index is None:
                self.impossible.append((slot, key, f"frozen value for {slot} is invalid"))
            else:
                self.optimize.add(variable == old_index)

    def _previous_value(self, slot: str) -> Any:
        if self.prev is None:
            return None
        try:
            value = self.prev.slot_value(slot)
        except (AttributeError, KeyError, ValueError):
            return None
        return self._normalize_value(slot, value)

    @staticmethod
    def _normalize_value(slot: str, value: Any) -> Any:
        if slot.endswith(".transportation") and isinstance(value, dict):
            return Transport(**value)
        return value

    def _prev_meal(self, day: int, meal: str) -> str | None:
        if self.prev is None:
            return None
        try:
            return getattr(self.prev.day(day), meal)
        except KeyError:
            return None

    @property
    def _readonly_slots(self) -> set[str]:
        if self.prev is None or self.editable is None:
            return set()
        return {slot for slot in self.all_slots if slot not in self.editable}

    @staticmethod
    def _option_index(options: list[Any], value: Any) -> int | None:
        for i, option in enumerate(options):
            if option == value:
                return i
        return None

    def _require_options(self, slot: str, pool_key: str, options: list[Any]) -> None:
        if not options:
            self.impossible.append((slot, pool_key, f"no candidate is available for {slot}"))

    def _accommodation_ok(self, entity_id: str) -> bool:
        row = self._row(entity_id)
        return bool(
            row is not None
            and entity_id not in self.excluded
            and row["city"] == self.trip.dest
            and row["min_nights"] <= self.n - 1
            and all(rules.room_type_ok(c.value, row["room_type"]) for c in self.spec.active("room_type"))
            and all(rules.house_rule_ok(c.value, row["house_rules"]) for c in self.spec.active("house_rule"))
        )

    def _forbidden_modes(self) -> set[str]:
        return {
            rules.TRANSPORT_FORBIDDEN[constraint.value]
            for constraint in self.spec.active("transportation")
            if constraint.value in rules.TRANSPORT_FORBIDDEN
        }

    def _locked_flight_ids(self, slot: str) -> list[str]:
        value = self.locks.get(slot)
        return [str(value["flight_id"])] if isinstance(value, dict) and value.get("flight_id") else []

    def _transport_price(self, transport: Transport) -> int | None:
        if transport.mode == "flight":
            row = self._row(transport.flight_id)
            return TravelDB.flight_cost(row, self.trip.people_number) if row else None
        leg = self.db.ground(transport.origin, transport.dest)
        return TravelDB.ground_cost(leg, transport.mode, self.trip.people_number) if leg else None

    def _pool_ids(self, key: str) -> list[str]:
        pool = self.candidates.pools.get(key)
        return list(dict.fromkeys(pool.ids if pool else []))

    def _row(self, entity_id: str | None) -> dict[str, Any] | None:
        if not entity_id or entity_id.startswith("unresolved:"):
            return None
        if entity_id not in self._rows:
            try:
                self._rows[entity_id] = self.db.get(entity_id)
            except ValueError:
                self._rows[entity_id] = None
        return self._rows[entity_id]

    @staticmethod
    def _append_unique(options: list[Transport], value: Transport) -> None:
        if value not in options:
            options.append(value)

    def plan(self, version: int) -> Plan:
        model = self.optimize.model()

        def selected(variable: Any, options: list[Any]) -> Any:
            return options[model.eval(variable, model_completion=True).as_long()]

        days = []
        for day in range(1, self.n + 1):
            transport_slot = f"day{day}.transportation"
            transport = (
                selected(self._transport_vars[transport_slot], self._transport_options[transport_slot])
                if transport_slot in self._transport_vars
                else None
            )
            meals = {
                meal: selected(
                    self._meal_vars[f"day{day}.{meal}"],
                    self._meal_options[f"day{day}.{meal}"],
                )
                for meal in MEALS
            }
            accommodation = (
                selected(self._acc_vars[f"day{day}.accommodation"], self._acc_options)
                if day < self.n
                else None
            )
            attractions = (
                [selected(self._attr_vars[f"day{day}.attractions"], self._attr_options)]
                if f"day{day}.attractions" in self._attr_vars
                else []
            )
            current_city = (
                f"from {self.trip.org} to {self.trip.dest}"
                if day == 1
                else f"from {self.trip.dest} to {self.trip.org}"
                if day == self.n
                else self.trip.dest
            )
            days.append(
                DayPlan(
                    day=day,
                    current_city=current_city,
                    transportation=transport,
                    breakfast=meals["breakfast"],
                    lunch=meals["lunch"],
                    dinner=meals["dinner"],
                    attractions=attractions,
                    accommodation=accommodation,
                )
            )
        return Plan(task_id=self.spec.task_id, plan_version=version, days=days)

    def total_cost(self, plan: Plan) -> int:
        total = 0
        for day in plan.days:
            if day.transportation is not None:
                total += self._transport_price(day.transportation) or 0
            for meal in MEALS:
                row = self._row(getattr(day, meal))
                if row is not None:
                    total += TravelDB.meal_cost(row, self.trip.people_number)
            if day.accommodation and (row := self._row(day.accommodation)) is not None:
                total += TravelDB.stay_cost(row, self.trip.people_number)
        return total

    def preference_score(self, plan: Plan) -> float:
        ratings = []
        for day in plan.days:
            for meal in MEALS:
                row = self._row(getattr(day, meal))
                if row is not None:
                    ratings.append(float(row["rating"]))
            if day.accommodation and (row := self._row(day.accommodation)) is not None:
                ratings.append(float(row["rating"]))
        return round(sum(ratings) / len(ratings), 3) if ratings else 0.0
