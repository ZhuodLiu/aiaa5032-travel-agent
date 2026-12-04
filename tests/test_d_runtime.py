"""Regressions for the execution budget, policy prompt, and proof scope."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest

from common.llm import ScriptedLLMClient
from contracts.schemas import BudgetState, CandidatePool, CandidateSet, Conflict, SolveResult
from modules.d_harness import Harness
from modules.d_harness.policy import POLICY_SYSTEM, scoped_failure


def test_parser_time_and_usage_are_charged_once_per_turn(mini_cfg, mini_db, task, tmp_path, monkeypatch):
    llm = ScriptedLLMClient(lambda _: "done", price_per_mtok=(1, 2))
    h = Harness(mini_cfg, db=mini_db, llm=llm, trace_dir=tmp_path)
    session = h.session("meter", meta={"task": task})
    now = 100.0
    monkeypatch.setattr("modules.d_harness.harness.time", SimpleNamespace(time=lambda: now))
    original_parser = h.a.update
    parsed_contexts = []

    def parse(text, prev, ctx):
        nonlocal now
        parsed_contexts.append(ctx.history)
        llm.chat([{"role": "user", "content": "metering"}])  # 2 input + 1 output tokens
        now += 4.0
        return original_parser(text, prev, ctx)

    monkeypatch.setattr(h.a, "update", parse)
    initial = session.handle_turn(task["query"])
    clarify = session.handle_turn("Cheaper?", meta={"revision": [{"op": "ambiguous", "question": "By how much?"}]})
    revised = session.handle_turn("To $900", meta={"revision": [{"op": "set_budget", "value": 900}]})
    assert all(r.budget.elapsed_s == 4.0 and r.budget.llm_calls == 1 and r.budget.llm_tokens == 3
               for r in [initial, clarify, revised])
    assert all(r.budget.llm_cost_usd == pytest.approx(4e-6) for r in [initial, clarify, revised])
    assert llm.stats.calls == 3 and llm.stats.prompt_tokens == 6
    assert parsed_contexts[-1][-1] == {"role": "assistant", "text": "By how much?"}


def test_simultaneous_requests_have_separate_meters():
    client = ScriptedLLMClient(lambda _: "done")
    ready = Barrier(2)

    def worker(length):
        with client.measure_usage() as meter:
            ready.wait(timeout=5)
            client.chat([{"role": "user", "content": "x" * length}])
            ready.wait(timeout=5)
        return meter.calls, meter.prompt_tokens

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(worker, [4, 16])) == [(1, 1), (1, 4)]


def test_prompt_suffix_changes_only_policy_instructions(mini_cfg, mini_db, task, tmp_path):
    reference, revised = [], []
    for suffix, captured in [("", reference), ("Consider remaining calls.", revised)]:
        mini_cfg["modules"]["policy"] = "hybrid"
        mini_cfg["params"]["policy"]["prompt_suffix"] = suffix
        llm = ScriptedLLMClient(lambda _: '{"action":"finish_success"}')
        session = Harness(mini_cfg, db=mini_db, llm=llm, trace_dir=tmp_path).session("prompt", meta={"task": task})
        assert session.handle_turn(task["query"]).validation.verdict == "pass"
        captured.extend(llm.prompts[0])
    assert reference[0]["content"] == POLICY_SYSTEM
    assert revised[0]["content"] == POLICY_SYSTEM + "\n\nConsider remaining calls."
    assert reference[1]["content"].split("Actions:")[-1] == revised[1]["content"].split("Actions:")[-1]


@pytest.mark.parametrize("gap", ["none", "empty", "missing", "unknown_key", "stale", "open", "count", "local"])
def test_infeasibility_proof_requires_full_current_coverage(spec, gap):
    keys = {"flight:out": "flight", "flight:back": "flight", "restaurant:Beta": "restaurant",
            "attraction:Beta": "attraction", "accommodation:Beta": "accommodation"}
    pools = {key: CandidatePool(key=key, kind=kind, ids=[], total_matching=0, exhausted=True)
             for key, kind in keys.items()}
    candidate = CandidateSet(task_id=spec.task_id, constraint_version=spec.constraint_version, candidate_version=1,
                             pools=pools)
    solve = SolveResult(task_id=spec.task_id, status="infeasible", conflict=Conflict(pool_keys=["flight:out"]))
    if gap == "empty":
        candidate.pools.clear()
    elif gap == "missing":
        candidate.pools.pop("attraction:Beta")
    elif gap == "unknown_key":
        solve.conflict.pool_keys.append("unknown")
    elif gap == "stale":
        candidate.constraint_version -= 1
    elif gap == "open":
        candidate.pools["flight:back"].exhausted = False
    elif gap == "count":
        candidate.pools["flight:back"].total_matching = 1
    elif gap == "local":
        solve.scope.level = 1
    action = scoped_failure({"budget": BudgetState(), "spec": spec, "candidates": candidate, "solve": solve,
                             "scope_level": solve.scope.level, "planner_exact": True})
    assert action.params["proved"] == (gap == "none")
