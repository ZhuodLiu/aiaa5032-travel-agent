"""Regressions for the paired checkpoint, frozen selection and dev-only split."""

import json

from common.llm import ScriptedLLMClient
from common.trace import read_trace
from modules.d_harness import Harness
from scripts.d_evolve_policy import ACTIONS, compare, decision_points, digest, fork, partition, policy_config


def test_restored_decisions_share_a_prefix_budget_and_do_not_advance_source(mini_cfg, mini_db, task, tmp_path):
    def choose(messages):
        state = messages[-1]["content"]
        name = "finish_success" if "Validation: pass" in state else "finish_failure"
        return json.dumps({"action": name})

    cfg = policy_config(mini_cfg, "", 3)
    cfg["modules"]["constraint_manager"] = "oracle"
    llm = ScriptedLLMClient(choose)
    h = Harness(cfg, db=mini_db, llm=llm, trace_dir=tmp_path)
    s = h.session("mini", {"task": task})
    assert s.handle_turn(task["query"]).outcome == "success"
    msg = "Set the budget to $1"
    assert s.handle_turn(msg, {"revision": [{"op": "set_budget", "value": 1}]}).outcome == "failure"
    state, _ = next(decision_points(s, 1))
    prefix = digest(state)
    original = digest(s.state())
    for action in ACTIONS:
        result = fork(s, state, action, prefix)
        events = read_trace(result.trace_path)
        assert events[0]["data"]["source"] == prefix
        assert events[1]["data"]["action"]["action"] == action
        assert result.budget.tool_calls > state["budget"].tool_calls
        assert digest(s.state()) == original
        assert digest(state) == prefix


def test_selection_prefers_incumbent_on_tie_and_quarantines_regressions():
    def arm(tools, unsafe=False):
        return [{"task_id": "t", "records": [{"turn": 1, "correct": True, "gold": "valid_plan",
                                              "cost": {"tool_calls": tools}, "unsafe_release": unsafe,
                                              "budget_overruns": []}]}]

    assert compare(arm(2), arm(2), 1)["selected"] == "original"
    assert compare(arm(2), arm(1), 1)["selected"] == "candidate"
    assert compare(arm(2), arm(1, unsafe=True), 1)["selected"] == "original"
    assert compare(arm(2), arm(1), 0)["selected"] == "original"
    a, b = partition(["a", "b", "c", "d"], seed=42, dev=2, selection=2)
    assert set(a).isdisjoint(b) and set(a + b) == set("abcd")
