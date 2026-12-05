import json
from types import SimpleNamespace

from contracts.schemas import TurnResult
from modules.d_harness.dynamic_scoring import DialogueScorer, summarize_gold
from scripts.run_experiment import task_meta


def passed(_query, _plan):
    return {"pass": True, "commonsense": {}, "hard": {}, "error": None}


def result(turn, plan=None, **kwargs):
    outcome = kwargs.pop("outcome", "success" if plan else "failure")
    return TurnResult(task_id="t", turn=turn, outcome=outcome, plan=plan, message="reply", **kwargs)


def test_gold_checks_actual_bindings_and_budget(task, plan, mini_db):
    queries = []

    def check(query, output):
        queries.append(query)
        return passed(query, output)

    scorer = DialogueScorer("t", task, mini_db, check)
    scorer.score(result(0, plan), "trip", None)
    changed = plan.model_copy(deep=True)
    changed.day(1).accommodation = "accommodation_0"
    score = scorer.score(result(1, changed), "Cut my budget and keep my hotel", [
        {"op": "scale_budget", "factor": 0.4}, {"op": "lock", "field": "accommodation"}])
    assert score["status"] == "invalid_plan"
    assert set(score["failed_checks"]) == {"gold_budget", "lock:day1.accommodation"}
    assert queries[0] is task
    assert queries[1]["budget"] == 400 and task["budget"] == 1000
    # Even an invalid plan was actually shown: reference its new hotel on the next revision.
    blocked = scorer.score(result(2, changed), "replace it", [{"op": "exclude", "slot": "day1.accommodation"}])
    assert "excluded:accommodation_0" in blocked["failed_checks"]


def test_previous_shown_plan_survives_failures(task, plan, mini_db):
    scorer = DialogueScorer("t", task, mini_db, passed)
    scorer.score(result(0, plan), "trip", None)
    failure = scorer.score(result(1), "new budget", [{"op": "set_budget", "value": 600}])
    score = scorer.score(result(2, plan), "change lunch", [{"op": "exclude", "slot": "day2.lunch"}])
    assert failure["status"] == "no_plan" and not failure["correct"]
    assert score["previous_shown_turn"] == 0 and score["cost"] == 450
    assert score["failed_checks"] == ["excluded:restaurant_2"]


def test_missing_and_unverifiable_not_success(task, plan, mini_db):
    a = DialogueScorer("t", task, mini_db, passed)
    assert not a.score(result(0), "trip", None)["official_pass"]
    score = a.score(result(1), "keep hotel", [{"op": "lock", "field": "accommodation"}])
    assert (score["status"], score["correct"]) == ("no_previous_plan", False)
    b = DialogueScorer("t", task, mini_db, passed)
    b.score(result(0, plan), "trip", None)
    unknown = plan.model_copy(deep=True)
    unknown.day(2).breakfast = "unresolved:unknown cafe"
    score = b.score(result(1, unknown), "same", [])
    assert score["unverifiable"] and score["status"] == "unverifiable"


def test_gold_validates_retained_and_withdrawn_requirements(task, plan, mini_db):
    queries = []
    def check(query, output):
        queries.append(query)
        return passed(query, output)
    task["local_constraint"] = {"room type": "private room", "cuisine": ["Chinese"]}
    scorer = DialogueScorer("t", task, mini_db, check)
    scorer.score(result(0, plan), "trip", None)
    scorer.score(result(1, plan), "remove cuisine", [{"op": "withdraw", "type": "cuisine"}])
    assert queries[-1]["local_constraint"]["room type"] == "private room"
    assert queries[-1]["local_constraint"]["cuisine"] is None


def test_clarifications_and_dialogue_denominators(task, plan, mini_db):
    scorer = DialogueScorer("t", task, mini_db, passed)
    records = []
    for i, (res, ops) in enumerate([
        (result(0, plan), None),
        (result(1, outcome="clarify", questions=["Which meal?"]), [{"op": "ambiguous"}]),
        (result(2, outcome="clarify", questions=["Which meal?"]), []),
    ]):
        records.append({"task_id": "t", "repeat": 0, "turn": i, "gold": scorer.score(res, "user", ops)})
    summary = summarize_gold(records)
    assert summary["revision_correct_rate"] == 0.5 and summary["revision_plan_pass_rate"] == 0.0
    assert summary["correct_clarifications"] == 1 and summary["complete_dialogue_rate"] == 0.0
    # A partial scenario file retains turn-zero-only tasks without counting them as successful dynamic dialogues.
    records.append(dict(records[0], task_id="no-scenario"))
    assert summarize_gold(records)["dialogues_with_revisions"] == 1


def test_runner_does_not_pass_labels_to_real_manager(task, plan, mini_db):
    from scripts.run_experiment import run_dialogue
    class Session:
        def __init__(self):
            self.inputs = []
        def handle_turn(self, text, meta):
            self.inputs.append((text, meta))
            return result(len(self.inputs) - 1, plan)
    session = Session()
    received = []
    cfg = {"modules": {"constraint_manager": "incremental"}}
    def make_session(task_id, meta):
        received.append(meta)
        return session
    harness = SimpleNamespace(cfg=cfg, session=make_session)
    turns = [{"text": "nothing to change", "ops": []}]
    records = run_dialogue(harness, "t", task, turns, 0, mini_db, passed, True)
    assert received == [{}] and session.inputs == [(task["query"], {}), (turns[0]["text"], {})]
    assert records[1]["gold"]["correct"] and not records[1]["valid"]
    cfg["params"] = {"constraint_manager": {"trip_from_task": True}}
    frame = task_meta(cfg, task)["task"]
    assert "org" in frame and "budget" not in frame and "local_constraint" not in frame
    json.dumps(records)


def test_checkpoint_resume_preserves_results_and_rejects_changed_scenarios(tmp_path, monkeypatch, task, mini_db):
    import sys

    import pytest

    from common import official
    from scripts import run_experiment as runner

    split = tmp_path / "split.json"
    scenarios = tmp_path / "scenario.json"
    out = tmp_path / "experiment"
    split.write_text(json.dumps([{"task_id": "mini", "index": 0}]))
    scenarios.write_text(json.dumps({"mini": [{"text": "keep it", "ops": [{"op": "ambiguous"}]}]}))
    monkeypatch.setattr(runner, "TravelDB", lambda: mini_db)
    monkeypatch.setattr(runner, "load_rows", lambda: [task])
    monkeypatch.setattr(official, "official_check", passed)
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    # The real source stays in the repo; redirect only the default location for generated traces.
    code = tmp_path / "scripts" / "run_experiment.py"
    code.parent.mkdir()
    code.touch()
    monkeypatch.setattr(runner, "__file__", str(code))
    cmd = ["run_experiment", "--split", str(split), "--scenarios", str(scenarios), "--gold-score", "--out-dir", str(out)]
    monkeypatch.setattr(sys, "argv", cmd)
    runner.main()
    results = (out / "results.jsonl").read_bytes()
    summary = json.loads((out / "summary.json").read_text())
    assert summary["gold"]["correct_clarifications"] == 1
    assert len(results.splitlines()) == 2

    def no_rerun(*args, **kwargs):
        raise AssertionError("completed dialogue ran again")
    monkeypatch.setattr(runner, "run_dialogue", no_rerun)
    monkeypatch.setattr(sys, "argv", [*cmd, "--resume"])
    runner.main()
    assert (out / "results.jsonl").read_bytes() == results
    scenarios.write_text(json.dumps({"mini": []}))
    with pytest.raises(ValueError, match="scenarios_hash"):
        runner.main()


def test_revision_referencing_a_missing_day_in_shown_plan(task, plan, mini_db):
    short = plan.model_copy(deep=True)
    short.days = short.days[:1]
    scorer = DialogueScorer("t", task, mini_db, passed)
    scorer.score(result(0, short), "trip", None)
    score = scorer.score(result(1, outcome="clarify", questions=["which lunch?"]),
                         "replace day two lunch", [{"op": "exclude", "slot": "day2.lunch"}])
    assert score["status"] == "unverifiable" and not score["correct"]
    assert score["previous_shown_turn"] == 0


def test_ext_trip_and_entity_checks_even_when_official_passes(task, flight_plan, mini_db, monkeypatch):
    import pytest

    from common.db import GroundLeg

    def check(changes, expected):
        data = flight_plan.model_dump(mode="json")
        changes(data)
        bad = type(flight_plan).model_validate(data)
        scorer = DialogueScorer("t", task, mini_db, passed)
        scorer.score(result(0, flight_plan), "start", None)
        row = scorer.score(result(1, bad), "same requirements", [])
        assert row["official_pass"] and expected in row["failed_checks"] and row["status"] == "invalid_plan"

    check(lambda p: p["days"][1].update(current_city="Gamma"), "gold_destination")
    check(lambda p: p["days"][2]["transportation"].update(flight_id="F0000004"), "flight_date:day3")
    check(lambda p: p["days"][0]["transportation"].update(flight_id="F0000003"), "flight_endpoints:day1")
    check(lambda p: p["days"][0]["transportation"].update(dest="Gamma"), "transport_endpoints:day1")
    check(lambda p: p["days"][1].update(lunch="restaurant_6"), "entity_city:day2.lunch")
    monkeypatch.setattr(mini_db, "ground", lambda a, b: GroundLeg(a, b, 500, "1 day 3 hours"))
    check(lambda p: p["days"][0]["transportation"].update(mode="taxi", flight_id=None), "ground_route:day1")
    # The official first-turn definition remains exactly as given, even for an official false positive.
    assert DialogueScorer("t", task, mini_db, passed).score(result(0, flight_plan), "initial", None)["correct"]
    with pytest.raises(ValueError, match="incomplete"):
        summarize_gold([{"task_id": "t", "repeat": 0, "turn": 0, "gold": {"correct": True}}], repeats=2)


def test_gold_all_k_counts_correct_clarification_and_requires_all_repeats(task, plan, mini_db):
    records = []
    for k in range(3):
        s = DialogueScorer("t", task, mini_db, passed)
        first = s.score(result(0, plan), "hello", None)
        records.append({"task_id": "t", "turn": 0, "repeat": k, "gold": first})
        second = s.score(result(1, outcome="clarify", questions=["how much?"]), "cheaper", [{"op": "ambiguous"}])
        records.append({"task_id": "t", "turn": 1, "repeat": k, "gold": second})
        third = s.score(result(2, plan if k < 2 else None), "no change", [])
        records.append({"task_id": "t", "turn": 2, "repeat": k, "gold": third})
    g = summarize_gold(records, 3)
    assert g["pass^k_turn0"] == 1.0 and g["pass^k_revisions"] == 0.5 and g["pass^k_dialogues"] == 0
