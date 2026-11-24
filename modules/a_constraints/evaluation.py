"""Metrics of module A (proposal A §4.3).

States are compared as sets of normalised semantic tuples, so constraint ids
and wording do not count as errors:

    ("trip.org", "chicago")  ("trip.dates", (...))  ("trip.people", 2)
    ("budget", 1840, hard)   ("house_rule", "smoking", hard)   ("cuisine", "Chinese", hard)  (one per cuisine)
    ("lock", "day1.accommodation", "\"accommodation_2838\"")   ("exclude", "restaurant_12")
    ("preference", "{...}")

A "compact" state is ``{"trip": {...}, "constraints": [{type, value, hard}], "clarify": bool}``
(active constraints only); ``compact(spec)`` builds it from a RequestSpec.
"""

from __future__ import annotations

import json
import random
import statistics
from collections import defaultdict
from typing import Any

from contracts.schemas import RequestSpec

Tuple = tuple[Any, ...]


def compact(spec: RequestSpec) -> dict[str, Any]:
    return {"trip": spec.trip.model_dump(),
            "constraints": [{"type": c.type, "value": c.value, "hard": c.hard} for c in spec.active()],
            "clarify": bool(spec.ambiguities)}


def state_tuples(state: dict[str, Any]) -> set[Tuple]:
    out: set[Tuple] = set()
    trip = state.get("trip") or {}
    if trip.get("org"):
        out |= {("trip.org", str(trip["org"]).strip().lower()), ("trip.dest", str(trip["dest"]).strip().lower()),
                ("trip.dates", tuple(trip.get("dates", []))), ("trip.people", int(trip.get("people_number", 0)))}
    for c in state.get("constraints", []):
        t, v, hard = c["type"], c["value"], bool(c.get("hard", True))
        if t == "cuisine":
            out |= {("cuisine", x, hard) for x in v}
        elif t == "lock":
            out.add(("lock", v["slot"], json.dumps(v["value"], sort_keys=True)))
        elif t == "exclude_entity":
            out.add(("exclude", str(v)))
        elif t == "preference":
            out.add(("preference", json.dumps(v, sort_keys=True)))
        else:
            out.add((t, v, hard))
    return out


def turn_metrics(pred: dict[str, Any], gold: dict[str, Any], prev_gold: dict[str, Any] | None) -> dict[str, Any]:
    P, G = state_tuples(pred), state_tuples(gold)
    carried = (G & state_tuples(prev_gold)) if prev_gold is not None else set()
    locks_g = {x for x in G if x[0] == "lock"}
    locks_p = {x for x in P if x[0] == "lock"}
    locks_carried = {x for x in carried if x[0] == "lock"}
    return {
        "tp": len(P & G), "fp": len(P - G), "fn": len(G - P),
        "state_match": P == G,
        "clarify_gold": bool(gold.get("clarify")), "clarify_pred": bool(pred.get("clarify")),
        "exact": P == G and bool(gold.get("clarify")) == bool(pred.get("clarify")),
        "carried": len(carried), "omitted": len(carried - P),
        "locks_carried": len(locks_carried), "locks_retained": len(locks_carried & P),
        "lock_fp": len(locks_p - locks_g), "lock_fn": len(locks_g - locks_p),
        "extra": sorted(map(str, P - G)), "missing": sorted(map(str, G - P)),
    }


def _rate(n: float, d: float) -> float | None:
    return round(n / d, 4) if d else None


def _prf(rs: list[dict[str, Any]]) -> dict[str, float | None]:
    tp, fp, fn = (sum(r[k] for r in rs) for k in ("tp", "fp", "fn"))
    p, r = _rate(tp, tp + fp), _rate(tp, tp + fn)
    f1 = round(2 * p * r / (p + r), 4) if p and r else (0.0 if (p is not None and r is not None) else None)
    return {"precision": p, "recall": r, "f1": f1}


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-turn records (one dict per dialogue turn, with the keys
    of ``turn_metrics`` plus task_id, turn, category, status, cost)."""
    if not records:
        return {}
    by_dialogue: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_dialogue[r["task_id"]].append(r)
    revisions = [r for r in records if r["turn"] > 0]
    cg = [r for r in records if r["clarify_gold"]]
    cp = [r for r in records if r["clarify_pred"]]
    by_cat: dict[str, list[bool]] = defaultdict(list)
    for r in records:
        by_cat[r["category"]].append(r["exact"])
    costs = [r.get("cost") or {} for r in records]
    out = {
        "n_dialogues": len(by_dialogue), "n_turns": len(records),
        "field": _prf(records), "field_turn0": _prf([r for r in records if r["turn"] == 0]),
        "field_revisions": _prf(revisions),
        "exact_state_accuracy": _rate(sum(r["exact"] for r in records), len(records)),
        "exact_by_turn": {t: _rate(sum(r["exact"] for r in records if r["turn"] == t),
                                   sum(1 for r in records if r["turn"] == t))
                          for t in sorted({r["turn"] for r in records})},
        "dialogues_all_correct": _rate(sum(all(r["exact"] for r in rs) for rs in by_dialogue.values()),
                                       len(by_dialogue)),
        "omission_rate": _rate(sum(r["omitted"] for r in records), sum(r["carried"] for r in records)),
        "lock_retention": _rate(sum(r["locks_retained"] for r in records), sum(r["locks_carried"] for r in records)),
        "unsupported_lock_additions": sum(r["lock_fp"] for r in records),
        "unsupported_lock_removals": sum(r["lock_fn"] for r in records),
        "clarification": {"precision": _rate(sum(r["clarify_gold"] for r in cp), len(cp)),
                          "recall": _rate(sum(r["clarify_pred"] for r in cg), len(cg)),
                          "gold": len(cg), "predicted": len(cp)},
        "exact_by_category": {k: {"acc": _rate(sum(v), len(v)), "n": len(v)} for k, v in sorted(by_cat.items())},
        "status_counts": dict(sorted(_count(r.get("status", "?") for r in records).items())),
        "fallbacks": sum(1 for r in records if r.get("fallback")),
        "cost": {
            "llm_calls": sum(c.get("llm_calls", 0) for c in costs),
            "llm_calls_cached": sum(c.get("cached", 0) for c in costs),
            "tokens": sum(c.get("tokens", 0) for c in costs),
            "tokens_per_turn": round(statistics.mean(c.get("tokens", 0) for c in costs), 1),
            "latency_s_per_turn": round(statistics.mean(c.get("latency_s", 0.0) for c in costs), 4),
            "retried_turns": sum(1 for r in records if (r.get("attempts") or 1) > 1),
        },
    }
    return out


def _count(xs: Any) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    for x in xs:
        out[x] += 1
    return out


def paired_bootstrap(a: list[dict[str, Any]], b: list[dict[str, Any]], key: str = "exact", n: int = 2000,
                     seed: int = 5032) -> dict[str, Any]:
    """Difference mean(a[key]) - mean(b[key]) on turns present in both runs,
    with a 95% CI from resampling whole dialogues (base tasks)."""
    idx_b = {(r["task_id"], r["turn"]): r for r in b}
    pairs: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for r in a:
        o = idx_b.get((r["task_id"], r["turn"]))
        if o is not None:
            pairs[r["task_id"]].append((float(r[key]), float(o[key])))
    tasks = sorted(pairs)
    if not tasks:
        return {"n_dialogues": 0}

    def diff(sample: list[str]) -> float:
        xs = [x for t in sample for x in pairs[t]]
        return sum(x - y for x, y in xs) / len(xs)

    rng = random.Random(seed)
    boots = sorted(diff([rng.choice(tasks) for _ in tasks]) for _ in range(n))
    a_only = sum(1 for t in tasks for x, y in pairs[t] if x and not y)
    b_only = sum(1 for t in tasks for x, y in pairs[t] if y and not x)
    return {"metric": key, "n_dialogues": len(tasks), "n_turns": sum(len(v) for v in pairs.values()),
            "diff": round(diff(tasks), 4), "ci95": [round(boots[int(0.025 * n)], 4), round(boots[int(0.975 * n)], 4)],
            "a_only_correct": a_only, "b_only_correct": b_only}
