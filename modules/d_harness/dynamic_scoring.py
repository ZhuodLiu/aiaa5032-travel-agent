"""Independent outcome scoring for held-out dialogues. Never reads the runtime validation verdict."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Callable
from itertools import groupby
from typing import Any

from common import rules
from common.db import TravelDB, kind_of
from contracts.interfaces import TaskContext
from contracts.schemas import Plan, RequestSpec, TurnResult
from mocks.oracle_constraints import OracleConstraintManager
from modules.d_harness.official_format import spec_to_query, to_official

SCORER_VERSION = "gold-oracle-official-v2"
OfficialCheck = Callable[[dict, list[dict]], dict]


def task_meta(cfg: dict, row: dict) -> dict:
    """Only oracle A sees task labels. A config explicitly requesting a gold frame gets only that frame."""
    if cfg["modules"]["constraint_manager"] == "oracle":
        return {"task": row}
    if cfg.get("params", {}).get("constraint_manager", {}).get("trip_from_task"):
        keys = ("org", "dest", "days", "date", "people_number", "visiting_city_number")
        return {"task": {key: row[key] for key in keys if key in row}}
    return {}


def official_record(off: dict[str, Any]) -> dict[str, Any]:
    return {
        "official_pass": off["pass"],
        "official_failed": sorted(
            key for part in ("commonsense", "hard") for key, value in (off[part] or {}).items() if value[0] is False
        ) + ([off["error"]] if off["error"] else []),
    }


def _audit_plan(plan: Plan, spec: RequestSpec, db: TravelDB, failed: list[str], unknown: list[str]) -> int | None:
    """Read typed IDs and the original trip frame; upstream checks can resolve names to other rows."""
    trip = spec.trip
    people = trip.people_number
    total = 0
    missing_cost = False
    required_cuisines = {v for c in spec.active("cuisine", hard=True) for v in c.value}
    covered = set()
    places = set()
    end_city = trip.org
    hotels = []
    modes = set()
    seen_visits = set()
    if [day.day for day in plan.days] != list(range(1, trip.days + 1)):
        failed.append("gold_days")

    def resolve(key, kind, slot):
        if not key or not db.exists(key):
            unknown.append(f"unresolved:{key or slot}")
            return None
        if kind_of(key) != kind:
            failed.append(f"entity_kind:{slot}")
            return None
        return db.get(key)

    for day in plan.days:
        prefix = f"day{day.day}"
        cities = day.cities()
        if cities[0] != end_city:
            failed.append(f"route_discontinuity:{prefix}")
        end_city = cities[-1]
        places.update(cities)
        leg = day.transportation
        if day.is_travel_day() != bool(leg):
            failed.append(f"transport_presence:{prefix}")
        if leg:
            modes.add(leg.mode)
            if [leg.origin, leg.dest] != cities:
                failed.append(f"transport_endpoints:{prefix}")
            if leg.mode == "flight":
                row = resolve(leg.flight_id, "flight", f"{prefix}.transportation")
                if row:
                    if (row["origin"], row["dest"]) != (leg.origin, leg.dest):
                        failed.append(f"flight_endpoints:{prefix}")
                    if not 1 <= day.day <= len(trip.dates) or row["date"] != trip.dates[day.day - 1]:
                        failed.append(f"flight_date:{prefix}")
                    total += db.flight_cost(row, people)
                else:
                    missing_cost = True
            elif leg.mode in ("taxi", "self-driving"):
                ground = db.ground(leg.origin, leg.dest)
                if ground is None or not ground.feasible:
                    failed.append(f"ground_route:{prefix}")
                    missing_cost = True
                else:
                    total += db.ground_cost(ground, leg.mode, people)
            else:
                unknown.append(f"unknown_transport:{prefix}")
                missing_cost = True

        if not day.is_travel_day() and not day.attractions:
            failed.append(f"missing_attraction:{prefix}")
        for field, kind, keys in (
            ("breakfast", "restaurant", [day.breakfast]), ("lunch", "restaurant", [day.lunch]),
            ("dinner", "restaurant", [day.dinner]), ("attractions", "attraction", day.attractions),
        ):
            for key in keys:
                if not key:
                    if not day.is_travel_day():
                        failed.append(f"missing:{prefix}.{field}")
                    continue
                if key in seen_visits:
                    failed.append(f"repeat:{prefix}.{field}")
                seen_visits.add(key)
                row = resolve(key, kind, f"{prefix}.{field}")
                if row is None:
                    missing_cost |= kind == "restaurant"
                    continue
                if row["city"] not in cities:
                    failed.append(f"entity_city:{prefix}.{field}")
                if kind == "restaurant":
                    total += db.meal_cost(row, people)
                    if row["city"] != trip.org:
                        covered.update(rules.cuisines_matched(list(required_cuisines), row["cuisines"]))

        hotels.append(day.accommodation)
        if day.accommodation:
            row = resolve(day.accommodation, "accommodation", f"{prefix}.accommodation")
            if row:
                if row["city"] != end_city:
                    failed.append(f"entity_city:{prefix}.accommodation")
                for constraint in spec.active("room_type", hard=True):
                    if not rules.room_type_ok(constraint.value, row["room_type"]):
                        failed.append(f"room_type:{prefix}")
                for constraint in spec.active("house_rule", hard=True):
                    if not rules.house_rule_ok(constraint.value, row["house_rules"]):
                        failed.append(f"house_rule:{prefix}")
                if row.get("max_occupancy", 0) > 0:
                    total += db.stay_cost(row, people)
                else:
                    unknown.append(f"unknown_capacity:{day.accommodation}")
                    missing_cost = True
            else:
                missing_cost = True
        elif day.day < trip.days:
            failed.append(f"missing_hotel:{prefix}")

    visited = places - {trip.org}
    if end_city != trip.org or len(visited) != trip.visiting_city_number:
        failed.append("gold_route")
    if trip.visiting_city_number == 1:
        if visited != {trip.dest}:
            failed.append("gold_destination")
    elif not visited or any(db.cities().get(city) != trip.dest for city in visited):
        failed.append("gold_destination")
    if rules.modes_conflict(modes):
        failed.append("mixed_transport_modes")
    for constraint in spec.active("transportation", hard=True):
        if any(not rules.transport_allowed(constraint.value, mode) for mode in modes):
            failed.append("forbidden_transport")
    for cuisine in sorted(required_cuisines - covered):
        failed.append(f"missing_cuisine:{cuisine}")
    for hotel, consecutive in groupby(hotels):
        nights = sum(1 for _ in consecutive)
        if hotel and db.exists(hotel) and kind_of(hotel) == "accommodation" and nights < db.get(hotel)["min_nights"]:
            failed.append(f"minimum_nights:{hotel}")
    return None if missing_cost else total


def _predicates(spec: RequestSpec | None) -> set[tuple[str, str]]:
    """Stable hard predicates, independent of A's generated IDs, provenance and constraint versions."""
    result = set()
    for c in spec.active(hard=True) if spec else []:
        values = c.value if c.type == "cuisine" else [c.value]
        result.update((c.type, json.dumps(v, sort_keys=True, ensure_ascii=False)) for v in values)
    return result


class DialogueScorer:
    """Keep the gold request separate from the tested agent. Bind references to its last *shown* plan."""

    def __init__(self, task_id: str, row: dict, db: TravelDB, official_check: OfficialCheck):
        self.row = row
        self.db = db
        self.official_check = official_check
        self.oracle = OracleConstraintManager()
        ctx = TaskContext(task_id=task_id, turn=0, meta={"task": row})
        self.spec = self.oracle.update(row["query"], None, ctx).spec
        self.shown: Plan | None = None
        self.shown_turn: int | None = None

    def score(self, result: TurnResult, text: str, ops: list[dict] | None) -> dict:
        before = _predicates(self.spec) if ops is not None else set()
        previous = self.shown
        shown_turn = self.shown_turn
        if ops is not None:
            ctx = TaskContext(task_id=result.task_id, turn=result.turn, plan=previous, meta={"revision": ops})
            self.spec = self.oracle.update(text, self.spec, ctx).spec
        if result.outcome == "success" and result.plan is not None:
            self.shown, self.shown_turn = result.plan, result.turn

        explicit_question = any(op["op"] == "ambiguous" for op in ops or [])
        needs_plan = any(op["op"] in ("lock", "exclude") and "entity_id" not in op for op in ops or [])
        carried = before & _predicates(self.spec)
        omitted = sorted(carried - _predicates(result.spec))
        score: dict[str, Any] = {
            "previous_shown_turn": shown_turn,
            "expected_clarification": explicit_question,
            "carried_gold_hard_predicates": len(carried),
            "omitted_carried_predicates_in_agent_state": omitted,
            "changed_slots": result.plan.changed_slots(previous) if result.plan is not None and previous else None,
            "gold_spec": self.spec.model_dump(mode="json"),
            "failed_checks": [],
            "unverifiable": [],
        }
        if explicit_question:
            status = "correct_clarification" if result.outcome == "clarify" and any(q.strip() for q in result.questions) else "missed_clarification"
        elif needs_plan and previous is None:
            status = "no_previous_plan"
        elif self.spec.ambiguities:
            # The scripted reference could not bind to an actual returned slot, e.g. an empty meal.
            status = "unverifiable"
            score["unverifiable"] = list(self.spec.ambiguities)
        elif result.outcome == "clarify":
            status = "unexpected_clarification"
        elif result.outcome != "success" or result.plan is None:
            status = "no_plan"
        else:
            query = self.row if ops is None else spec_to_query(self.spec, self.row.get("level", "medium"))
            try:
                off = self.official_check(query, to_official(result.plan, self.db))
            except (KeyError, ValueError, IndexError, TypeError) as exc:
                off = {"pass": False, "hard": None, "commonsense": None, "error": f"{type(exc).__name__}: {exc}"}
            score.update(official_record(off))
            if ops is None:
                # The initial outcome follows the official benchmark, including its invalid-format errors.
                status = "valid_plan" if off["pass"] else "invalid_plan"
                score["failed_checks"] = score["official_failed"]
            else:
                status = self._revision(result.plan, off, score)
        if ops is None and "official_pass" not in score:
            score.update(official_pass=False, official_failed=["no plan"])
        score.update(status=status, correct=status in ("valid_plan", "correct_clarification"))
        return score

    def _revision(self, plan: Plan, off: dict, score: dict) -> str:
        spec: RequestSpec = self.spec
        failed = score["failed_checks"]
        unknown = score["unverifiable"]
        if not off["pass"]:
            # Preserve official negative checks even when another family could not be evaluated.
            failed.extend(check for check in score["official_failed"] if check != off["error"])
            if off["error"]:
                unknown.append(off["error"])
        slots = plan.slots()
        failed.extend(f"lock:{slot}" for slot, value in spec.locks().items() if slots.get(slot) != value)
        failed.extend(f"excluded:{key}" for key in sorted(spec.excluded().intersection(plan.entity_ids())))
        cost = _audit_plan(plan, spec, self.db, failed, unknown)
        score["cost"] = cost
        if cost is not None and spec.budget() is not None and cost > spec.budget():
            failed.append("gold_budget")
        # Official rules cover the gold room, transport, house-rule and cuisine fields. Reject unsupported
        # hard predicates rather than declaring success from the expressible subset alone.
        if spec.active("preference", hard=True):
            unknown.append("unsupported hard preference")
        if failed:
            return "invalid_plan"
        return "valid_plan" if off["pass"] and not unknown else "unverifiable"


def summarize_gold(records: list[dict], repeats: int | None = None) -> dict:
    dialogues: dict[tuple[str, int], list[dict]] = defaultdict(list)
    revisions = []
    for row in records:
        dialogues[(row["task_id"], row["repeat"])].append(row)
        if row["turn"] > 0:
            revisions.append(row["gold"])
    status = Counter(g["status"] for g in revisions)
    carried = sum(g["carried_gold_hard_predicates"] for g in revisions)
    omitted = sum(len(g["omitted_carried_predicates_in_agent_state"]) for g in revisions)
    questions = [g for g in revisions if g["expected_clarification"]]
    plan_requests = [g for g in revisions if not g["expected_clarification"]]
    changes = [len(g["changed_slots"]) for g in revisions
               if g["status"] == "valid_plan" and g["changed_slots"] is not None]
    per_turn = defaultdict(list)
    for record in records:
        per_turn[record["turn"]].append(record["gold"]["correct"])
    dynamic_dialogues = [turns for turns in dialogues.values() if len(turns) > 1]

    def ratio(n, d):
        return n / d if d else None

    k = repeats or (1 + max((r["repeat"] for r in records), default=0))
    groups = defaultdict(dict)
    for record in records:
        key = (record["task_id"], record["turn"])
        if record["repeat"] in groups[key]:
            raise ValueError(f"duplicate replicate for {key}")
        groups[key][record["repeat"]] = record["gold"]["correct"]
    expected = set(range(k))
    if any(set(outcomes) != expected for outcomes in groups.values()):
        raise ValueError("incomplete gold pass^k groups")
    consistent = {key: all(outcomes.values()) for key, outcomes in groups.items()}
    turn0 = [ok for (_, t), ok in consistent.items() if t == 0]
    later = [ok for (_, t), ok in consistent.items() if t > 0]
    dynamic_ids = {task for task, t in consistent if t > 0}
    complete_all_k = sum(all(ok for (tid, _), ok in consistent.items() if tid == task) for task in dynamic_ids)
    return {
        "scorer_version": SCORER_VERSION,
        "clarification_criterion": "clarify action with a nonempty question; semantic relevance is not graded",
        "repeats": k, "pass^k_turn0": ratio(sum(turn0), len(turn0)),
        "pass^k_revisions": ratio(sum(later), len(later)),
        "pass^k_dialogues": ratio(complete_all_k, len(dynamic_ids)),
        "per_turn": {turn: {"correct": sum(outcomes), "attempted": len(outcomes)}
                     for turn, outcomes in sorted(per_turn.items())},
        "valid_revisions_with_previous_plan": len(changes),
        "mean_changed_slots_on_valid_revisions": ratio(sum(changes), len(changes)),
        "revision_correct": sum(g["correct"] for g in revisions),
        "revision_turns": len(revisions),
        "revision_correct_rate": ratio(sum(g["correct"] for g in revisions), len(revisions)),
        "revision_plan_requests": len(plan_requests),
        "revision_valid_plans": status["valid_plan"],
        "revision_plan_pass_rate": ratio(status["valid_plan"], len(plan_requests)),
        "carried_gold_hard_predicates": carried,
        "omitted_carried_predicates_in_agent_state": omitted,
        "agent_state_carryover_recall": ratio(carried - omitted, carried),
        "expected_clarifications": len(questions),
        "correct_clarifications": status["correct_clarification"],
        "status_counts": dict(sorted(status.items())),
        "complete_dialogues": sum(all(r["gold"]["correct"] for r in turns) for turns in dynamic_dialogues),
        "dialogues_with_revisions": len(dynamic_dialogues),
        "complete_dialogue_rate": ratio(sum(all(r["gold"]["correct"] for r in turns) for turns in dynamic_dialogues),
                                        len(dynamic_dialogues)),
    }
