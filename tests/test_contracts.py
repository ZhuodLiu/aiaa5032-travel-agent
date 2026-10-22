"""Contract tests: examples parse, every config builds, implementations
satisfy their Protocols. Run on every PR."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from common.config import CONFIG_DIR, load_config
from contracts import interfaces, schemas
from contracts.registry import available, build

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = sorted((ROOT / "contracts" / "examples").glob("*.json"))
PREFIX_MODEL = {
    "a_update": schemas.ConstraintUpdate,
    "b_candidates": schemas.CandidateSet,
    "c_solve": schemas.SolveResult,
    "d_validation": schemas.ValidationReport,
    "d_next_action": schemas.NextAction,
    "d_turn_result": schemas.TurnResult,
}
PROTOCOL = {
    "constraint_manager": interfaces.ConstraintManager,
    "retriever": interfaces.Retriever,
    "planner": interfaces.Planner,
    "validator": interfaces.Validator,
    "policy": interfaces.Policy,
}


def test_examples_exist():
    assert EXAMPLES, "contracts/examples is empty; run scripts/export_examples.py"
    for prefix in PREFIX_MODEL:
        assert any(p.name.startswith(prefix) for p in EXAMPLES), f"no example for {prefix}"


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_example_parses(path: Path):
    model = next(m for prefix, m in PREFIX_MODEL.items() if path.name.startswith(prefix))
    obj = model.model_validate(json.loads(path.read_text()))
    if hasattr(obj, "schema_version"):
        assert obj.schema_version == schemas.SCHEMA_VERSION


@pytest.mark.parametrize("cfg_path", sorted(CONFIG_DIR.glob("*.yaml")), ids=lambda p: p.stem)
def test_config_builds(cfg_path: Path, mini_db):
    cfg = load_config(cfg_path)
    for kind, name in cfg["modules"].items():
        obj = build(kind, name, db=mini_db, llm=None, **({"features": cfg["features"]} if kind == "policy" else {}))
        assert isinstance(obj, PROTOCOL[kind]), f"{kind}:{name} does not satisfy {PROTOCOL[kind].__name__}"


def test_registry_lists_mocks():
    assert "oracle" in available("constraint_manager")
    assert "fixed_topk" in available("retriever")
    assert "greedy" in available("planner")
    assert "reference" in available("validator")
    assert "rules" in available("policy")


def test_unknown_fields_rejected():
    with pytest.raises(ValidationError):
        schemas.NextAction.model_validate({"action": "clarify", "reason": "x", "typo_field": 1})


def test_plan_slot_roundtrip(plan):
    assert plan.slot_value("day1.transportation")["mode"] == "self-driving"
    assert plan.slot_value("day2.attractions") == ["attraction_0"]
    other = plan.model_copy(deep=True)
    other.day(2).lunch = "restaurant_5"
    assert other.changed_slots(plan) == ["day2.lunch"]
