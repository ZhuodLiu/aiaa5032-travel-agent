"""B0 / B1 baselines (group proposal Table 8) as a planner implementation.

``planner:llm_direct`` runs TravelPlanner's direct planning prompt over the
fixed candidate set and parses the text plan with the official name
resolution. B0 = one generation per turn (configs/b0.yaml); B1 = the same
planner inside the feedback loop, where ``RepairScope.feedback`` carries the
validator's evidence and the whole plan is regenerated (configs/b1.yaml).

PLANNER_INSTRUCTION is copied verbatim from TravelPlanner
(agents/prompts.py, MIT licence, (c) OSU NLP Group).
"""

from __future__ import annotations

import time
from typing import Any

from common.db import TravelDB
from common.llm import LLMClient
from contracts.registry import register
from contracts.schemas import CandidateSet, Capabilities, Plan, RepairScope, RequestSpec, SolveResult
from modules.d_harness.official_format import to_official
from modules.d_harness.official_parser import PlanParser, parse_text_plan

PLANNER_INSTRUCTION = """You are a proficient planner. Based on the provided information and query, please give me a detailed plan, including specifics such as flight numbers (e.g., F0123456), restaurant names, and accommodation names. Note that all the information in your plan should be derived from the provided data. You must adhere to the format given in the example. Additionally, all details should align with commonsense. The symbol '-' indicates that information is unnecessary. For example, in the provided sample, you do not need to plan after returning to the departure city. When you travel to two cities in one day, you should note it in the 'Current City' section as in the example (i.e., from A to B).

***** Example *****
Query: Could you create a travel plan for 7 people from Ithaca to Charlotte spanning 3 days, from March 8th to March 14th, 2022, with a budget of $30,200?
Travel Plan:
Day 1:
Current City: from Ithaca to Charlotte
Transportation: Flight Number: F3633413, from Ithaca to Charlotte, Departure Time: 05:38, Arrival Time: 07:46
Breakfast: Nagaland's Kitchen, Charlotte
Attraction: The Charlotte Museum of History, Charlotte
Lunch: Cafe Maple Street, Charlotte
Dinner: Bombay Vada Pav, Charlotte
Accommodation: Affordable Spacious Refurbished Room in Bushwick!, Charlotte

Day 2:
Current City: Charlotte
Transportation: -
Breakfast: Olive Tree Cafe, Charlotte
Attraction: The Mint Museum, Charlotte;Romare Bearden Park, Charlotte.
Lunch: Birbal Ji Dhaba, Charlotte
Dinner: Pind Balluchi, Charlotte
Accommodation: Affordable Spacious Refurbished Room in Bushwick!, Charlotte

Day 3:
Current City: from Charlotte to Ithaca
Transportation: Flight Number: F3786167, from Charlotte to Ithaca, Departure Time: 21:42, Arrival Time: 23:26
Breakfast: Subway, Charlotte
Attraction: Books Monument, Charlotte.
Lunch: Olive Tree Cafe, Charlotte
Dinner: Kylin Skybar, Charlotte
Accommodation: -

***** Example Ends *****

Given information: {text}
Query: {query}
Travel Plan:"""


def render_reference(db: TravelDB, spec: RequestSpec, candidates: CandidateSet) -> str:
    """Candidate pools as TravelPlanner-style reference information."""
    t = spec.trip
    parts = []
    for key, pool in candidates.pools.items():
        rows = [r for i in pool.ids if (r := db.get(i))]
        kind = pool.kind
        if kind == "flight":
            body = "\n".join(f"Flight Number: {r['id']}, from {r['origin']} to {r['dest']}, Departure Time: "
                             f"{r['dep_time']}, Arrival Time: {r['arr_time']}, Price: {r['price']}, Date: {r['date']}"
                             for r in rows) or "No flights available."
        elif kind == "restaurant":
            body = "\n".join(f"{r['name']}, {r['city']}; Cuisines: {r['cuisines']}; Average Cost: {r['avg_cost']}; "
                             f"Rating: {r['rating']}" for r in rows)
        elif kind == "attraction":
            body = "\n".join(f"{r['name']}, {r['city']}" for r in rows)
        else:
            body = "\n".join(f"{r['name']}, {r['city']}; Room type: {r['room_type']}; Price: {r['price']}; Minimum "
                             f"nights: {r['min_nights']}; Maximum occupancy: {r['max_occupancy']}; House rules: "
                             f"{r['house_rules']}" for r in rows)
        parts.append(f"[{key}]\n{body}")
    for o, d in ((t.org, t.dest), (t.dest, t.org)):
        leg = db.ground(o, d)
        if leg and leg.feasible:
            parts.append(f"[ground {o} -> {d}]\nSelf-driving, from {o} to {d}, duration: {leg.duration}, distance: "
                         f"{leg.distance_km:g} km, cost: {TravelDB.ground_cost(leg, 'self-driving', 1)}\n"
                         f"Taxi, from {o} to {d}, duration: {leg.duration}, distance: {leg.distance_km:g} km, cost: "
                         f"{TravelDB.ground_cost(leg, 'taxi', 1)}")
    return "\n\n".join(parts)


def render_query(db: TravelDB, spec: RequestSpec) -> str:
    """The original request, plus every later change as explicit updated requirements."""
    t = spec.trip
    first = next((c.source for c in spec.constraints if c.turn == 0 and c.source), "")
    base = first or (f"Please plan a {t.days}-day trip for {t.people_number} people from {t.org} to {t.dest}, "
                     f"{t.dates[0]} to {t.dates[-1]}.")
    if spec.turn == 0:
        return base
    updates = []
    if (budget := spec.budget()) is not None:
        updates.append(f"the total budget is now ${budget}")
    for c in spec.active():
        if c.turn == 0 or c.type == "budget":
            continue
        if c.type == "lock":
            v = c.value["value"]
            name = db.official_string(v) if isinstance(v, str) else v
            updates.append(f"keep {c.value['slot']} as {name}")
        elif c.type == "exclude_entity":
            updates.append(f"do not use {db.official_string(c.value) or c.value}")
        else:
            updates.append(f"{c.type.replace('_', ' ')}: {c.value}")
    withdrawn = [c.type for c in spec.constraints if c.status == "withdrawn" and c.type not in ("lock",)]
    if withdrawn:
        updates.append(f"these requirements no longer apply: {', '.join(withdrawn)}")
    return base + "\nUpdated requirements (they override the original request): " + "; ".join(updates) + "."


def render_text_plan(db: TravelDB, plan: Plan) -> str:
    keys = [("current_city", "Current City"), ("transportation", "Transportation"), ("breakfast", "Breakfast"),
            ("attraction", "Attraction"), ("lunch", "Lunch"), ("dinner", "Dinner"), ("accommodation", "Accommodation")]
    return "\n\n".join(f"Day {u['days']}:\n" + "\n".join(f"{label}: {u[k]}" for k, label in keys)
                       for u in to_official(plan, db))


@register("planner", "llm_direct")
class LLMDirectPlanner:
    capabilities = Capabilities(name="llm_direct", uses_llm=True)

    def __init__(self, db: TravelDB, llm: LLMClient, max_tokens: int = 2048, **_: Any):
        self.db, self.llm, self.max_tokens = db, llm, max_tokens
        self.parser = PlanParser(db, lenient=True)  # stands in for TravelPlanner's GPT-4 post-processing

    def solve(self, spec: RequestSpec, candidates: CandidateSet, prev_plan: Plan | None, scope: RepairScope,
              time_limit_s: float) -> SolveResult:
        t0 = time.time()
        prompt = PLANNER_INSTRUCTION.format(text=render_reference(self.db, spec, candidates),
                                            query=render_query(self.db, spec))
        if scope.feedback and prev_plan is not None:  # B1: regenerate with the validator's evidence
            prompt += ("\n\n(Your previous plan was:\n" + render_text_plan(self.db, prev_plan) + "\n\nIt was rejected "
                       "for these reasons:\n" + "\n".join(f"- {x}" for x in scope.feedback) +
                       "\nWrite a corrected, complete plan in the same format.)\nTravel Plan:")
        resp = self.llm.chat([{"role": "user", "content": prompt}], max_tokens=self.max_tokens, tag="planner")
        days = parse_text_plan(resp.text)
        ms = int((time.time() - t0) * 1000)
        extras = {"tokens": resp.prompt_tokens + resp.completion_tokens}
        if not days:
            return SolveResult(task_id=spec.task_id, status="error", scope=scope, solver_time_ms=ms,
                               message="no 'Day N:' plan found in the model output", extras=extras)
        version = prev_plan.plan_version + 1 if prev_plan else 1
        parsed = self.parser.parse(days, task_id=spec.task_id, n_days=spec.trip.days, plan_version=version)
        return SolveResult(task_id=spec.task_id, status="feasible", plan=parsed.plan, scope=scope,
                           changed_slots=parsed.plan.changed_slots(prev_plan), solver_time_ms=ms,
                           message=f"{len(parsed.issues)} parse issue(s)",
                           extras={**extras, "parse_issues": parsed.issues})
