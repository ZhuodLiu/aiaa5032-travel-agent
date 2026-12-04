from common.llm import ScriptedLLMClient
from contracts.registry import build
from modules.d_harness.judge import LLMJudgeValidator
from scripts.d_external_eval import metrics, prepare, score_case, summarize


def official_pass(_query, _plan):
    return {"pass": True, "error": None, "hard": {}, "commonsense": {}}


def test_common_seed_eligibility_and_case_labels(task, mini_db):
    frozen = prepare([{"task_id": "mini", "index": 0}], [task], mini_db, official_pass)
    assert frozen["seeds"][0]["included"] and frozen["seeds"][0]["unchanged_gold_status"] == "valid_plan"
    names = {c["name"] for c in frozen["cases"]}
    assert {"clean_identity", "withdrawn_exclusion", "duplicate_day_number", "locked_meal_substitution"} <= names
    ref = build("validator", "reference", db=mini_db)
    clean = next(c for c in frozen["cases"] if c["name"] == "clean_identity")
    locked = next(c for c in frozen["cases"] if c["name"] == "locked_meal_substitution")
    records = [score_case(case, "reference", mini_db, ref) for case in (clean, locked)]
    assert [r["verdict"] for r in records] == ["pass", "violation"]
    assert metrics(records)["exact_slot_hit"]["count"] == 1
    official = score_case(locked, "official", mini_db, evaluate=official_pass)
    assert official["verdict"] == "pass" and official["slots"] is None
    assert metrics([official])["exact_slot_hit"]["rate"] is None
    assert not summarize(frozen, records)["complete_three_judge_matrix"]


def test_preparation_excludes_bad_seed(task, mini_db):
    def official_reject(query, plan):
        return {"pass": False, "error": None, "commonsense": {"forced": [False, "test"]}, "hard": {}}
    frozen = prepare([{"task_id": "mini", "index": 0}], [task], mini_db, official_reject)
    assert not frozen["seeds"][0]["included"] and not frozen["cases"]


def test_parse_unknown_and_service_error_are_separate(task, mini_db):
    c = next(c for c in prepare([{"task_id": "mini", "index": 0}], [task], mini_db, official_pass)["cases"]
             if c["name"] == "duplicate_day_number")
    llm = ScriptedLLMClient(["bad json"])
    judge = LLMJudgeValidator(mini_db, llm)
    unknown = score_case(c, "llm_judge", mini_db, judge, llm)
    error = score_case(c, "llm_judge", mini_db, judge, llm)
    stats = metrics([unknown, error])
    assert unknown["verdict"] == "insufficient_info" and unknown["tokens"] > 0
    assert error["verdict"] == "error" and error["error"].endswith("RuntimeError")
    assert stats["explicit_fault_detection"]["count"] == 0 and stats["execution_errors"]["count"] == 1
    assert stats["fault_block_including_insufficient_info"] == {"count": 1, "total": 2, "rate": .5}
    assert stats["clean_explicit_false_alarm"]["rate"] is None
    assert llm.requests[0]["extra_body"]["chat_template_kwargs"]["enable_thinking"] is False
