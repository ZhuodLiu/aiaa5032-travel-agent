"""Regression coverage for subset membership, incomplete repeats and trip-clustered pairing."""

from copy import deepcopy

import pytest

from scripts.summarize_d_suite import COSTS, matched, prepare_states, read_run, summarize


def dialogue(trip, repeat, statuses):
    block = []
    spec = {"trip": {"org": "X"}, "constraints": [], "ambiguities": []}
    for i, code in enumerate(statuses):
        passed = code in ("valid_plan", "correct_clarification")
        rec = dict.fromkeys(COSTS, 1)
        rec.update(task_id=trip, repeat=repeat, turn=i, valid=code == "valid_plan",
                   released_unverified=False, outcome="success" if code == "valid_plan" else "clarify",
                   verdict="pass" if code == "valid_plan" else None, text=f"turn {i}", policy={},
                   predicted_spec=deepcopy(spec), gold={"correct": passed, "status": code, "official_pass": passed,
                   "expected_clarification": code in ("correct_clarification", "missed_clarification"),
                   "failed_checks": [], "changed_slots": [] if i and passed else None, "gold_spec": deepcopy(spec)})
        block.append(rec)
    prepare_states(block)
    return block


def test_trip_bootstrap_keeps_repeats_together_and_missing_distinct():
    arm, ref = {}, {}
    for rep in range(2):
        for t in ("a", "b"):
            arm[t, rep] = dialogue(t, rep, ["valid_plan", "valid_plan", "correct_clarification"])
            ref[t, rep] = dialogue(t, rep, ["valid_plan", "no_plan" if t == "a" else "valid_plan",
                                          "correct_clarification"])
    out, discord = matched(arm, ref, set(arm), seed=2, samples=1000)
    rev = next(r for r in out if r["metric"] == "revision_correct_rate")
    assert (rev["variant_numerator"], rev["reference_numerator"], rev["delta"]) == (8, 6, 0.25)
    assert (rev["ci_low"], rev["ci_high"]) == (0, 0.5)
    assert len(discord) == 2
    summary = summarize([arm["a", 0]], 4)
    assert summary["missing_dialogues"] == 3 and summary["expected_clarification_accuracy"] == 1
    assert summary["correct_clarifications"] == 1 and summary["requested_plans"] == 1
    assert summary["total_tool_calls"] == 3 and summary["mean_tool_calls"] == 1


def test_state_disagreement_survives_matching_gold_outcomes():
    a = dialogue("a", 0, ["valid_plan", "valid_plan"])
    b = deepcopy(a)
    b[1]["predicted_spec"]["constraints"].append({"type": "budget", "status": "active", "hard": True, "value": 100})
    prepare_states(b)
    key = ("a", 0)
    rows, diff = matched({key: a}, {key: b}, {key}, seed=0, samples=100)
    assert all(r["ci_low"] is None for r in rows)
    assert diff[0]["predicted_state_differs"] and not diff[0]["gold_state_differs"]
    assert summarize([b], 1)["revision_predicted_gold_state_disagreements"] == 1


def test_refuses_other_protocol(tmp_path):
    (tmp_path / "manifest.json").write_text('{"gold_score":false,"official":false,"split":"three_day_dev.json"}')
    with pytest.raises(ValueError, match="evaluation"):
        read_run(tmp_path, {}, {})
