"""Evaluation helpers for Module B controlled comparisons and diagnostics."""

from __future__ import annotations

import math
import random
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from typing import Any


def percentile(values: Sequence[float], q: float) -> float | None:
    """Nearest-rank / linear-interpolated percentile in [0, 100]."""
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    pos = (len(ordered) - 1) * (q / 100.0)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return round(ordered[lo], 3)
    weight = pos - lo
    return round(ordered[lo] * (1.0 - weight) + ordered[hi] * weight, 3)


def latency_summary(values: Sequence[float]) -> dict[str, float | int | None]:
    return {
        "n": len(values),
        "median_ms": percentile(values, 50.0),
        "p95_ms": percentile(values, 95.0),
        "max_ms": round(max(values), 3) if values else None,
    }


def paired_bootstrap(
    a_records: Sequence[dict[str, Any]],
    b_records: Sequence[dict[str, Any]],
    metric_fn: Callable[[dict[str, Any]], float],
    *,
    turns: str = "all",
    only_both_valid: bool = False,
    iterations: int = 10_000,
    seed: int = 5032,
) -> dict[str, Any]:
    """Paired B - A comparison resampling at the base-task level (keeps turns together)."""
    a_map = {(r["task_id"], r["turn"]): r for r in a_records}
    b_map = {(r["task_id"], r["turn"]): r for r in b_records}
    keys = sorted(
        key
        for key in a_map.keys() & b_map.keys()
        if turns == "all" or (key[1] == 0) == (turns == "initial")
    )
    if only_both_valid:
        keys = [key for key in keys if a_map[key].get("valid") and b_map[key].get("valid")]
    if not keys:
        return {
            "n_pairs": 0,
            "n_tasks": 0,
            "mean_a": None,
            "mean_b": None,
            "diff_mean": None,
            "ci95_low": None,
            "ci95_high": None,
            "n_disagreements": 0,
            "disagreements": [],
        }

    by_task: dict[str, list[float]] = defaultdict(list)
    vals_a: list[float] = []
    vals_b: list[float] = []
    disagreements: list[dict[str, Any]] = []
    for key in keys:
        va = float(metric_fn(a_map[key]))
        vb = float(metric_fn(b_map[key]))
        vals_a.append(va)
        vals_b.append(vb)
        by_task[key[0]].append(vb - va)
        if va != vb:
            disagreements.append({"task_id": key[0], "turn": key[1], "a": round(va, 4), "b": round(vb, 4)})

    tasks = sorted(by_task)
    diffs = [d for t in tasks for d in by_task[t]]
    rng = random.Random(seed)
    boot: list[float] = []
    for _ in range(iterations):
        sample = [d for t in rng.choices(tasks, k=len(tasks)) for d in by_task[t]]
        boot.append(sum(sample) / len(sample))
    boot.sort()
    lo = boot[int(0.025 * len(boot))]
    hi = boot[max(0, int(0.975 * len(boot)) - 1)]

    return {
        "n_pairs": len(keys),
        "n_tasks": len(tasks),
        "mean_a": round(sum(vals_a) / len(vals_a), 4),
        "mean_b": round(sum(vals_b) / len(vals_b), 4),
        "diff_mean": round(sum(diffs) / len(diffs), 4),
        "ci95_low": round(lo, 4),
        "ci95_high": round(hi, 4),
        "n_disagreements": len(disagreements),
        "disagreements": disagreements[:20],
    }


def budget_curve(
    records: Sequence[dict[str, Any]],
    caps: Sequence[int] = (0, 5, 10, 15, 20, 25, 30),
    *,
    turns: str = "all",
) -> list[dict[str, Any]]:
    """Verified success rate carried forward at matched cumulative added-record caps."""
    subset = [
        r for r in records if turns == "all" or (r["turn"] == 0) == (turns == "initial")
    ]
    total = len(subset)
    curve: list[dict[str, Any]] = []
    for cap in caps:
        passed = sum(bool(r.get("valid")) and int(r.get("new_records", 0)) <= cap for r in subset)
        curve.append({
            "max_new_records": cap,
            "passed": passed,
            "total": total,
            "pass_rate": round(passed / total, 4) if total else None,
        })
    return curve


def categorize_failures(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Categorize non-valid turns and explicitly count lock violations."""
    counts: Counter[str] = Counter()
    cases: list[dict[str, Any]] = []
    lock_violations = 0
    for r in records:
        failed_checks = r.get("failed_checks") or []
        if "locks" in failed_checks or "lock" in failed_checks:
            lock_violations += 1
        if r.get("valid"):
            continue
        outcome = r.get("outcome")
        kind = r.get("failure_kind") or ""
        if outcome == "clarify":
            category = "clarification_or_unsupported"
        elif kind == "proven_infeasible":
            category = "proven_infeasible"
        elif kind in ("candidates_exhausted", "infeasible_under_candidates"):
            category = "candidates_exhausted"
        elif kind in ("budget_exhausted", "limit_reached", "expansion_limit"):
            category = "budget_or_expansion_limit"
        elif kind in ("timeout", "solver_timeout", "unknown"):
            category = "solver_timeout_or_unknown"
        elif r.get("verdict") == "violation":
            category = "validation_violation"
        elif r.get("verdict") == "insufficient_info":
            category = "insufficient_info"
        else:
            category = kind or f"outcome_{outcome}"
        counts[category] += 1
        cases.append({
            "task_id": r["task_id"],
            "turn": r["turn"],
            "category": category,
            "outcome": outcome,
            "failure_kind": r.get("failure_kind"),
            "failed_checks": failed_checks,
            "message": r.get("message", ""),
        })
    return {
        "n_failures": len(cases),
        "lock_violations": lock_violations,
        "by_category": dict(sorted(counts.items())),
        "cases": cases,
    }
