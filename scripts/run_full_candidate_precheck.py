"""Independent full-candidate Z3 feasibility precheck on the dev split."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Any

import z3
from run_experiment import ROOT, SPLITS, load_rows

from common import rules
from common.db import TravelDB
from common.official import official_check
from contracts.interfaces import TaskContext
from contracts.registry import build
from contracts.schemas import DayPlan, Plan, RequestSpec, Transport
from modules.b_retrieval.eval_metrics import latency_summary
from modules.d_harness.official_format import to_official

MEALS = ("breakfast", "lunch", "dinner")
SUPPORTED = {"budget", "transportation", "room_type", "house_rule", "cuisine"}
PRECHECK_SPLITS = {**SPLITS, "unsat": "unsat_seed.json"}


@dataclass(frozen=True)
class Choice:
    selected: z3.BoolRef
    value: str | Transport | None
    cost: int


def domain(solver: z3.Solver, slot: str, options: list[tuple[Any, int]]) -> list[Choice]:
    choices = [Choice(z3.Bool(f"{slot}_{i}"), value, cost) for i, (value, cost) in enumerate(options)]
    solver.add(z3.PbEq([(option.selected, 1) for option in choices], 1) if choices else z3.BoolVal(False))
    return choices


def selected(model: z3.ModelRef, options: list[Choice]) -> Any:
    return next(option.value for option in options if z3.is_true(model.eval(option.selected, model_completion=True)))


def solve(db: TravelDB, spec: RequestSpec, timeout_ms: int) -> tuple[dict[str, Any], Plan | None]:
    trip = spec.trip
    if trip.days != 3 or trip.visiting_city_number != 1 or len(trip.dates) != 3 or trip.org == trip.dest:
        return {"status": "unsupported", "reason": "requires an intercity three-day single-destination trip"}, None
    if spec.ambiguities or any(c.type not in SUPPORTED for c in spec.active(hard=True)):
        return {"status": "unsupported", "reason": "requires supported, unambiguous static constraints"}, None

    t0 = perf_counter()
    solver = z3.Solver()
    solver.set(timeout=timeout_ms)
    people = trip.people_number
    org, dest = trip.org, trip.dest
    forbidden = set()
    for constraint in spec.active("transportation", hard=True):
        if constraint.value not in rules.TRANSPORT_FORBIDDEN:
            return {"status": "unsupported", "reason": f"unsupported transportation constraint {constraint.value!r}"}, None
        forbidden.add(rules.TRANSPORT_FORBIDDEN[constraint.value])
    legs = {}
    counts = {}
    for day, start, end in ((1, org, dest), (3, dest, org)):
        flights = db.flights(start, end, trip.dates[day - 1])
        counts[f"day{day}_route_date_flights"] = len(flights)
        options = []
        if "flight" not in forbidden:
            options.extend(
                (Transport(mode="flight", origin=start, dest=end, flight_id=f["id"]), db.flight_cost(f, people))
                for f in flights
            )
        ground = db.ground(start, end)
        for mode in ("self-driving", "taxi"):
            if ground is not None and mode not in forbidden:
                cost = db.ground_cost(ground, mode, people)
                if cost is not None:
                    options.append((Transport(mode=mode, origin=start, dest=end), cost))
        legs[day] = domain(solver, f"transport_{day}", options)
        counts[f"day{day}_allowed_legs"] = len(options)
    driving = [
        z3.Or([option.selected for option in legs[day] if option.value.mode == "self-driving"])
        for day in (1, 3)
    ]
    solver.add(driving[0] == driving[1])

    hotels = db.accommodations(dest)
    counts["destination_accommodations"] = len(hotels)
    room_types = spec.active("room_type", hard=True)
    house_rules = spec.active("house_rule", hard=True)
    allowed_hotels = [
        row for row in hotels
        if all(rules.room_type_ok(c.value, row["room_type"]) for c in room_types)
        and all(rules.house_rule_ok(c.value, row["house_rules"]) for c in house_rules)
    ]
    hotel_options = [(row["id"], db.stay_cost(row, people)) for row in allowed_hotels]
    stays = {day: domain(solver, f"stay_{day}", hotel_options) for day in (1, 2)}
    for hotel, first, second in zip(allowed_hotels, stays[1], stays[2], strict=True):
        if hotel["min_nights"] > 2:
            solver.add(z3.Not(first.selected), z3.Not(second.selected))
        elif hotel["min_nights"] == 2:
            solver.add(first.selected == second.selected)

    restaurants = {city: db.restaurants(city) for city in (org, dest)}
    counts.update(origin_restaurants=len(restaurants[org]), destination_restaurants=len(restaurants[dest]))
    by_restaurant = defaultdict(list)
    meals = {}
    for day in (1, 2, 3):
        cities = (dest,) if day == 2 else (org, dest)
        options = [(row["id"], db.meal_cost(row, people)) for city in cities for row in restaurants[city]]
        if day != 2:
            options.append((None, 0))
        for meal in MEALS:
            choices = domain(solver, f"{meal}_{day}", options)
            meals[day, meal] = choices
            for option in choices:
                if option.value is not None:
                    by_restaurant[option.value].append(option.selected)
    for used in by_restaurant.values():
        solver.add(z3.AtMost(*used, 1))

    for constraint in spec.active("cuisine", hard=True):
        for cuisine in constraint.value:
            matching = [
                option for row in restaurants[dest]
                if rules.cuisines_matched([cuisine], row["cuisines"])
                for option in by_restaurant[row["id"]]
            ]
            solver.add(z3.Or(matching))
    attractions = db.attractions(dest)
    counts["destination_attractions"] = len(attractions)
    visit = domain(solver, "attraction_2", [(row["id"], 0) for row in attractions])

    budget = spec.budget()
    groups = [*legs.values(), *stays.values(), *meals.values()]
    costs = [z3.If(option.selected, option.cost, 0) for group in groups for option in group]
    total = z3.Sum(costs)
    if budget is not None:
        solver.add(total <= budget)

    start = perf_counter()
    verdict = solver.check()
    checked = {
        "candidate_counts": counts,
        "model_build_ms": round((start - t0) * 1000, 3),
        "z3_check_ms": round((perf_counter() - start) * 1000, 3),
        "z3_status": str(verdict),
    }
    if verdict == z3.unsat:
        return {**checked, "status": "proven_infeasible", "reason": "unsat in the stated model domain"}, None
    if verdict == z3.unknown:
        reason = solver.reason_unknown()
        return {**checked, "status": "timeout" if reason == "timeout" else "unknown", "reason": reason}, None

    model = solver.model()
    days = []
    for day, city in enumerate((f"from {org} to {dest}", dest, f"from {dest} to {org}"), start=1):
        days.append(DayPlan(
            day=day, current_city=city,
            transportation=selected(model, legs[day]) if day in legs else None,
            accommodation=selected(model, stays[day]) if day in stays else None,
            attractions=[selected(model, visit)] if day == 2 else [],
            **{meal: selected(model, meals[day, meal]) for meal in MEALS},
        ))
    result = {**checked, "status": "sat", "model_cost_usd": model.eval(total, model_completion=True).as_long()}
    return result, Plan(task_id=spec.task_id, plan_version=1, days=days)


def resolve_split(name: str) -> Path:
    if name in PRECHECK_SPLITS:
        return ROOT / "data" / "splits" / PRECHECK_SPLITS[name]
    return Path(name)


def task_row(task: dict[str, Any], rows: list[dict[str, Any]] | None) -> tuple[dict[str, Any], bool]:
    if "index" in task:
        assert rows is not None
        row = rows[task["index"]]
        if hashlib.sha1(row["query"].encode()).hexdigest()[:10] != task["query_sha1"]:
            raise ValueError(f"validation source changed for {task['task_id']}")
        return row, True
    query = task.get("query") or (
        f"Plan a {task['days']}-day trip from {task['org']} to {task['dest']} "
        f"for {task['people_number']} people, budget ${task['budget']}."
    )
    return {**task, "query": query}, False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", default="dev", help="dev | eval | unsat | path to split json")
    parser.add_argument("--timeout-ms", type=int, default=15_000)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.timeout_ms < 1 or (args.limit is not None and args.limit < 1):
        parser.error("--timeout-ms and --limit must be positive")

    split = resolve_split(args.split)
    tasks = json.loads(split.read_text())[: args.limit]
    needs_validation_rows = any("index" in task for task in tasks)
    rows = load_rows() if needs_validation_rows else None
    db = TravelDB()
    parser_module = build("constraint_manager", "oracle", db=db)
    validator = build("validator", "reference", db=db)
    records = []
    for task in tasks:
        row, has_official = task_row(task, rows)
        task_id = task["task_id"]
        context = TaskContext(task_id=task_id, turn=0, meta={"task": row})
        spec = parser_module.update(row["query"], None, context).spec
        answer, plan = solve(db, spec, args.timeout_ms)
        record = {"task_id": task_id, "route": [spec.trip.org, spec.trip.dest], "budget_usd": spec.budget(), **answer}
        if plan is not None:
            validation = validator.validate(spec, plan)
            official = official_check(row, to_official(plan, db)) if has_official else None
            official_ok = True if official is None else official["pass"]
            verified = (
                validation.verdict == "pass"
                and official_ok
                and validation.recomputed_cost == answer["model_cost_usd"]
            )
            record.update(
                status="feasible" if verified else "unverified",
                independent_cost_usd=validation.recomputed_cost,
                validator_verdict=validation.verdict,
                validator_issues=[c.model_dump(mode="json") for c in validation.checks if c.status != "pass"],
                official=official,
                witness=plan.model_dump(mode="json"),
            )
        records.append(record)
        print(task_id, record["status"], record.get("z3_check_ms"), record.get("independent_cost_usd"), flush=True)

    version = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    counts = Counter(row["status"] for row in records)
    results = {
        "solver": "independent offline Z3 precheck",
        "z3_version": z3.get_version_string(),
        "repo_commit": version,
        "split": split.name,
        "n_tasks": len(tasks),
        "z3_timeout_ms_per_task": args.timeout_ms,
        "candidate_source": "complete route/date and city queries of local official TravelPlanner SQLite",
        "scope": "initial, three-day, one destination, outbound on day 1 and return on day 3, "
                 "all allowed modes and destination bookings, optional travel-day meals, "
                 "one mandatory day-2 attraction, no optional attractions or final-night lodging",
        "summary": {status: counts[status] for status in
                    ("feasible", "proven_infeasible", "timeout", "unknown", "unverified", "unsupported")},
        "timing_ms": {
            "model_build": latency_summary([r["model_build_ms"] for r in records if "model_build_ms" in r]),
            "z3_check": latency_summary([r["z3_check_ms"] for r in records if "z3_check_ms" in r]),
        },
        "records": records,
    }
    stem = split.stem
    out = args.out or ROOT / "runs" / f"{datetime.now():%Y%m%d-%H%M%S-%f}-{stem}-full-candidates" / "precheck.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
