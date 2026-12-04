import json

import pytest

from modules.d_harness.validator import ReferenceValidator
from scripts.d_revalidate_outputs import blind_results, natural_results, sha256, transitions


def dump_rows(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_replay_uses_archived_spec_and_actual_previous_release(tmp_path, plan, spec, mini_db):
    class Spy(ReferenceValidator):
        seen = []

        def validate(self, spec, plan, prev_plan=None):
            self.seen.append((spec.turn, spec.budget(), prev_plan.plan_version if prev_plan else None))
            return super().validate(spec, plan, prev_plan)

    validator = Spy(mini_db)
    def record(repeat, turn, outcome, previous, old="pass", budget=1000):
        issued = plan.model_copy(update={"plan_version": turn + 1}) if outcome == "success" else None
        predicted = spec.model_copy(deep=True)
        predicted.turn = turn
        predicted.constraints[0].value = budget
        return {"task_id": "t", "repeat": repeat, "turn": turn, "outcome": outcome, "verdict": old,
                "failed_checks": [], "gold": {"status": "unchanged-marker", "previous_shown_turn": previous,
                                              "gold_spec": {"unrelated": True}},
                "returned_plan": issued.model_dump() if issued else None, "predicted_spec": predicted.model_dump()}
    records = [record(0, 2, "success", 0), record(1, 0, "success", None, old="violation"),
               record(0, 0, "success", None, budget=100), record(0, 1, "failure", 0)]
    path = tmp_path / "results.jsonl"
    dump_rows(path, records)
    sha = sha256(path)
    checked, agg = natural_results(path, validator)
    assert agg["n_compared"] == 3 and agg["input_turns"] == 4 and agg["new_violations"] == agg["new_passes"] == 1
    assert validator.seen == [(0, 100, None), (2, 1000, 1), (0, 1000, None)]
    assert all(r["original_gold_status"] == "unchanged-marker" for r in checked)
    assert sha256(path) == sha


def test_replay_preserves_errors_and_detects_missing_archives(tmp_path, spec, plan, mini_db):
    row = {"task_id": "t", "repeat": 0, "turn": 0, "outcome": "success", "verdict": "pass",
           "returned_plan": plan.model_dump(), "predicted_spec": None, "failed_checks": []}
    path = tmp_path / "results.jsonl"
    dump_rows(path, [row])
    checked, _ = natural_results(path, ReferenceValidator(mini_db))
    assert transitions(checked)["new_errors"] == 1 and checked[0]["new"]["error"]
    row["returned_plan"] = None
    dump_rows(path, [row])
    with pytest.raises(ValueError, match="released plan missing"):
        natural_results(path, ReferenceValidator(mini_db))


def test_blind_pair_matching_and_localization(tmp_path, plan, spec, mini_db):
    def case(name, expected, spec, witness):
        return {"case_id": "t--" + name, "name": name, "task_id": "t", "expected": expected,
                "spec": spec.model_dump(mode="json"), "plan": plan.model_dump(mode="json"), "witness": witness}

    changed = spec.model_copy(deep=True)
    from contracts.schemas import Constraint
    changed.constraints.append(Constraint(id="locked", type="lock",
                                         value={"slot": "day2.lunch", "value": "restaurant_5"}))
    cases = [case("clean", "pass", spec, {"kind": "identity"}),
             case("lock", "violation", changed, {"slot": "day2.lunch", "expected": "restaurant_5"})]
    cpath = tmp_path / "frozen_cases.json"
    cpath.write_text(json.dumps({"seeds": [], "cases": cases}))
    (tmp_path / "manifest.json").write_text(json.dumps({"cases_sha256": sha256(cpath)}))
    def old(c):
        return {"judge": "reference", "case_id": c["case_id"], "family": c["name"], "task_id": c["task_id"],
                "expected": c["expected"], "witness": c["witness"], "slots": [], "verdict": "pass", "error": None}
    rpath = tmp_path / "records.jsonl"
    frozen = [old(c) for c in cases]
    dump_rows(rpath, [dict(frozen[0], judge="llm_judge"), *frozen])
    before = (sha256(rpath), sha256(cpath))
    replay, stats = blind_results(tmp_path, ReferenceValidator(mini_db))
    assert (sha256(rpath), sha256(cpath)) == before
    assert stats["overall"]["error_class_transitions"] == {"clean_pass->clean_pass": 1, "false_accept->detected": 1}
    assert stats["overall"]["witness_slot_faults"] == 1 and stats["overall"]["new_slot_hits"] == 1
    assert replay[1]["old_slot_hit"] is False and replay[1]["new_slot_hit"]
    dump_rows(rpath, [*frozen, frozen[1]])
    with pytest.raises(ValueError, match="exactly one"):
        blind_results(tmp_path, ReferenceValidator(mini_db))
