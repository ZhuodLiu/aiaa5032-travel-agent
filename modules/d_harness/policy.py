"""Orchestration policies (module D).

* ``policy:rules``  - proposal Table 5 as code; feature flags give the baselines
  and ablations (B0, B1, B2, Global-Stable, fixed workflow; see configs/).
* ``policy:llm``    - the team's LLM picks the next action from the full action
  menu and its choice is executed as given (illegal choices are recorded).
* ``policy:hybrid`` - the LLM proposes; a proposal that is illegal in the
  current state is vetoed and the rule policy decides instead.

Policies are pure functions of the harness state view. The harness enforces
the global budget itself, whatever the policy returns.
"""

from __future__ import annotations

import json
from typing import Any

from common.llm import LLMClient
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
    "release_gate": True,  # False = return the plan even if it fails validation (B0/B1 baselines)
}

MENU = {
    "finish_success": "return the current plan to the user",
    "finish_failure": "stop and tell the user that no acceptable plan was found",
    "call_c_repair": "ask the planner to fix the reported violations, or to widen the editable scope "
                     "after an infeasible repair",
    "call_b_expand": "ask retrieval for more (cheaper first) candidates in some pools, then re-solve",
}


def initial_scope_level(has_prev: bool, features: dict[str, bool]) -> int:
    if not has_prev:
        return 0
    if features["local_repair"]:
        return 1
    return 3 if features["min_change_objective"] else 0


def failure(kind: str, reason: str, **params: Any) -> NextAction:
    return NextAction(action="finish_failure", reason=reason, params={"kind": kind, **params})


def open_pools(s: dict[str, Any]) -> list[str]:
    cand: CandidateSet | None = s.get("candidates")
    return [k for k, p in cand.pools.items() if not p.exhausted] if cand else []


def feedback_lines(vr: ValidationReport) -> list[str]:
    out = []
    for c in vr.failures():
        line = f"{c.slot or 'plan'}: {c.check} failed"
        if c.actual is not None or c.expected is not None:
            line += f" (actual {c.actual}, expected {c.expected})"
        if c.message:
            line += f" - {c.message}"
        out.append(line)
    return out


def legal_actions(s: dict[str, Any], f: dict[str, bool]) -> list[str]:
    """Actions that are allowed in the current state (the hybrid policy's guard)."""
    f = {**DEFAULT_FEATURES, **f}
    b: BudgetState = s["budget"]
    sr: SolveResult | None = s.get("solve")
    vr: ValidationReport | None = s.get("validation")
    if b.exhausted() is not None:
        return ["finish_failure"]
    if sr is None:
        return ["call_c_solve"]
    acts = ["finish_failure"]
    if sr.status == "feasible" and vr is not None:
        if vr.verdict == "violation" and f["validation_feedback"] and b.repair_rounds < b.max_repair_rounds:
            acts.insert(0, "call_c_repair")
        if vr.verdict == "pass" or not f["release_gate"]:
            acts.insert(0, "finish_success")
    elif sr.status == "infeasible" and f["validation_feedback"]:
        level = s.get("scope_level", 0)
        if s.get("has_prev") and f["local_repair"] and 1 <= level < 3:
            acts.insert(0, "call_c_repair")
        can_expand = f["targeted_expansion"] or (f["broad_expansion"] and not s.get("broad_done"))
        if can_expand and b.expansions < b.max_expansions and open_pools(s):
            acts.insert(0, "call_b_expand")
    return acts


def repair_action(s: dict[str, Any]) -> NextAction | None:
    sr: SolveResult | None = s.get("solve")
    vr: ValidationReport | None = s.get("validation")
    level = s.get("scope_level", 0)
    if sr is not None and sr.status == "feasible" and vr is not None and vr.verdict == "violation":
        return NextAction(action="call_c_repair", reason=f"repair {len(vr.violated_slots)} violating slot(s)",
                          params={"base": "current", "level": max(level, 1), "editable_slots": vr.violated_slots,
                                  "feedback": feedback_lines(vr)})
    if sr is not None and sr.status == "infeasible" and s.get("has_prev") and level < 3:
        return NextAction(action="call_c_repair", reason=f"infeasible within level-{level} scope; widen",
                          params={"base": "accepted", "level": max(level, 0) + 1})
    return None


def expand_action(s: dict[str, Any], keys: list[str], broad: bool, k: int) -> NextAction:
    sr: SolveResult | None = s.get("solve")
    reason = (sr.conflict.message if sr and sr.conflict else sr.message if sr else "") or "more candidates"
    targets = [ExpansionTarget(pool_key=key, reason=reason, hint={"order": "price"}, k=k) for key in keys]
    return NextAction(action="call_b_expand", reason=f"{'broad' if broad else 'targeted'} expansion of {keys}",
                      params={"targets": [t.model_dump() for t in targets], "broad": broad})


def scoped_failure(s: dict[str, Any]) -> NextAction:
    """Failure report that states how far the conclusion reaches (principle P5)."""
    sr: SolveResult | None = s.get("solve")
    vr: ValidationReport | None = s.get("validation")
    b: BudgetState = s["budget"]
    if (why := b.exhausted()) is not None:
        return failure("budget_exhausted", f"execution budget exhausted ({why}); no plan found. "
                       "This is not evidence that the request is infeasible.")
    if sr is None:
        return failure("no_plan", "stopped before any plan was produced")
    if sr.status == "feasible":
        verdict = vr.verdict if vr else "unvalidated"
        return failure("rejected", f"the last plan was not accepted (validation: {verdict})",
                       violated_slots=vr.violated_slots if vr else [])
    if sr.status in ("timeout", "unknown"):
        return failure("solver_timeout", f"solver returned {sr.status}: {sr.message}")
    if sr.status == "error":
        return failure("solver_error", f"solver error: {sr.message}")
    cand: CandidateSet = s["candidates"]
    level = s.get("scope_level", 0)
    spec = s.get("spec")
    # C's conflict keys guide retrieval. They are not a certificate that every
    # other pool is irrelevant to feasibility.
    required = set(cand.pools)
    if sr.conflict is not None:
        required.update(sr.conflict.pool_keys)
    if spec is not None:
        required.update({"flight:out", "flight:back", f"restaurant:{spec.trip.dest}",
                         f"attraction:{spec.trip.dest}", f"accommodation:{spec.trip.dest}"})
    missing = sorted(required.difference(cand.pools))
    incomplete = sorted(key for key, pool in cand.pools.items()
                        if not pool.exhausted or pool.total_matching != len(set(pool.ids)))
    current = spec is not None and (cand.task_id, cand.constraint_version) == (spec.task_id, spec.constraint_version)
    covered = current and bool(required) and not missing and not incomplete
    unrestricted = sr.scope.level == level and level in (0, 3) and not sr.scope.frozen_slots
    proved = bool(s.get("planner_exact")) and unrestricted and covered
    scope = "all unlocked slots" if level in (0, 3) else f"level-{level} repair scope"
    if proved:
        reason = f"no feasible plan exists in the database under the encoded constraints ({sr.message})"
    elif covered:
        reason = f"no plan found in the exhausted pools with the current planner and repair scope ({sr.message})"
    else:
        reason = (f"no feasible plan within the retrieved candidates and {scope} ({sr.message}); "
                  f"candidate coverage: incomplete={incomplete}, missing={missing}, current={current}")
    return failure("infeasible", reason, proved=proved, scope_level=level,
                   conflict=sr.conflict.model_dump() if sr.conflict else None)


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

        if b.exhausted() is not None:
            return scoped_failure(s)
        if sr is None:
            return NextAction(action="call_c_solve", reason="no plan yet", params={"level": level})

        if sr.status == "feasible":
            assert vr is not None, "the graph validates every feasible plan before deciding"
            if vr.verdict == "pass":
                return NextAction(action="finish_success", reason="validator passed the plan")
            if not f["release_gate"] and (not f["validation_feedback"] or vr.verdict == "insufficient_info"
                                          or b.repair_rounds >= b.max_repair_rounds):
                return NextAction(action="finish_success", reason=f"release without a passing validation "
                                  f"({vr.verdict}); release gate disabled", params={"released_unverified": True})
            if not f["validation_feedback"]:
                return failure("fixed_workflow", f"plan failed validation ({vr.verdict}); feedback disabled")
            if vr.verdict == "insufficient_info":
                unknown = [c.check for c in vr.checks if c.status == "unknown"]
                return failure("insufficient_info", f"cannot verify the plan: {unknown}")
            if b.repair_rounds >= b.max_repair_rounds:
                return failure("repair_rounds", f"still violating after {b.repair_rounds} repair rounds",
                               violated_slots=vr.violated_slots)
            action = repair_action(s)
            assert action is not None
            return action

        if sr.status == "infeasible":
            if not f["validation_feedback"]:
                return failure("fixed_workflow", f"solver found no plan: {sr.message}")
            if s.get("has_prev") and f["local_repair"] and 1 <= level < 3:
                action = repair_action(s)
                assert action is not None
                return action
            if b.expansions < b.max_expansions:
                action = self._expansion(s, sr)
                if action is not None:
                    return action
        return scoped_failure(s)

    def _expansion(self, s: dict[str, Any], sr: SolveResult) -> NextAction | None:
        pools = open_pools(s)
        clues = [key for key in (sr.conflict.pool_keys if sr.conflict else []) if key in pools]
        if self.features["targeted_expansion"] and clues:
            return expand_action(s, clues, broad=False, k=self.expansion_k)
        if self.features["broad_expansion"] and not s.get("broad_done") and pools:
            return expand_action(s, pools, broad=True, k=self.expansion_k)
        return None


POLICY_SYSTEM = (
    "You control a travel-planning agent. The agent has three tools: retrieval (B) finds candidate "
    "flights, restaurants, attractions and hotels; the planner (C) builds or repairs an itinerary; an "
    "independent validator (D) checks every plan against the database. Choose the single best next "
    "action for the current state. Reply with one JSON object only."
)


def render_state(s: dict[str, Any]) -> str:
    spec = s.get("spec")
    b: BudgetState = s["budget"]
    sr: SolveResult | None = s.get("solve")
    vr: ValidationReport | None = s.get("validation")
    lines = []
    if spec is not None:
        t = spec.trip
        cons = "; ".join(f"{c.type}={json.dumps(c.value)}" for c in spec.active(hard=True))
        lines.append(f"Request: {t.org} -> {t.dest}, {t.days} days, {t.people_number} people. Constraints: {cons}")
    lines.append(f"A previously accepted plan exists: {'yes' if s.get('has_prev') else 'no'}")
    if sr is not None:
        conflict = f"; conflict pools {sr.conflict.pool_keys}" if sr.conflict else ""
        lines.append(f"Planner result: {sr.status}. {sr.message}{conflict}")
    if vr is not None:
        lines.append(f"Validation: {vr.verdict}")
        lines += [f"  - {x}" for x in feedback_lines(vr)[:12]]
    lines.append(f"Repair scope level: {s.get('scope_level', 0)} (1 = directly affected slots, 2 = plus "
                 "dependent slots, 3 = all unlocked slots)")
    cand: CandidateSet | None = s.get("candidates")
    if cand is not None:
        pools = ", ".join(f"{k} {len(p.ids)}/{p.total_matching} {'exhausted' if p.exhausted else 'open'}"
                          for k, p in cand.pools.items())
        lines.append(f"Candidate pools: {pools}")
    lines.append(f"Budget used: tool calls {b.tool_calls}/{b.max_tool_calls}, repair rounds "
                 f"{b.repair_rounds}/{b.max_repair_rounds}, expansions {b.expansions}/{b.max_expansions}, "
                 f"time {b.elapsed_s:.1f}/{b.max_elapsed_s:.0f} s")
    return "\n".join(lines)


@register("policy", "llm")
class LLMPolicy:
    capabilities = Capabilities(name="llm", uses_llm=True)

    def __init__(self, llm: LLMClient, features: dict[str, bool] | None = None, expansion_k: int = 10,
                 max_tokens: int = 300, prompt_suffix: str = "", **_: Any):
        self.llm = llm
        self.features = {**DEFAULT_FEATURES, **(features or {})}
        self.expansion_k = expansion_k
        self.max_tokens = max_tokens
        self.system_prompt = POLICY_SYSTEM + ("\n\n" + prompt_suffix if prompt_suffix else "")

    def decide(self, s: dict[str, Any]) -> NextAction:
        legal = legal_actions(s, self.features)
        if len(legal) == 1:  # forced move: no model call
            action = self._build(legal[0], s, None)
            action.params["policy"] = {"by": "forced"}
            return action
        menu = "\n".join(f"- {name}: {desc}" for name, desc in MENU.items())
        user = (f"{render_state(s)}\n\nActions:\n{menu}\n\nReply as JSON: "
                '{"action": "<one action name>", "pools": ["<pool key>", ...] (only for call_b_expand), '
                '"reason": "<one sentence>"}')
        try:
            resp = self.llm.chat([{"role": "system", "content": self.system_prompt}, {"role": "user", "content": user}],
                                 json_mode=True, max_tokens=self.max_tokens, tag="policy")
            choice = resp.json()
            name = str(choice.get("action", "")).strip()
        except Exception as e:  # unusable reply: counted as an illegal decision
            action = failure("policy_error", f"LLM policy reply unusable: {type(e).__name__}")
            action.params["policy"] = {"by": "llm", "illegal": True, "proposed": None}
            return action
        if name not in MENU:
            action = failure("policy_error", f"LLM policy chose an unknown action {name!r}")
        else:
            action = self._build(name, s, choice.get("pools"))
        action.params["policy"] = {"by": "llm", "proposed": name, "illegal": name not in legal,
                                   "reason": str(choice.get("reason", ""))[:300]}
        return action

    def _build(self, name: str, s: dict[str, Any], pools: Any) -> NextAction:
        if name == "call_c_solve":
            return NextAction(action="call_c_solve", reason="no plan yet", params={"level": s.get("scope_level", 0)})
        if name == "finish_success":
            return NextAction(action="finish_success", reason="policy returns the plan")
        if name == "finish_failure":
            return scoped_failure(s)
        if name == "call_c_repair":
            return repair_action(s) or NextAction(action="call_c_repair", reason="policy asks for a full repair",
                                                  params={"base": "accepted", "level": 3})
        available = open_pools(s)
        chosen = [p for p in pools if p in available] if isinstance(pools, list) else []
        sr: SolveResult | None = s.get("solve")
        clues = [k for k in (sr.conflict.pool_keys if sr and sr.conflict else []) if k in available]
        return expand_action(s, chosen or clues or available, broad=not (chosen or clues), k=self.expansion_k)


@register("policy", "hybrid")
class HybridPolicy:
    """LLM proposals guarded by the legal-action check; vetoes fall back to the rules."""

    capabilities = Capabilities(name="hybrid", uses_llm=True)

    def __init__(self, llm: LLMClient, features: dict[str, bool] | None = None, expansion_k: int = 10, **kw: Any):
        self.llm_policy = LLMPolicy(llm, features=features, expansion_k=expansion_k, **kw)
        self.rules = RulePolicy(features=features, expansion_k=expansion_k)

    def decide(self, s: dict[str, Any]) -> NextAction:
        proposal = self.llm_policy.decide(s)
        info = proposal.params.get("policy", {})
        if not info.get("illegal"):
            return proposal
        fallback = self.rules.decide(s)
        fallback.params["policy"] = {"by": "rules", "vetoed": info.get("proposed"), "llm_reason": info.get("reason", "")}
        return fallback
