"""Module A: op validation, the deterministic update layer, the three
managers (LLM ones with a scripted client), harness integration, metrics and
the dialogue set. No database or network needed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from common.llm import ScriptedLLMClient
from contracts.interfaces import ConstraintManager, TaskContext
from contracts.registry import available, build
from contracts.schemas import Constraint, Plan, RequestSpec, TripFrame
from modules.a_constraints import vocab
from modules.a_constraints.evaluation import compact, paired_bootstrap, state_tuples, summarize, turn_metrics
from modules.a_constraints.managers import (
    FALLBACK_QUESTION,
    FullHistoryConstraintManager,
    IncrementalConstraintManager,
    RuleConstraintManager,
)
from modules.a_constraints.ops import normalize_op, normalize_ops
from modules.a_constraints.rule_parser import RuleParser
from modules.a_constraints.update import apply_ops

ROOT = Path(__file__).resolve().parents[1]
QUERY = ("Could you construct a 3-day journey for two people from Chicago to Albany that takes place from March "
         "22nd to March 24th, 2022? Our budget is $1,000. We will not be self-driving during this trip.")


def ctx(turn: int = 1, plan: Plan | None = None, history: list | None = None, meta: dict | None = None) -> TaskContext:
    return TaskContext(task_id="t", turn=turn, plan=plan, history=history or [], meta=meta or {})


def apply(prev, raw_ops, msg="", plan=None, turn=1, require_source=False):
    ops, errors = normalize_ops(raw_ops, prev.trip.days if prev else None)
    assert not errors, errors
    return apply_ops(prev, ops, message=msg, ctx=ctx(turn, plan), require_source=require_source)


@pytest.fixture
def base(spec) -> RequestSpec:
    s = spec.model_copy(deep=True)
    s.constraints.append(Constraint(id="c2", type="transportation", value="no flight"))
    return s


# --------------------------------------------------------------------------- vocabulary and ops
def test_vocab_normalisation():
    assert vocab.house_rule("Pets") == "pets" and vocab.house_rule("kids") == "children under 10"
    assert vocab.room_type("non-shared") == "not shared room" and vocab.room_type("entire home/apt") == "entire room"
    assert vocab.transport("no flights") == "no flight"
    assert vocab.cuisines(["chinese", "Chinese", "fast food"]) == ["Chinese", "Fast Food"]
    assert vocab.cuisines(["Klingon"]) is None
    assert vocab.normalize_value("budget", "$1,250") == 1250 and vocab.normalize_value("budget", -5) is None


@pytest.mark.parametrize("op, error", [
    ({"op": "teleport"}, "unknown op"),
    ({"op": "scale_budget", "factor": 20}, "out of range"),
    ({"op": "set_budget", "value": "cheap"}, "positive amount"),
    ({"op": "add", "type": "house_rule", "value": "pool"}, "not a supported house_rule"),
    ({"op": "add", "type": "rating", "value": 5}, "unsupported type"),
    ({"op": "lock", "slot": "day9.lunch"}, "outside"),
    ({"op": "lock", "slot": "lunch2"}, "malformed slot"),
    ({"op": "exclude", "entity_id": "the red hotel"}, "not an entity id"),
    ({"op": "set_trip", "org": "A", "dest": "B", "days": 2, "dates": ["2022-03-01"], "people_number": 1}, "days=2"),
])
def test_invalid_ops_rejected(op, error):
    norm, err = normalize_op(op, days=3)
    assert norm is None and error in err


def test_op_aliases_and_field_day():
    assert normalize_op({"op": "ambiguous", "question": "?"}, 3)[0]["op"] == "clarify"
    assert normalize_op({"op": "lock", "field": "hotel", "day": 2}, 3)[0]["slot"] == "day2.accommodation"
    assert normalize_op({"op": "add", "type": "budget", "value": 900}, 3)[0] == {"op": "set_budget", "value": 900}


# --------------------------------------------------------------------------- update layer
def test_proposal_example_end_to_end(plan):
    """Proposal A §3.4: $1,000 / 2 people / no self-driving; then -20% and keep the hotel;
    then release only the lock."""
    s0 = RuleConstraintManager().update(QUERY, None, ctx(0)).spec
    assert s0.budget() == 1000 and s0.trip.people_number == 2
    assert [c.value for c in s0.active("transportation")] == ["no self-driving"]

    o1 = apply(s0, [{"op": "scale_budget", "factor": 0.8, "source": "Reduce the budget by 20%"},
                    {"op": "lock", "field": "accommodation", "source": "keep this hotel"}],
               "Reduce the budget by 20% and keep this hotel.", plan, require_source=True)
    s1 = o1.spec
    assert o1.status == "ok" and s1.budget() == 800 and s1.constraint_version == s0.constraint_version + 1
    assert s1.locks() == {"day1.accommodation": "accommodation_1", "day2.accommodation": "accommodation_1"}
    old_budget = next(c for c in s1.constraints if c.type == "budget" and c.value == 1000)
    assert old_budget.status == "replaced"  # audit history kept
    assert len(o1.delta.modified) == 1 and len(o1.delta.added) == 2
    assert [c.value for c in s1.active("transportation")] == ["no self-driving"]  # untouched

    o2 = apply(s1, [{"op": "unlock", "field": "accommodation", "source": "Remove the hotel lock"}],
               "Remove the hotel lock; all other requirements stay.", plan, turn=2, require_source=True)
    assert o2.status == "ok" and o2.spec.locks() == {} and o2.spec.budget() == 800
    assert sorted(o2.delta.removed) == sorted(o1.delta.added)
    assert len(o2.spec.active()) == len(s0.active())


def test_source_span_required(base):
    o = apply(base, [{"op": "set_budget", "value": 500, "source": "make it five hundred"}],
              "Set the budget to $500.", require_source=True)
    assert o.status == "invalid" and "does not occur" in o.errors[0]
    assert o.spec.budget() == 1000  # previous validated state kept
    ok = apply(base, [{"op": "set_budget", "value": 500, "source": "budget to $500"}],
               "Set the budget to $500.", require_source=True)
    assert ok.status == "ok" and ok.spec.budget() == 500


def test_invalid_turn_is_atomic(base, plan):
    o = apply(base, [{"op": "set_budget", "value": 700}, {"op": "withdraw", "id": "c99"}], plan=plan)
    assert o.status == "invalid" and o.spec.budget() == 1000 and o.delta.added == o.delta.modified == []


def test_clarification_keeps_previous_state(base, plan):
    locked = apply(base, [{"op": "lock", "field": "accommodation"}], plan=plan).spec
    o = apply(locked, [{"op": "set_budget", "value": 600}, {"op": "exclude", "field": "accommodation"}], plan=plan,
              turn=2)
    assert o.status == "clarify" and "locked" in o.spec.ambiguities[0]
    assert o.spec.budget() == 1000 and o.spec.locks() == locked.locks()  # nothing applied
    # releasing the lock in the same turn resolves the conflict (unlock is applied before exclude)
    o2 = apply(locked, [{"op": "exclude", "field": "accommodation"}, {"op": "unlock", "field": "accommodation"}],
               plan=plan, turn=2)
    assert o2.status == "ok" and o2.spec.locks() == {} and o2.spec.excluded() == {"accommodation_1"}


def test_scale_without_budget_asks(spec):
    nobudget = spec.model_copy(update={"constraints": []})
    o = apply(nobudget, [{"op": "scale_budget", "factor": 0.8}])
    assert o.status == "clarify" and "no budget" in o.spec.ambiguities[0]


def test_trip_change_in_revision_asks(base):
    o = apply(base, [{"op": "set_trip", "org": "Alpha", "dest": "Gamma", "days": 3,
                      "dates": ["2022-03-01", "2022-03-02", "2022-03-03"], "people_number": 2}])
    assert o.status == "clarify" and base.trip.dest == "Beta"


def test_cuisine_union_replace_and_partial_withdraw(base):
    s = apply(base, [{"op": "add", "type": "cuisine", "value": ["Chinese"]}]).spec
    s = apply(s, [{"op": "add", "type": "cuisine", "value": "Italian, Mexican"}], turn=2).spec
    assert [x for c in s.active("cuisine") for x in c.value] == ["Chinese", "Italian", "Mexican"]
    s = apply(s, [{"op": "withdraw", "type": "cuisine", "value": ["Italian"]}], turn=3).spec
    assert [x for c in s.active("cuisine") for x in c.value] == ["Chinese", "Mexican"]
    s = apply(s, [{"op": "add", "type": "cuisine", "value": ["French"], "replace": True}], turn=4).spec
    assert [x for c in s.active("cuisine") for x in c.value] == ["French"]
    assert len([c for c in s.constraints if c.type == "cuisine"]) == 4  # full audit trail


def test_multi_valued_and_duplicates(base):
    o = apply(base, [{"op": "add", "type": "transportation", "value": "no flight"}])
    assert o.status == "noop" and o.spec.constraint_version == base.constraint_version
    s = apply(base, [{"op": "add", "type": "house_rule", "value": "pets"},
                     {"op": "add", "type": "house_rule", "value": "smoking"}]).spec
    assert sorted(c.value for c in s.active("house_rule")) == ["pets", "smoking"]
    s2 = apply(s, [{"op": "withdraw", "type": "house_rule", "value": "pets"}], turn=2).spec
    assert [c.value for c in s2.active("house_rule")] == ["smoking"]


def test_same_turn_supersede_leaves_one_version(base):
    o = apply(base, [{"op": "set_budget", "value": 900}, {"op": "adjust_budget", "delta": -100}])
    assert o.spec.budget() == 800
    assert len(o.delta.modified) == 1 and [c.value for c in o.spec.constraints if c.type == "budget"] == [1000, 800]


def test_lock_conflicts_with_transport_ban(flight_plan, spec):
    s = apply(spec, [{"op": "lock", "field": "transportation"}], plan=flight_plan).spec
    assert len(s.locks()) == 2
    o = apply(s, [{"op": "add", "type": "transportation", "value": "no flight"}], plan=flight_plan, turn=2)
    assert o.status == "clarify" and "flight" in o.spec.ambiguities[0]


def test_lock_requires_itinerary_and_resolves_slot(base, plan):
    assert apply(base, [{"op": "lock", "field": "accommodation"}]).status == "clarify"  # no plan yet
    assert apply(base, [{"op": "lock", "slot": "day1.lunch"}], plan=plan).status == "clarify"  # empty slot
    s = apply(base, [{"op": "lock", "slot": "day2.attractions"}], plan=plan).spec
    assert s.locks() == {"day2.attractions": ["attraction_0"]}


def test_exclude_by_slot_records_origin(base, plan):
    s = apply(base, [{"op": "exclude", "slot": "day2.lunch"}], plan=plan).spec
    (c,) = s.active("exclude_entity")
    assert c.value == "restaurant_2" and c.extras["slot"] == "day2.lunch"


def test_unsupported_policy(base):
    ops, _ = normalize_ops([{"op": "unsupported", "text": "a pool"}], 3)
    o = apply_ops(base, ops, message="", ctx=ctx(), unsupported_policy="clarify")
    assert o.status == "clarify" and "pool" in o.spec.ambiguities[0]
    o2 = apply_ops(base, ops, message="", ctx=ctx(), unsupported_policy="record")
    assert o2.status == "noop" and o2.spec.extras["unsupported"] == ["a pool"]


def test_turn0_incomplete_frame_asks():
    o = apply(None, [{"op": "set_budget", "value": 900}], turn=0)
    assert o.status == "clarify" and o.spec.extras["trip_incomplete"] and o.spec.budget() == 900


# --------------------------------------------------------------------------- rule parser
@pytest.mark.parametrize("text, expect", [
    ("Please cut the budget by 20%, but keep the hotel.",
     [("scale_budget", {"factor": 0.8}), ("lock", {"field": "accommodation"})]),
    ("Our budget is now $1,500.", [("set_budget", {"value": 1500})]),
    ("Please reduce the budget by $200.", [("adjust_budget", {"delta": -200})]),
    ("I don't like the lunch on day 2, please replace it.", [("exclude", {"field": "lunch", "day": 2})]),
    ("Please don't change the accommodation.", [("lock", {"field": "accommodation"})]),
    ("Remove the hotel lock; all other requirements stay.", [("unlock", {"field": "accommodation"})]),
    ("We will bring our dog, so the accommodation must allow pets.",
     [("add", {"type": "house_rule", "value": "pets"})]),
    ("Flying is fine now.", [("withdraw", {"type": "transportation", "value": "no flight"})]),
    ("We don't care about the cuisine anymore.", [("withdraw", {"type": "cuisine"})]),
    ("Could you make it a bit cheaper?", [("clarify", {})]),
    ("We'd like a hotel with a pool.", [("unsupported", {})]),
    ("Looks good, everything else stays the same.", [("noop", {})]),
])
def test_rule_parser_revisions(text, expect, base, plan):
    ops = RuleParser().revision(text, base, plan)
    assert [o["op"] for o in ops] == [k for k, _ in expect], ops
    for o, (_, fields) in zip(ops, expect, strict=True):
        assert all(o.get(k) == v for k, v in fields.items()), o


def test_rule_parser_initial_query():
    ops = RuleParser().initial(QUERY)
    trip = next(o for o in ops if o["op"] == "set_trip")
    assert (trip["org"], trip["dest"], trip["people_number"]) == ("Chicago", "Albany", 2)
    assert trip["dates"] == ["2022-03-22", "2022-03-23", "2022-03-24"]
    assert {"op": "add", "type": "transportation", "value": "no self-driving"}.items() <= next(
        o for o in ops if o["op"] == "add").items()


# --------------------------------------------------------------------------- LLM managers (scripted)
def _init_reply() -> str:
    return json.dumps({"ops": [
        {"op": "set_trip", "org": "Chicago", "dest": "Albany", "days": 3,
         "dates": ["2022-03-22", "2022-03-23", "2022-03-24"], "people_number": 2,
         "source": "for two people from Chicago to Albany"},
        {"op": "set_budget", "value": 1000, "source": "Our budget is $1,000"},
        {"op": "add", "type": "transportation", "value": "no self-driving",
         "source": "We will not be self-driving"}]})


def test_incremental_manager_scripted(plan):
    llm = ScriptedLLMClient([
        _init_reply(),
        # turn 1: first reply quotes words the user never said -> rejected, retried with the error
        json.dumps({"ops": [{"op": "scale_budget", "factor": 0.8, "source": "cut costs drastically"}]}),
        json.dumps({"ops": [{"op": "scale_budget", "factor": 0.8, "source": "cut the budget by 20%"},
                            {"op": "lock", "field": "accommodation", "source": "keep the hotel"}]}),
    ])
    cm = IncrementalConstraintManager(llm=llm)
    u0 = cm.update(QUERY, None, ctx(0))
    assert u0.extras["status"] == "ok" and u0.spec.budget() == 1000 and u0.extras["cost"]["llm_calls"] == 1
    u1 = cm.update("Please cut the budget by 20%, but keep the hotel.", u0.spec, ctx(1, plan))
    assert u1.extras["attempts"] == 2 and u1.spec.budget() == 800 and len(u1.spec.locks()) == 2
    assert "does not occur" in llm.prompts[2][-1]["content"]  # the retry carried the validation error
    payload = json.loads(llm.prompts[1][1]["content"])
    assert payload["itinerary"]["day1.accommodation"] == "accommodation_1"
    assert {c["id"] for c in payload["current_state"]["constraints"]} == {c.id for c in u0.spec.active()}


def test_incremental_falls_back_to_clarification(base):
    llm = ScriptedLLMClient(["not json at all", json.dumps({"ops": [{"op": "add", "type": "rating", "value": 5}]})])
    u = IncrementalConstraintManager(llm=llm, max_retries=1).update("Only 5-star places.", base, ctx(1))
    assert u.spec.ambiguities == [FALLBACK_QUESTION] and u.extras["status"] == "clarify"
    assert u.spec.active() == base.active() and u.extras["attempts"] == 2 and u.extras["errors"]


def test_full_history_keeps_earlier_bindings(plan):
    """Turn 1 excluded day2.lunch (restaurant_2); the plan then changed. When the reconstruction
    lists that exclusion again at turn 2, it must keep restaurant_2, not the new day-2 lunch."""
    s0 = IncrementalConstraintManager(llm=ScriptedLLMClient([_init_reply()])).update(QUERY, None, ctx(0)).spec
    turn1 = json.dumps({
        "trip": {"org": "Chicago", "dest": "Albany", "days": 3, "dates": ["2022-03-22", "2022-03-23", "2022-03-24"],
                 "people_number": 2},
        "budget": {"value": 1000, "source": "Our budget is $1,000"},
        "constraints": [{"type": "transportation", "value": "no self-driving", "turn": 0,
                         "source": "We will not be self-driving"}],
        "locks": [], "exclusions": [{"slot": "day2.lunch", "turn": 1, "source": "replace the lunch on day 2"}],
        "unsupported": [], "clarify": []})
    turn2 = json.loads(turn1)
    turn2["budget"] = {"value": 800, "source": "Make it $800"}
    llm = ScriptedLLMClient([turn1, json.dumps(turn2)])
    cm = FullHistoryConstraintManager(llm=llm)
    hist = [{"role": "user", "text": QUERY}, {"role": "assistant", "text": "Here is the plan."}]
    u1 = cm.update("Please replace the lunch on day 2.", s0, ctx(1, plan, hist))
    assert u1.spec.excluded() == {"restaurant_2"} and u1.spec.budget() == 1000
    new_plan = plan.model_copy(deep=True)
    new_plan.day(2).lunch = "restaurant_5"
    hist2 = [*hist, {"role": "user", "text": "Please replace the lunch on day 2."},
             {"role": "assistant", "text": "Updated."}]
    u2 = cm.update("Make it $800.", u1.spec, ctx(2, new_plan, hist2))
    assert u2.spec.excluded() == {"restaurant_2"} and u2.spec.budget() == 800
    assert u2.delta.removed == [] and len(u2.delta.modified) == 1
    assert "transportation" in {c.type for c in u2.spec.active()}
    conv = json.loads(llm.prompts[1][1]["content"])["conversation"]
    assert [m["turn"] for m in conv if m["role"] == "user"] == [0, 1, 2]


def test_full_history_drops_what_reconstruction_omits(base):
    """A constraint missing from the reconstruction is withdrawn (that is the baseline's decision;
    an omission error shows up in the metrics)."""
    rec = {"trip": base.trip.model_dump(), "budget": {"value": 1000, "source": "budget"}, "constraints": [],
           "locks": [], "exclusions": [], "unsupported": [], "clarify": []}
    u = FullHistoryConstraintManager(llm=ScriptedLLMClient([json.dumps(rec)])).update("ok budget", base, ctx(1))
    assert u.extras["status"] == "ok" and u.spec.active("transportation") == []


# --------------------------------------------------------------------------- registry and harness
def test_registered_and_protocol(mini_db):
    for name in ("incremental", "full_history", "rules"):
        assert name in available("constraint_manager")
        assert isinstance(build("constraint_manager", name, db=mini_db, llm=None), ConstraintManager)


def test_harness_with_rule_manager(mini_db, mini_cfg, task, tmp_path):
    from modules.d_harness import Harness

    cfg = {**mini_cfg, "modules": {**mini_cfg["modules"], "constraint_manager": "rules"},
           "params": {**mini_cfg["params"], "constraint_manager": {"trip_from_task": True}}}
    session = Harness(cfg, db=mini_db, trace_dir=tmp_path, run_id="a-test").session("mini-001", meta={"task": task})
    r0 = session.handle_turn(task["query"])
    assert r0.outcome == "success", r0.message
    hotel = r0.plan.day(1).accommodation
    r1 = session.handle_turn("Budget is now $600, keep the hotel.")  # natural language only, no gold ops
    assert r1.outcome == "success", r1.message
    assert r1.spec.budget() == 600 and r1.plan.day(1).accommodation == hotel
    r2 = session.handle_turn("Could you make it a bit cheaper?")
    assert r2.outcome == "clarify" and r2.questions
    assert session.state()["spec"].budget() == 600  # the ambiguous turn changed nothing


# --------------------------------------------------------------------------- metrics and data
def test_state_tuples_ignore_ids_and_explode_cuisines(spec):
    a = compact(spec)
    b = json.loads(json.dumps(a))
    b["constraints"].append({"type": "cuisine", "value": ["Chinese", "Indian"], "hard": True})
    assert state_tuples(b) - state_tuples(a) == {("cuisine", "Chinese", True), ("cuisine", "Indian", True)}
    m = turn_metrics(a, b, prev_gold=b)
    assert m["fn"] == 2 and m["omitted"] == 2 and m["carried"] == len(state_tuples(b)) and not m["exact"]


def test_summary_and_bootstrap():
    def rec(task, turn, exact):
        return {"task_id": task, "turn": turn, "category": "x", "tp": 1, "fp": 0, "fn": 0, "exact": exact,
                "state_match": exact, "clarify_gold": False, "clarify_pred": False, "carried": 1, "omitted": 0,
                "locks_carried": 0, "locks_retained": 0, "lock_fp": 0, "lock_fn": 0, "cost": {}}

    a = [rec("t1", 0, True), rec("t1", 1, True), rec("t2", 0, True), rec("t2", 1, False)]
    b = [rec("t1", 0, True), rec("t1", 1, False), rec("t2", 0, False), rec("t2", 1, False)]
    s = summarize(a)
    assert s["exact_state_accuracy"] == 0.75 and s["dialogues_all_correct"] == 0.5 and s["omission_rate"] == 0.0
    cmp = paired_bootstrap(a, b, n=200)
    assert cmp["diff"] == 0.5 and cmp["a_only_correct"] == 2 and cmp["b_only_correct"] == 0


@pytest.mark.parametrize("split, n", [("dev", 20), ("eval", 40)])
def test_dialogue_set_shape(split, n):
    dialogues = json.loads((ROOT / "data" / "a_dialogues" / f"{split}.json").read_text(encoding="utf-8"))
    assert len(dialogues) == n and all(len(d["turns"]) == 3 for d in dialogues)
    tasks = {t["task_id"] for t in json.loads((ROOT / "data" / "splits" / f"three_day_{split}.json").read_text())}
    assert {d["task_id"] for d in dialogues} == tasks  # dialogues inherit the frozen task split
    for d in dialogues:
        for t in d["turns"][1:]:
            Plan.model_validate(t["plan"])
            normalize_ops(t["ops"], 3)  # gold ops are valid parser output too
            assert not normalize_ops(t["ops"], 3)[1]


def test_dev_gold_replays_through_oracle():
    import importlib.util

    spec = importlib.util.spec_from_file_location("a_eval", ROOT / "scripts" / "a_eval_constraints.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    for d in json.loads((ROOT / "data" / "a_dialogues" / "dev.json").read_text(encoding="utf-8")):
        assert len(mod.gold_specs(d)) == 3  # raises if the stored gold disagrees with the oracle
    recs = mod.run_dialogue(RuleConstraintManager(), d, "teacher_forced")
    assert len(recs) == 3


def test_tripframe_placeholder_is_valid():
    TripFrame(org="", dest="", days=0, dates=[], people_number=0)


def test_semantic_checks_ablation_bypasses_conflict_and_provenance(spec, plan):
    # Lock the hotel first
    locked = apply_ops(spec, [{"op": "lock", "field": "accommodation", "source": "keep"}],
                       message="keep the hotel", ctx=TaskContext(task_id=spec.task_id, turn=1, plan=plan),
                       require_source=True).spec
    # With semantic_checks=True, excluding a locked hotel triggers clarification and missing source errors
    with_sem = apply_ops(locked, [{"op": "exclude", "field": "accommodation", "source": "replace hotel"}],
                         message="replace hotel", ctx=TaskContext(task_id=spec.task_id, turn=2, plan=plan),
                         require_source=True, semantic_checks=True)
    assert with_sem.status == "clarify"
    # With semantic_checks=False, schema-valid ops bypass conflict and provenance checks
    no_sem = apply_ops(locked, [{"op": "exclude", "field": "accommodation", "source": "not in text"}],
                       message="replace hotel", ctx=TaskContext(task_id=spec.task_id, turn=2, plan=plan),
                       require_source=True, semantic_checks=False)
    assert no_sem.status == "ok" and no_sem.spec.excluded() and no_sem.spec.locks()


def test_demo_script_runs_all_paths():
    import importlib.util

    spec = importlib.util.spec_from_file_location("a_demo", ROOT / "scripts" / "a_demo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    steps = mod.run_demo(RuleConstraintManager())
    assert [s["status"] for s in steps] == ["ok", "ok", "clarify", "ok", "clarify", "clarify"]
    assert steps[1]["constraint_version"] == 2 and steps[2]["constraint_version"] == 2
    assert steps[3]["constraint_version"] == 3 and steps[5]["constraint_version"] == 3
    assert any(c["type"] == "budget" and c["value"] == 800 for c in steps[3]["active_constraints"])
    assert not any(c["type"] == "lock" for c in steps[3]["active_constraints"])
