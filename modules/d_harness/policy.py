"""Rule-based orchestration policy (module D): proposal Table 5 as code.

The policy is a pure function of the harness state view; the graph executes
whatever it returns. Feature flags turn the same policy into the baselines
and ablations (B2, Global-Stable, fixed workflow ...), see configs/.
"""

from __future__ import annotations

from typing import Any

from contracts.registry import register
from contracts.schemas import (
    BudgetState,
    CandidateSet,
    Capabilities,
    ExpansionTarget,
    NextAction,
    SolveResult,
    ValidationReport,
)

DEFAULT_FEATURES = {
    "targeted_expansion": True,  # expand only the pools named in the solver's conflict
    "broad_expansion": True,  # one bounded expansion of every open pool when clues are unclear
    "local_repair": True,  # repair from the accepted plan, widening the scope 1 -> 2 -> 3
    "min_change_objective": True,  # without local repair: one level-3 repair (Global-Stable) vs fresh solve (B2)
    "validation_feedback": True,  # False = fixed workflow: A -> B -> C -> D once, no loop
}


def initial_scope_level(has_prev: bool, features: dict[str, bool]) -> int:
    if not has_prev:
        return 0
    if features["local_repair"]:
        return 1
    return 3 if features["min_change_objective"] else 0


def _finish_failure(kind: str, reason: str, **params: Any) -> NextAction:
    return NextAction(action="finish_failure", reason=reason, params={"kind": kind, **params})


@register("policy", "rules")
class RulePolicy:
    capabilities = Capabilities(name="rules")

    def __init__(self, features: dict[str, bool] | None = None, expansion_k: int = 10, **_: Any):
        self.features = {**DEFAULT_FEATURES, **(features or {})}
        self.expansion_k = expansion_k

    def decide(self, s: dict[str, Any]) -> NextAction:
        f = self.features
        b: BudgetState = s["budget"]
        sr: SolveResult | None = s.get("solve")
        vr: ValidationReport | None = s.get("validation")
        level: int = s.get("scope_level", 0)

        if (why := b.exhausted()) is not None:
            return _finish_failure("budget_exhausted", f"execution budget exhausted ({why}); no plan found. "
                                   "This is not evidence that the request is infeasible.")
        if sr is None:
            return NextAction(action="call_c_solve", reason="no plan yet", params={"level": level})

        if sr.status == "feasible":
            assert vr is not None, "the graph validates every feasible plan before deciding"
            if vr.verdict == "pass":
                return NextAction(action="finish_success", reason="validator passed the plan")
            if not f["validation_feedback"]:
                return _finish_failure("fixed_workflow", f"plan failed validation ({vr.verdict}); feedback disabled")
            if vr.verdict == "insufficient_info":
                unknown = [c.check for c in vr.checks if c.status == "unknown"]
                return _finish_failure("insufficient_info", f"cannot verify the plan: {unknown}")
            if b.repair_rounds >= b.max_repair_rounds:
                return _finish_failure("repair_rounds", f"still violating after {b.repair_rounds} repair rounds",
                                       violated_slots=vr.violated_slots)
            return NextAction(action="call_c_repair", reason=f"repair {len(vr.violated_slots)} violating slot(s)",
                              params={"base": "current", "level": max(level, 1), "editable_slots": vr.violated_slots})

        if sr.status == "infeasible":
            if not f["validation_feedback"]:
                return _finish_failure("fixed_workflow", f"solver found no plan: {sr.message}")
            if s.get("has_prev") and f["local_repair"] and 1 <= level < 3:
                return NextAction(action="call_c_repair", reason=f"infeasible within level-{level} scope; widen",
                                  params={"base": "accepted", "level": level + 1})
            cand: CandidateSet = s["candidates"]
            open_pools = [k for k, p in cand.pools.items() if not p.exhausted]
            if b.expansions < b.max_expansions:
                clues = [k for k in (sr.conflict.pool_keys if sr.conflict else []) if k in open_pools]
                if f["targeted_expansion"] and clues:
                    return self._expand(clues, sr, broad=False)
                if f["broad_expansion"] and not s.get("broad_done") and open_pools:
                    return self._expand(open_pools, sr, broad=True)
            relevant = sr.conflict.pool_keys if sr.conflict and sr.conflict.pool_keys else list(cand.pools)
            covered = all(cand.pools[k].exhausted for k in relevant if k in cand.pools)
            proved = bool(s.get("planner_exact")) and level in (0, 3) and covered
            scope = "all unlocked slots" if level in (0, 3) else f"level-{level} repair scope"
            if proved:
                reason = f"no feasible plan exists in the database for this request ({sr.message})"
            elif covered:
                reason = (f"no plan found although every relevant candidate pool was searched ({sr.message}); "
                          "the planner is heuristic, so this is not a proof of infeasibility")
            else:
                reason = (f"no feasible plan within the retrieved candidates and {scope} ({sr.message}); "
                          f"pools not searched exhaustively: {open_pools}")
            return _finish_failure("infeasible", reason, proved=proved, scope_level=level,
                                   conflict=sr.conflict.model_dump() if sr.conflict else None)

        if sr.status in ("timeout", "unknown"):
            return _finish_failure("solver_timeout", f"solver returned {sr.status}: {sr.message}")
        return _finish_failure("solver_error", f"solver error: {sr.message}")

    def _expand(self, keys: list[str], sr: SolveResult, broad: bool) -> NextAction:
        reason = sr.conflict.message if sr.conflict else sr.message
        targets = [ExpansionTarget(pool_key=k, reason=reason, hint={"order": "price"}, k=self.expansion_k)
                   for k in keys]
        return NextAction(action="call_b_expand",
                          reason=f"{'broad' if broad else 'targeted'} expansion of {keys}",
                          params={"targets": [t.model_dump() for t in targets], "broad": broad})
