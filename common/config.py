"""Experiment configuration = which implementation of each module + budgets.

    name: full
    modules:
      constraint_manager: oracle      # registry short name or "pkg.mod:Class"
      retriever: fixed_topk
      planner: greedy
      validator: reference
      policy: rules
    params:
      retriever: {k: 20}
    budget: {max_tool_calls: 20, max_repair_rounds: 3, max_elapsed_s: 120, solver_time_limit_s: 15}
    features: {targeted_expansion: true, local_repair: true, min_change_objective: true}
    llm: {model: qwen3:8b, base_url: http://localhost:11434/v1}
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "configs"

DEFAULTS: dict[str, Any] = {
    "modules": {
        "constraint_manager": "oracle",
        "retriever": "fixed_topk",
        "planner": "greedy",
        "validator": "reference",
        "policy": "rules",
    },
    "params": {},
    "budget": {},
    "features": {  # keep in sync with modules/d_harness/policy.py DEFAULT_FEATURES
        "targeted_expansion": True,
        "broad_expansion": True,
        "local_repair": True,
        "min_change_objective": True,
        "validation_feedback": True,
        "release_gate": True,
    },
    "llm": {},
}


def _merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(name_or_path: str | Path) -> dict[str, Any]:
    p = Path(name_or_path)
    if not p.exists():
        p = CONFIG_DIR / f"{name_or_path}.yaml"
    with p.open(encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg = _merge(DEFAULTS, cfg)
    cfg.setdefault("name", p.stem)
    cfg["config_hash"] = hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()[:12]
    return cfg
