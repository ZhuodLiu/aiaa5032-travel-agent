"""LLM judge, LLM/hybrid policies, the harness guard and the B0/B1 baselines,
all driven by a scripted LLM (no network)."""

from __future__ import annotations

import json

import pytest

from common.config import load_config
from common.llm import ScriptedLLMClient
from contracts.schemas import (
    BudgetState,
    CandidatePool,
    CandidateSet,
    CheckResult,
    NextAction,
    SolveResult,
    ValidationReport,
)
from modules.d_harness import Harness
from modules.d_harness.harness import Session
from modules.d_harness.judge import LLMJudgeValidator, render_prompt
from modules.d_harness.policy import HybridPolicy, LLMPolicy, legal_actions

VALID_TEXT = """Travel Plan:
Day 1:
Current City: from Alpha to Beta
Transportation: Self-driving, from Alpha to Beta, duration: 5 hours 10 mins, distance: 500 km, cost: 25
Breakfast: -
Attraction: -
Lunch: -
Dinner: -
Accommodation: Cozy Room, Beta

Day 2:
Current City: Beta
Transportation: -
Breakfast: Golden Dragon, Beta
Attraction: Old Fort, Beta;
Lunch: Trattoria, Beta
Dinner: {dinner}, Beta
Accommodation: Cozy Room, Beta

Day 3:
Current City: from Beta to Alpha
Transportation: Self-driving, from Beta to Alpha, duration: 5 hours 10 mins, distance: 500 km, cost: 25
Breakfast: -
Attraction: -
Lunch: -
Dinner: -
Accommodation: -
"""
GOOD = VALID_TEXT.format(dinner="Wok and Pie")
DUPLICATE = VALID_TEXT.format(dinner="Golden Dragon")  # same restaurant as breakfast


def reply(**kw) -> str:
    return json.dumps(kw)


# --------------------------------------------------------------------- judge
def test_judge_maps_violations(mini_db, spec, plan):
    llm = ScriptedLLMClient([reply(verdict="violation", violations=[{"slot": "day2.dinner", "rule": 4,
                                                                     "reason": "repeated restaurant"}])])
    r = LLMJudgeValidator(mini_db, llm).validate(spec, plan)
    assert r.verdict == "violation"
    assert [(c.check, c.slot) for c in r.checks] == [("judge_rule_4", "day2.dinner")]
    assert r.violated_slots == ["day2.dinner"]


def test_judge_unusable_reply_is_insufficient_info(mini_db, spec, plan):
    r = LLMJudgeValidator(mini_db, ScriptedLLMClient(["Looks good to me!"])).validate(spec, plan)
    assert r.verdict == "insufficient_info" and r.checks[0].check == "judge_parse_error"


def test_judge_sees_the_same_evidence(mini_db, spec, plan):
    p = plan.model_copy(deep=True)
    p.day(2).lunch = "restaurant_404"
    prompt = render_prompt(mini_db, spec, p)
    assert "[restaurant_0] restaurant 'Golden Dragon' in Beta" in prompt
    assert "[restaurant_404] NOT FOUND" in prompt
    assert "ground route Alpha -> Beta: 500 km" in prompt
    assert "[c1] total trip cost <= $1000" in prompt


# ------------------------------------------------------------------ policies
@pytest.fixture
def violating_state(spec, plan):
    vr = ValidationReport(task_id="t", plan_version=1, verdict="violation", violated_slots=["day2.dinner"],
                          checks=[CheckResult(check="unique_restaurants", status="fail", slot="day2.dinner",
                                              actual="restaurant_0", message="already used at day2.breakfast")])
    cand = CandidateSet(task_id="t", constraint_version=1, candidate_version=1, pools={
        "restaurant:Beta": CandidatePool(key="restaurant:Beta", kind="restaurant", ids=["restaurant_0"],
                                         total_matching=6)})
    return {"budget": BudgetState(), "spec": spec, "candidates": cand, "scope_level": 1, "has_prev": False,
            "solve": SolveResult(task_id="t", status="feasible", plan=plan), "validation": vr, "broad_done": False}


def test_legal_actions_gate_release(violating_state):
    f = load_config("full")["features"]
    assert legal_actions(violating_state, f) == ["call_c_repair", "finish_failure"]
    assert "finish_success" in legal_actions(violating_state, {**f, "release_gate": False})


def test_llm_policy_executes_illegal_choice_and_hybrid_vetoes_it(violating_state):
    f = load_config("full")["features"]
    unsafe = reply(action="finish_success", reason="close enough")
    a = LLMPolicy(ScriptedLLMClient([unsafe]), features=f).decide(violating_state)
    assert a.action == "finish_success" and a.params["policy"]["illegal"] is True

    h = HybridPolicy(ScriptedLLMClient([unsafe]), features=f).decide(violating_state)
    assert h.action == "call_c_repair" and h.params["policy"]["vetoed"] == "finish_success"
    assert any("unique_restaurants" in x for x in h.params["feedback"])


def test_llm_policy_forced_moves_skip_the_model(violating_state):
    llm = ScriptedLLMClient([])
    s = {**violating_state, "budget": BudgetState(tool_calls=20)}
    a = LLMPolicy(llm, features=load_config("full")["features"]).decide(s)
    assert a.action == "finish_failure" and a.params["policy"] == {"by": "forced"} and llm.prompts == []


def test_harness_guard_overrides_impossible_actions():
    b = BudgetState()
    expand_nothing = NextAction(action="call_b_expand", reason="x", params={"targets": []})
    assert Session._guard(expand_nothing, b, {}).params["guard"] == "no expansion available"
    assert Session._guard(NextAction(action="finish_success", reason="x"), b, {"plan": None}).action == "finish_failure"
    spent = BudgetState(tool_calls=20)
    assert "budget exhausted" in Session._guard(NextAction(action="call_c_solve", reason="x"), spent, {}).params["guard"]


def test_llm_policy_in_the_loop(mini_db, mini_cfg, task, tmp_path):
    mini_cfg["modules"]["policy"] = "llm"
    llm = ScriptedLLMClient([reply(action="finish_success", reason="validator passed")])
    s = Harness(mini_cfg, db=mini_db, llm=llm, trace_dir=tmp_path, run_id="llm").session("m", meta={"task": task})
    r = s.handle_turn(task["query"])
    assert r.outcome == "success" and r.extras["policy"]["llm"] == 1 and r.extras["policy"]["illegal"] == 0


# ----------------------------------------------------------------- baselines
def _session(name, mini_db, task, tmp_path, replies):
    cfg = load_config(name)
    cfg["params"] = {"retriever": {"k": 6}}
    llm = ScriptedLLMClient(replies)
    return Harness(cfg, db=mini_db, llm=llm, trace_dir=tmp_path, run_id=name).session("m", meta={"task": task}), llm


def test_b0_parses_and_returns_a_valid_plan(mini_db, task, tmp_path):
    s, llm = _session("b0", mini_db, task, tmp_path, [GOOD])
    r = s.handle_turn(task["query"])
    assert r.outcome == "success" and r.validation.verdict == "pass"
    assert r.plan.day(2).dinner == "restaurant_3" and r.extras["released_unverified"] is False
    assert "You are a proficient planner" in llm.prompts[0][0]["content"]
    assert task["query"] in llm.prompts[0][0]["content"]


def test_b0_releases_an_invalid_plan_but_marks_it(mini_db, task, tmp_path):
    s, _ = _session("b0", mini_db, task, tmp_path, [DUPLICATE])
    r = s.handle_turn(task["query"])
    assert r.outcome == "success" and r.validation.verdict == "violation"
    assert r.extras["released_unverified"] is True


def test_b1_regenerates_with_validator_feedback(mini_db, task, tmp_path):
    s, llm = _session("b1", mini_db, task, tmp_path, [DUPLICATE, GOOD])
    r = s.handle_turn(task["query"])
    assert r.outcome == "success" and r.validation.verdict == "pass" and r.budget.repair_rounds == 1
    second = llm.prompts[1][0]["content"]
    assert "It was rejected for these reasons" in second and "unique_restaurants" in second


def test_b0_revision_rewrites_with_updated_requirements(mini_db, task, tmp_path):
    s, llm = _session("b0", mini_db, task, tmp_path, [GOOD, GOOD])
    s.handle_turn(task["query"])
    s.handle_turn("Budget is now $600, keep the hotel.",
                  meta={"revision": [{"op": "set_budget", "value": 600}, {"op": "lock", "field": "accommodation"}]})
    second = llm.prompts[1][0]["content"]
    assert "the total budget is now $600" in second and "keep day1.accommodation as Cozy Room, Beta" in second


# ------------------------------------------------------------- llm client
def test_dotenv_loader(tmp_path, monkeypatch):
    from common.llm import load_dotenv

    env = tmp_path / ".env"
    env.write_text("# comment\nA_KEY=plain\nB_KEY='{\"x\": 1}'\nC_KEY=from-file\n")
    monkeypatch.delenv("A_KEY", raising=False)
    monkeypatch.delenv("B_KEY", raising=False)
    monkeypatch.setenv("C_KEY", "from-shell")
    load_dotenv(env)
    import os

    assert os.environ["A_KEY"] == "plain" and os.environ["B_KEY"] == '{"x": 1}'
    assert os.environ["C_KEY"] == "from-shell"  # the shell wins


def test_per_call_extra_body_overrides_the_client_default():
    llm = ScriptedLLMClient(["{}", "{}"], extra_body={"chat_template_kwargs": {"enable_thinking": False}, "top_k": 5})
    llm.chat([{"role": "user", "content": "a"}])
    llm.chat([{"role": "user", "content": "b"}], extra_body={"chat_template_kwargs": {"enable_thinking": True}})
    assert llm.requests[0]["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}, "top_k": 5}
    assert llm.requests[1]["extra_body"] == {"chat_template_kwargs": {"enable_thinking": True}, "top_k": 5}


def test_thinking_judge_enables_reasoning(mini_db, spec, plan):
    from modules.d_harness.judge import LLMJudgeThinkingValidator

    llm = ScriptedLLMClient([reply(verdict="pass", violations=[])])
    r = LLMJudgeThinkingValidator(mini_db, llm).validate(spec, plan)
    assert r.verdict == "pass"
    req = llm.requests[0]
    assert req["extra_body"]["chat_template_kwargs"]["enable_thinking"] is True
    assert req["max_tokens"] >= 4096 and "response_format" not in req  # reasoning output is not forced into JSON mode
