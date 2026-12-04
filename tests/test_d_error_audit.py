import json

import pytest

from common.trace import Tracer
from scripts.d_error_audit import audit, failure_evidence, reference_rows, sample_frame, trace_turns


def test_frame_is_order_independent_and_blind_to_results():
    ds = [{"task_id": f"t{i}", "turns": [{"text": "initial"}, {"category": "lock", "ops": [{"op": "lock"}]}]}
          for i in range(12)]
    before, counts = sample_frame(ds, 3)
    for d in ds:
        d["turns"][1]["result"] = "failed"
    assert sample_frame(ds[::-1], 3)[0] == before
    assert [s["stratum"] for s in before] == ["initial"] * 3 + ["revision"] * 3
    assert counts["turns_requesting_a_lock"] == counts["revision_turns"] == 12


def test_evidence_is_multi_label_and_limited_to_observed_pool_conflicts():
    row = {"outcome": "failure", "gold": {"status": "no_plan", "gold_spec": {"trip": {},
           "constraints": [{"type": "budget", "value": 50}]}}, "predicted_spec": {"trip": {}, "constraints": []}}
    solve = {"kind": "solve", "seq": 3, "status": "infeasible", "message": "within candidates",
             "open_pools": ["flight:out"], "conflict": {"pool_keys": ["flight:out"]}}
    trace = {"steps": [solve, {"kind": "finish"}]}
    labels = failure_evidence(row, trace)
    assert set(labels) == {"A_gold_hard_predicate_absent", "C_final_infeasible", "B_conflict_pool_still_open"}
    solve["open_pools"] = ["flight:back"]
    assert "B_conflict_pool_still_open" not in failure_evidence(row, trace)
    assert failure_evidence({**row, "predicted_spec": None}, None) == {"unknown": True}


def test_corrupt_or_missing_trace_never_supplies_solver_evidence(tmp_path):
    path = tmp_path / "trial.jsonl"
    tracer = Tracer(path)
    tracer.event("parse", turn=0, user_message="go", spec={"task_id": "t"})
    tracer.event("retrieve", candidates={"pools": {"r": {"exhausted": False}}})
    tracer.event("solve", status="infeasible", conflict={"pool_keys": ["r"]}, message="missing")
    tracer.event("finish", outcome="failure", message="failed")
    assert trace_turns(path, "t")[0]["steps"][2]["open_pools"] == ["r"]
    assert trace_turns(path, "other") == {}
    path.write_text(path.read_text().replace('"missing"', '"modified"'))
    assert trace_turns(path, "t") == trace_turns(tmp_path / "absent", "t") == {}


def test_matrix_records_missing_outputs_and_keeps_manual_review_empty(tmp_path, plan, mini_db):
    d = {"task_id": "t", "turns": [{"text": "go"}, {"text": "keep it", "category": "lock", "ops": [{"op": "lock"}]}]}
    corpus = tmp_path / "corpus.json"
    corpus.write_text(json.dumps([d]))
    path = tmp_path / "matrix" / "direct" / "results.jsonl"
    path.parent.mkdir(parents=True)
    evidence = plan.model_dump(mode="json")
    text = {"task_id": "t", "repeat": 0, "trace": "absent/json", "predicted_spec": None, "outcome": "success",
            "message": "returned", "returned_plan": evidence, "verdict": "violation", "released_unverified": True}
    first = {**text, "turn": 0, "text": "go", "gold": {"correct": False, "status": "invalid_plan",
                                                        "failed_checks": ["gold_budget"]}}
    second = {**text, "turn": 1, "text": "keep it", "outcome": "failure", "returned_plan": None,
              "gold": {"correct": False, "status": "no_plan"}}
    path.write_text("\n".join(map(json.dumps, [first, second])) + "\n")
    report = audit(path.parents[1], corpus, None, 1, 1, mini_db)["variants"]["direct"]
    assert report["turns_without_verified_trace"] == 2 and report["sample_frame_missing"] == []
    assert report["observation_counts"] == {"released_gold_invalid_plan": 1, "D_released_without_verification": 1,
                                            "unknown": 1}
    sample = report["natural_sample"]
    assert sample[1]["previous_shown_plan"] == evidence and sample[1]["returned_plan"] is None
    assert sample[0]["human_verdict"] is None
    assert sample[0]["reference_rows"]["entities"]["restaurant_0"]["name"] == "Golden Dragon"
    first["text"] = "a different dialogue"
    path.write_text(json.dumps(first))
    with pytest.raises(ValueError, match="Result/corpus mismatch"):
        audit(path.parents[1], corpus, None, 1, 1)


def test_unresolved_entity_is_explicit_in_evidence(plan, mini_db):
    edited = plan.model_copy(deep=True)
    edited.day(2).breakfast = "unresolved:unknown restaurant"
    assert reference_rows(mini_db, edited.model_dump())["entities"]["unresolved:unknown restaurant"] is None
