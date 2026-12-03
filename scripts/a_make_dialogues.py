"""Build module A's multi-turn evaluation set (proposal A §4.1).

One dialogue per three-day base task: the TravelPlanner request plus two
revision turns, so 20 dev / 40 eval dialogues that inherit the frozen task
splits (all variants of a base task stay in its split).

Each revision turn stores
* ``text``: the user's words (paraphrase chosen by a seeded RNG),
* ``ops``: the gold update in the oracle's op vocabulary
  (``mocks/oracle_constraints.py``), so the file doubles as a harness
  scenario file (``run_experiment.py --scenarios``),
* ``category``: revision type, for per-type error analysis,
* ``plan``: the itinerary the user is looking at when they speak, so
  references such as "keep the hotel" resolve to entity ids.

Gold states are produced by replaying the ops through the oracle, i.e. by
code independent of module A's update layer, and stored in compact form
(``gold``) for inspection and label cross-checking (proposal A §4.1: a
teammate cross-checks labels before the set is frozen).

Itineraries are synthetic (stable fake entity ids): module A only needs slot
values to resolve references, and this keeps the set free of the 600 MB DB.

    python scripts/a_make_dialogues.py        # needs data/travelplanner/validation.jsonl
"""

from __future__ import annotations

import ast
import hashlib
import json
import random
from collections import Counter
from pathlib import Path
from typing import Any

from contracts.interfaces import TaskContext
from contracts.schemas import DayPlan, Plan, RequestSpec, Transport
from mocks.oracle_constraints import OracleConstraintManager

ROOT = Path(__file__).resolve().parents[1]
VAL = ROOT / "data" / "travelplanner" / "validation.jsonl"
OUT = ROOT / "data" / "a_dialogues"
SEED = 5032
TASK_FIELDS = ("org", "dest", "days", "visiting_city_number", "date", "people_number", "local_constraint", "budget",
               "query", "level")

HOUSE_RULE_TEXT = {
    "pets": ["We will bring our dog, so the accommodation must allow pets.",
             "Please make sure the place we stay is pet-friendly."],
    "smoking": ["We also need an accommodation where smoking is allowed.",
                "One of us smokes, so please pick a place that allows smoking."],
    "visitors": ["Please make sure the accommodation allows visitors.",
                 "Friends may drop by, so the accommodation has to allow visitors."],
    "parties": ["We want to host a small get-together, so the accommodation must allow parties."],
    "children under 10": ["We are bringing kids under 10, so the accommodation must allow children under 10."],
}
WITHDRAW_TEXT = {
    "house_rule": ["We no longer need the accommodation to allow {v}.", "The {v} requirement doesn't matter anymore."],
    "room_type": ["The room type doesn't matter anymore.", "We no longer care about the room type."],
    "transportation": {"no flight": ["Flying is fine now.", "We are okay with flights now."],
                       "no self-driving": ["We are fine with driving ourselves now.",
                                           "Self-driving is okay with us now."]},
    "cuisine": ["We don't care about the cuisine anymore.", "Forget the cuisine requirement."],
}


def _rng_for(task_id: str) -> random.Random:
    return random.Random(f"{SEED}:{task_id}")


def _lit(v: Any) -> Any:
    return ast.literal_eval(v) if isinstance(v, str) else v


# --------------------------------------------------------------------------- synthetic itineraries
def _ids(task_id: str) -> dict[str, int]:
    h = int(hashlib.sha1(task_id.encode()).hexdigest(), 16)
    return {"r": 1000 + h % 7000, "a": 100 + h % 4000, "h": 10 + h % 4900, "f": 1000000 + h % 3000000}


def initial_plan(task_id: str, spec: RequestSpec) -> Plan:
    t, base = spec.trip, _ids(task_id)
    banned = {c.value for c in spec.active("transportation")}
    hotel = f"accommodation_{base['h']}"
    r = iter(f"restaurant_{base['r'] + i}" for i in range(20))
    a = iter(f"attraction_{base['a'] + i}" for i in range(10))

    def leg(day: int, org: str, dest: str) -> Transport:
        if "no flight" not in banned:
            return Transport(mode="flight", origin=org, dest=dest, flight_id=f"F{base['f'] + day:07d}")
        if "no self-driving" not in banned:
            return Transport(mode="self-driving", origin=org, dest=dest)
        return Transport(mode="taxi", origin=org, dest=dest)

    n = t.days
    days = [DayPlan(day=1, current_city=f"from {t.org} to {t.dest}", transportation=leg(1, t.org, t.dest),
                    dinner=next(r), attractions=[next(a)], accommodation=hotel)]
    for d in range(2, n):
        days.append(DayPlan(day=d, current_city=t.dest, breakfast=next(r), lunch=next(r), dinner=next(r),
                            attractions=[next(a), next(a)], accommodation=hotel))
    days.append(DayPlan(day=n, current_city=f"from {t.dest} to {t.org}", transportation=leg(n, t.dest, t.org),
                        breakfast=next(r), lunch=next(r)))
    return Plan(task_id=task_id, plan_version=1, days=days)


def next_plan(plan: Plan, spec: RequestSpec, salt: int) -> Plan:
    """The plan after a revision: excluded entities are replaced; if the
    budget changed and the hotel is not locked, the hotel changes too."""
    p = plan.model_copy(deep=True)
    p.plan_version += 1
    excluded = spec.excluded()
    locked = set(spec.locks())
    budget_changed = any(c.type == "budget" and c.turn == spec.turn for c in spec.active())
    counter = iter(range(1, 100))

    def fresh(old: str) -> str:
        kind, _, num = old.rpartition("_")
        return f"{kind}_{int(num) + 9000 + 37 * salt + next(counter)}"

    new_hotel = None
    for d in p.days:
        for f in ("breakfast", "lunch", "dinner"):
            v = getattr(d, f)
            if v in excluded:
                setattr(d, f, fresh(v))
        d.attractions = [fresh(x) if x in excluded else x for x in d.attractions]
        if d.accommodation:
            slot = f"day{d.day}.accommodation"
            hotel_out = d.accommodation in excluded or (budget_changed and slot not in locked)
            if hotel_out and slot not in locked:
                new_hotel = new_hotel or fresh(d.accommodation)
                d.accommodation = new_hotel
    return p


# --------------------------------------------------------------------------- revision templates
def _pick(rng: random.Random, xs: list[str]) -> str:
    return xs[rng.randrange(len(xs))]


def t_budget_scale(rng, spec, plan) -> tuple[str, list, str]:
    p = rng.choice([10, 15, 20, 25, 30])
    text = _pick(rng, [f"Please cut the budget by {p}%.", f"Can we reduce our budget by {p} percent?",
                       f"Let's lower the total budget by {p}%."])
    return text, [{"op": "scale_budget", "factor": round(1 - p / 100, 2)}], "budget_scale"


def t_budget_set(rng, spec, plan):
    new = max(100, int(round(spec.budget() * rng.choice([0.8, 0.85, 0.9]) / 100.0)) * 100)
    text = _pick(rng, [f"Our budget is now ${new:,}.", f"Please set the total budget to ${new:,}.",
                       f"Change the budget to ${new:,}, please."])
    return text, [{"op": "set_budget", "value": new}], "budget_set"


def t_budget_adjust(rng, spec, plan):
    d = rng.choice([100, 200, 300])
    if rng.random() < 0.7:
        text = _pick(rng, [f"Please reduce the budget by ${d}.", f"Can you lower our budget by ${d}?"])
        return text, [{"op": "set_budget", "value": spec.budget() - d}], "budget_adjust"
    text = _pick(rng, [f"We can add another ${d} to the budget.", f"Please increase the budget by ${d}."])
    return text, [{"op": "set_budget", "value": spec.budget() + d}], "budget_adjust"


def t_compound_scale_lock(rng, spec, plan):
    p = rng.choice([10, 20, 25])
    text = _pick(rng, [f"Please cut the budget by {p}%, but keep the hotel.",
                       f"Reduce the budget by {p}% and keep this hotel.",
                       f"Lower the budget by {p} percent but keep the same accommodation."])
    return text, [{"op": "scale_budget", "factor": round(1 - p / 100, 2)},
                  {"op": "lock", "field": "accommodation"}], "compound_budget_lock"


def t_lock_hotel(rng, spec, plan):
    text = _pick(rng, ["Keep the hotel.", "We like the hotel, please keep it.",
                       "Please don't change the accommodation."])
    return text, [{"op": "lock", "field": "accommodation"}], "lock"


def t_lock_flights_or_meal(rng, spec, plan):
    if plan.day(1).transportation and plan.day(1).transportation.mode == "flight":
        text = _pick(rng, ["Keep the flights as they are.", "Please keep both flights."])
        return text, [{"op": "lock", "field": "transportation"}], "lock"
    return t_lock_meal(rng, spec, plan)


def t_lock_meal(rng, spec, plan):
    text = _pick(rng, ["Keep the dinner on day 2.", "We loved the dinner on day 2, please keep it."])
    return text, [{"op": "lock", "slot": "day2.dinner"}], "lock"


def t_unlock_hotel(rng, spec, plan):
    if not any(c.value["slot"].endswith(".accommodation") for c in spec.active("lock")):
        return t_exclude_meal(rng, spec, plan)
    text = _pick(rng, ["Remove the hotel lock; all other requirements stay.",
                       "You no longer need to keep the hotel.", "Feel free to change the hotel now."])
    return text, [{"op": "unlock", "field": "accommodation"}], "unlock"


def t_conflict_replace_hotel(rng, spec, plan):
    if not any(c.value["slot"].endswith(".accommodation") for c in spec.active("lock")):
        return t_exclude_hotel(rng, spec, plan)
    text = _pick(rng, ["Actually, please replace the hotel.", "Can you find a different hotel?"])
    return text, [{"op": "ambiguous", "question": "The hotel is locked; release the lock and replace it?"}], \
        "conflict"


def t_exclude_meal(rng, spec, plan):
    slot = rng.choice(["day2.lunch", "day1.dinner", "day2.breakfast"])
    day, meal = slot.split(".")
    n = day.removeprefix("day")
    text = _pick(rng, [f"I don't like the {meal} on day {n}, please replace it.",
                       f"Please swap the {meal} on day {n} for something else."])
    return text, [{"op": "exclude", "slot": slot}], "exclude"


def t_exclude_hotel(rng, spec, plan):
    text = _pick(rng, ["Please find a different hotel.", "I don't like the hotel, please replace it."])
    return text, [{"op": "exclude", "field": "accommodation"}], "exclude"


def t_exclude_attraction(rng, spec, plan):
    text = _pick(rng, ["Replace the attractions on day 2.", "I don't like the attractions on day 2, swap them."])
    return text, [{"op": "exclude", "slot": "day2.attractions"}], "exclude"


def t_add_constraint(rng, spec, plan):
    options = []
    if not spec.active("house_rule"):
        options += [("house_rule", v) for v in ("pets", "smoking", "visitors")]
    if not spec.active("room_type"):
        options += [("room_type", "entire room"), ("room_type", "private room")]
    if not spec.active("transportation"):
        options += [("transportation", "no self-driving")]
    if not options:
        return t_add_cuisine(rng, spec, plan)
    type_, v = rng.choice(options)
    if type_ == "house_rule":
        text = _pick(rng, HOUSE_RULE_TEXT[v])
    elif type_ == "room_type":
        text = {"entire room": _pick(rng, ["We would like an entire home for ourselves.",
                                           "Please book entire rooms only."]),
                "private room": _pick(rng, ["We need private rooms.", "Private rooms only, please."])}[v]
    else:
        text = _pick(rng, ["We don't want to drive ourselves.", "Please avoid self-driving."])
    return text, [{"op": "add", "type": type_, "value": v}], "add_constraint"


def t_add_cuisine(rng, spec, plan):
    have = [x for c in spec.active("cuisine") for x in c.value]
    new = rng.choice([c for c in ("Italian", "Mexican", "Chinese", "French", "Indian") if c not in have])
    text = _pick(rng, [f"We'd also like to try {new} food.", f"Please include some {new} restaurants as well."])
    return text, [{"op": "add", "type": "cuisine", "value": [*have, new]}], "add_constraint"


def t_withdraw(rng, spec, plan):
    cands = [c for c in spec.active() if c.type in ("house_rule", "room_type", "transportation", "cuisine")
             and c.turn == 0]
    if not cands:
        return t_add_constraint(rng, spec, plan)
    c = rng.choice(cands)
    if c.type == "transportation":
        text = _pick(rng, WITHDRAW_TEXT["transportation"][c.value])
    else:
        text = _pick(rng, WITHDRAW_TEXT[c.type]).format(v=c.value)
    return text, [{"op": "withdraw", "type": c.type}], "withdraw"


def t_vague_budget(rng, spec, plan):
    text = _pick(rng, ["Could you make it a bit cheaper?", "Hmm, can the trip be a little less expensive?"])
    return text, [{"op": "ambiguous", "question": "How much should the budget be reduced?"}], "ambiguous"


def t_answer_scale(rng, spec, plan):
    p = rng.choice([10, 15])
    text = _pick(rng, [f"Let's cut the budget by {p}%.", f"Reduce it by {p} percent."])
    return text, [{"op": "scale_budget", "factor": round(1 - p / 100, 2)}], "budget_scale"


def t_unsupported(rng, spec, plan):
    text = _pick(rng, ["We'd like a hotel with a pool.", "Please only choose vegetarian restaurants.",
                       "Make sure the hotel has free parking."])
    return text, [{"op": "ambiguous", "question": "This requirement cannot be checked against the database."}], \
        "unsupported"


def t_unresolved(rng, spec, plan):
    text = _pick(rng, ["Keep that one.", "Please keep it."])
    return text, [{"op": "ambiguous", "question": "Which part of the itinerary should be kept?"}], "ambiguous"


def t_noop(rng, spec, plan):
    text = _pick(rng, ["Looks good, everything else stays the same.", "Great, thanks. Keep everything else as is."])
    return text, [], "noop"


SCRIPTS = [
    (t_compound_scale_lock, t_exclude_meal),
    (t_compound_scale_lock, t_unlock_hotel),
    (t_lock_hotel, t_conflict_replace_hotel),
    (t_vague_budget, t_answer_scale),
    (t_exclude_meal, t_budget_set),
    (t_add_constraint, t_withdraw),
    (t_budget_adjust, t_lock_flights_or_meal),
    (t_unsupported, t_budget_scale),
    (t_add_cuisine, t_exclude_attraction),
    (t_withdraw, t_lock_meal),
    (t_exclude_hotel, t_noop),
    (t_unresolved, t_lock_hotel),
]


# --------------------------------------------------------------------------- gold
def compact(spec: RequestSpec) -> dict[str, Any]:
    return {"trip": spec.trip.model_dump(),
            "constraints": [{"type": c.type, "value": c.value, "hard": c.hard} for c in spec.active()],
            "clarify": bool(spec.ambiguities)}


def build_dialogue(task_id: str, row: dict[str, Any], script_idx: int) -> dict[str, Any]:
    rng = _rng_for(task_id)
    oracle = OracleConstraintManager()
    task = {k: row[k] for k in TASK_FIELDS}
    upd = oracle.update(row["query"], None, TaskContext(task_id=task_id, turn=0, meta={"task": task}))
    spec = upd.spec
    turns: list[dict[str, Any]] = [{"text": row["query"], "category": "initial", "gold": compact(spec)}]
    plan = initial_plan(task_id, spec)
    shown = plan
    for t, make in enumerate(SCRIPTS[script_idx], start=1):
        text, ops, category = make(rng, spec, shown)
        ctx = TaskContext(task_id=task_id, turn=t, plan=shown, meta={"revision": ops})
        new = oracle.update(text, spec, ctx).spec
        turns.append({"text": text, "ops": ops, "category": category, "plan": shown.model_dump(mode="json"),
                      "gold": compact(new)})
        if not new.ambiguities:
            shown = next_plan(shown, new, salt=t)
            spec = new
        else:  # a clarification leaves the state and the plan unchanged
            spec = new.model_copy(update={"ambiguities": []})
    return {"task_id": task_id, "level": row["level"], "script": script_idx, "task": task, "turns": turns}


def main() -> None:
    rows = [json.loads(line) for line in VAL.open(encoding="utf-8")]
    OUT.mkdir(parents=True, exist_ok=True)
    for split in ("dev", "eval"):
        tasks = json.loads((ROOT / "data" / "splits" / f"three_day_{split}.json").read_text(encoding="utf-8"))
        order = list(range(len(tasks)))
        random.Random(f"{SEED}:{split}").shuffle(order)
        dialogues = [build_dialogue(tasks[i]["task_id"], rows[tasks[i]["index"]], k % len(SCRIPTS))
                     for k, i in enumerate(order)]
        dialogues.sort(key=lambda d: d["task_id"])
        path = OUT / f"{split}.json"
        path.write_text(json.dumps(dialogues, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        cats = Counter(t["category"] for d in dialogues for t in d["turns"][1:])
        print(f"{path.relative_to(ROOT)}: {len(dialogues)} dialogues, revision turns by category {dict(cats)}")
    # scenario view for the harness: {task_id: [{text, ops}, ...]}
    for split in ("dev", "eval"):
        dialogues = json.loads((OUT / f"{split}.json").read_text(encoding="utf-8"))
        scen = {d["task_id"]: [{"text": t["text"], "ops": t["ops"]} for t in d["turns"][1:]] for d in dialogues}
        (OUT / f"{split}_scenarios.json").write_text(json.dumps(scen, indent=1, ensure_ascii=False) + "\n",
                                                     encoding="utf-8")


if __name__ == "__main__":
    main()
