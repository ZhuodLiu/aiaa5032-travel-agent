"""Independent outcome scoring for held-out dialogues. Never reads the runtime validation verdict."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Callable
from typing import Any

from common.db import TravelDB
from contracts.interfaces import TaskContext
from contracts.schemas import Plan, RequestSpec, TurnResult
from mocks.oracle_constraints import OracleConstraintManager
from modules.d_harness.official_format import spec_to_query, to_official

SCORER_VERSION = "gold-oracle-official-v1"
OfficialCheck = Callable[[dict, list[dict]], dict]


def official_record(off: dict[str, Any]) -> dict[str, Any]:
    return {
        "official_pass": off["pass"],
        "official_failed": sorted(
            key for part in ("commonsense", "hard") for key, value in (off[part] or {}).items() if value[0] is False
        ) + ([off["error"]] if off["error"] else []),
    }


def _cost(plan: Plan, people: int, db: TravelDB) -> tuple[int | None, list[str]]:
    """Use exact entity IDs; the official name-based scorer can give unknown transport a zero cost."""
    total = 0
    missing = [key for key in dict.fromkeys(plan.entity_ids()) if not db.exists(key)]
    if missing:
        return None, missing
    for day in plan.days:
        leg = day.transportation
        if leg:
            price = None
            if leg.mode == "flight" and leg.flight_id:
                row = db.get(leg.flight_id)
                if row and "price" in row:
                    price = db.flight_cost(row, people)
            elif leg.mode in ("taxi", "self-driving"):
                ground = db.ground(leg.origin, leg.dest)
                if ground:
                    price = db.ground_cost(ground, leg.mode, people)
            if price is None:
                missing.append(f"day{day.day}.transportation")
            else:
                total += price
        for key in (day.breakfast, day.lunch, day.dinner):
            if key:
                row = db.get(key)
                if row and "avg_cost" in row:
                    total += db.meal_cost(row, people)
                else:
                    missing.append(key)
        if day.accommodation:
            row = db.get(day.accommodation)
            if row and row.get("max_occupancy", 0) > 0:
                total += db.stay_cost(row, people)
            else:
                missing.append(day.accommodation)
    return (None if missing else total), missing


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
            status = "correct_clarification" if result.outcome == "clarify" and result.questions else "missed_clarification"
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
        cost, missing = _cost(plan, spec.trip.people_number, self.db)
        score["cost"] = cost
        unknown.extend(f"unresolved:{key}" for key in missing)
        if cost is not None and spec.budget() is not None and cost > spec.budget():
            failed.append("gold_budget")
        # Official rules cover the gold room, transport, house-rule and cuisine fields. Reject unsupported
        # hard predicates rather than declaring success from the expressible subset alone.
        if spec.active("preference", hard=True):
            unknown.append("unsupported hard preference")
        if failed:
            return "invalid_plan"
        return "valid_plan" if off["pass"] and not unknown else "unverifiable"


def summarize_gold(records: list[dict]) -> dict:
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

    return {
        "scorer_version": SCORER_VERSION,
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
