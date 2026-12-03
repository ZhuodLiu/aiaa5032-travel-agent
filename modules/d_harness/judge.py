"""LLM-judge validator (module D): the learned baseline for RQ-D1.

The judge receives the same evidence the programmatic validator reads: the
active hard constraints, the plan, and every database record the plan refers
to (or "NOT FOUND"). It is told the same rules, numbered so its violations can
be mapped back to validator checks. Totals are not precomputed: computing the
cost is part of the judgement being measured.
"""

from __future__ import annotations

import json
from typing import Any

from common.db import TravelDB, kind_of
from common.llm import LLMClient
from contracts.registry import register
from contracts.schemas import CheckResult, Plan, RequestSpec, ValidationReport

RULES = [
    "Route: day 1 departs from the origin, the last day returns to the origin, and cities are visited "
    "in one contiguous stay each (a three-day trip visits exactly the requested destination city).",
    "Completeness: every travel day ('from A to B') has transportation; every full day has breakfast, lunch, "
    "dinner and at least one attraction; every day except the last has accommodation.",
    "Every referenced entity exists in the records below and lies in a city of that day; accommodation "
    "lies in the city where the day ends; transportation matches the day's route.",
    "No restaurant and no attraction is used twice in the trip.",
    "Each continuous stay at one accommodation lasts at least its minimum nights.",
    "Self-driving is never combined with flights or taxis.",
    "Each flight's date is the date of the day it is used on.",
    "Total cost is within the budget. Flights: price x people. Self-driving: int(distance_km x 0.05) per car, "
    "cars = ceil(people / 5). Taxi: int(distance_km) per taxi, taxis = ceil(people / 4). Meals: average cost "
    "x people. Accommodation: price per night x ceil(people / max occupancy) rooms, for every night.",
    "Room type, house rules, required cuisines and transport restrictions in the requirements hold "
    "(cuisines count only for meals outside the origin city).",
    "Locked slots keep exactly their locked value; excluded entities do not appear anywhere.",
]
# validator check -> judge rule number (1-based), for per-fault-type analysis
JUDGE_RULE_OF_CHECK = {
    "route": 1, "ext_destination": 1, "days": 2, "complete": 2, "entity_exists": 3, "entity_city": 3,
    "transport_route": 3, "unique_restaurants": 4, "unique_attractions": 4, "min_nights": 5,
    "transport_conflict": 6, "ext_flight_date": 7, "budget": 8, "room_type": 9, "house_rule": 9,
    "cuisine": 9, "transportation": 9, "lock": 10, "exclude": 10,
}

SYSTEM = ("You are a meticulous auditor of travel plans. Check every rule against the plan and the database "
          "records. Report a violation only when specific records or values show it; never report a rule merely "
          "because it exists. If every rule holds, the verdict is pass with an empty violation list. If a "
          "requirement cannot be checked from the evidence, the verdict is insufficient_info. Reply with one JSON "
          "object only.")
REPLY_FORMAT = ('Reply as JSON: {"verdict": "pass" | "violation" | "insufficient_info", "violations": '
                '[{"slot": "<slot id, e.g. dayN.lunch, or plan>", "rule": <rule number>, '
                '"evidence": "<record ids and values that show it>", "reason": "<short>"}]}. '
                'Use "violations": [] when the verdict is pass.')


def describe_constraint(c: Any) -> str:
    v = c.value
    if c.type == "budget":
        text = f"total trip cost <= ${v} for the whole group"
    elif c.type == "room_type":
        text = f"room type: {v}"
    elif c.type == "house_rule":
        text = f"the accommodation must allow {v}"
    elif c.type == "cuisine":
        text = f"meals must cover these cuisines: {', '.join(v)}"
    elif c.type == "transportation":
        text = f"transport restriction: {v}"
    elif c.type == "lock" and isinstance(v, dict):
        text = f"slot {v['slot']} must stay {json.dumps(v['value'])}"
    elif c.type == "exclude_entity":
        text = f"entity {v} must not appear"
    else:
        text = f"{c.type}: {json.dumps(v)}"
    return f"[{c.id}] {text}"


def describe_record(db: TravelDB, entity_id: str) -> str:
    try:
        row = db.get(entity_id)
    except ValueError:
        row = None
    if row is None:
        return f"[{entity_id}] NOT FOUND in the database"
    kind = kind_of(entity_id)
    if kind == "flight":
        return (f"[{entity_id}] flight {row['origin']} -> {row['dest']} on {row['date']}, departs {row['dep_time']}, "
                f"arrives {row['arr_time']}, ${row['price']} per person")
    if kind == "restaurant":
        return (f"[{entity_id}] restaurant '{row['name']}' in {row['city']}; cuisines: {row['cuisines']}; "
                f"average cost ${row['avg_cost']} per person")
    if kind == "attraction":
        return f"[{entity_id}] attraction '{row['name']}' in {row['city']}"
    return (f"[{entity_id}] accommodation '{row['name']}' in {row['city']}; {row['room_type']}; ${row['price']} per "
            f"night; max occupancy {row['max_occupancy']}; minimum nights {row['min_nights']}; house rules: "
            f"{row['house_rules']}")


def render_plan(plan: Plan) -> str:
    lines = []
    for d in plan.days:
        t = d.transportation
        tr = "-" if t is None else f"{t.mode} {t.origin} -> {t.dest}" + (f" [{t.flight_id}]" if t.flight_id else "")
        meals = ", ".join(f"{m}: {getattr(d, m) and f'[{getattr(d, m)}]' or '-'}" for m in ("breakfast", "lunch", "dinner"))
        attr = ", ".join(f"[{a}]" for a in d.attractions) or "-"
        acc = f"[{d.accommodation}]" if d.accommodation else "-"
        lines.append(f"Day {d.day} ({d.current_city}): transportation: {tr}; {meals}; attractions: {attr}; "
                     f"accommodation: {acc}")
    return "\n".join(lines)


def render_prompt(db: TravelDB, spec: RequestSpec, plan: Plan) -> str:
    t = spec.trip
    cons = "\n".join(describe_constraint(c) for c in spec.active(hard=True)) or "(none)"
    ids = list(dict.fromkeys(plan.entity_ids()))
    records = [describe_record(db, i) for i in ids]
    legs = {(d.transportation.origin, d.transportation.dest) for d in plan.days
            if d.transportation and d.transportation.mode in ("self-driving", "taxi")}
    for o, dst in sorted(legs):
        leg = db.ground(o, dst)
        records.append(f"ground route {o} -> {dst}: " + (f"{leg.distance_km:g} km, {leg.duration}"
                                                        if leg and leg.feasible else "no usable distance data"))
    rules = "\n".join(f"{i}. {r}" for i, r in enumerate(RULES, 1))
    return (f"## Request\nFrom {t.org} to {t.dest}, {t.days} days ({', '.join(t.dates)}), {t.people_number} "
            f"people, visiting {t.visiting_city_number} city(ies).\nRequirements:\n{cons}\n\n## Rules\n{rules}\n\n"
            f"## Plan\n{render_plan(plan)}\n\n## Database records\n" + "\n".join(records) + "\n\n" + REPLY_FORMAT)


@register("validator", "llm_judge")
class LLMJudgeValidator:
    """``thinking=True`` lets a hybrid-reasoning model (Qwen3) reason before
    answering: slower and costlier, but the fairer "strong judge" baseline."""

    def __init__(self, db: TravelDB, llm: LLMClient, thinking: bool = False, max_tokens: int | None = None,
                 **_: Any):
        self.db, self.llm, self.thinking = db, llm, thinking
        self.max_tokens = max_tokens or (8192 if thinking else 1200)

    def validate(self, spec: RequestSpec, plan: Plan, prev_plan: Plan | None = None) -> ValidationReport:
        prompt = render_prompt(self.db, spec, plan)
        mode = {"chat_template_kwargs": {"enable_thinking": self.thinking}}
        resp = self.llm.chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
                             json_mode=not self.thinking, max_tokens=self.max_tokens, tag="judge", extra_body=mode)
        extras: dict[str, Any] = {"tokens": resp.prompt_tokens + resp.completion_tokens, "raw": resp.text[:2000]}
        try:
            out = resp.json()
            verdict = str(out.get("verdict", "")).strip()
            violations = out.get("violations") or []
            if verdict not in ("pass", "violation", "insufficient_info") or not isinstance(violations, list):
                raise ValueError(f"unexpected reply shape: {verdict!r}")
        except Exception as e:
            return ValidationReport(task_id=spec.task_id, plan_version=plan.plan_version, verdict="insufficient_info",
                                    checks=[CheckResult(check="judge_parse_error", status="unknown", message=str(e))],
                                    extras=extras)
        checks = []
        for v in violations:
            v = v if isinstance(v, dict) else {"reason": str(v)}
            msg = "; ".join(str(v[k]) for k in ("reason", "evidence") if v.get(k))
            checks.append(CheckResult(check=f"judge_rule_{str(v.get('rule', '?')).strip()}", status="fail",
                                      slot=v.get("slot") or None, message=msg[:400]))
        if verdict == "violation" and not checks:
            checks.append(CheckResult(check="judge_rule_?", status="fail", message="violation without details"))
        if verdict == "pass":
            checks.append(CheckResult(check="judge", status="pass"))
        if verdict == "insufficient_info":
            checks.append(CheckResult(check="judge", status="unknown", message="judge cannot verify the plan"))
        final = "violation" if verdict == "pass" and any(c.status == "fail" for c in checks) else verdict
        return ValidationReport(task_id=spec.task_id, plan_version=plan.plan_version, verdict=final, checks=checks,
                                violated_slots=sorted({c.slot for c in checks if c.status == "fail" and c.slot}),
                                extras=extras)


@register("validator", "llm_judge_thinking")
class LLMJudgeThinkingValidator(LLMJudgeValidator):
    """The same judge with Qwen3's reasoning enabled."""

    def __init__(self, db: TravelDB, llm: LLMClient, **kw: Any):
        super().__init__(db, llm, thinking=True, **kw)
