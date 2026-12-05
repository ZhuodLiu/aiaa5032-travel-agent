"""The harness (module D): one request turn as a LangGraph state graph.

    parse(A) -> retrieve(B) -> solve(C) -> validate(D) -> decide(D) -> finish
                                 ^    \\________________________/ |
                                 |      (infeasible: skip validate)|
                                 +------ expand(B) <---------------+
                                 +------ repair / widen <----------+

Modules are plain objects built from a config; only this file knows about
LangGraph. Cross-turn state (constraints, candidates, accepted plan, history)
lives in the graph state and is checkpointed per session, so any step can be
inspected, replayed or forked (LangGraph time travel). Every step is also
written to a hash-chained trace before the next step acts on it.
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel

from common.config import load_config
from common.db import TravelDB
from common.llm import LLMClient
from common.trace import Tracer
from contracts import schemas
from contracts.interfaces import TaskContext
from contracts.registry import build
from contracts.schemas import (
    BudgetState,
    CandidateSet,
    ConstraintDelta,
    ConstraintUpdate,
    ExpansionTarget,
    NextAction,
    Plan,
    RepairScope,
    RequestSpec,
    SolveResult,
    TurnResult,
    ValidationReport,
)
from modules.d_harness.explicit_revision import recover_explicit_revision
from modules.d_harness.lodging_revision import recover_lodging_revision
from modules.d_harness.policy import DEFAULT_FEATURES, initial_scope_level
from modules.d_harness.revision_guard import revision_guard

ROOT = Path(__file__).resolve().parents[2]
# constraint types whose change alters retrieval filters (budget, locks and
# exclusions are enforced by the planner on the existing candidates)
FILTER_TYPES = {"transportation", "house_rule", "room_type", "cuisine"}

# Checkpoints hold our contract models; allow exactly those to be deserialized.
_CONTRACT_TYPES = [
    ("contracts.schemas", name)
    for name, obj in vars(schemas).items()
    if isinstance(obj, type) and issubclass(obj, BaseModel) and obj.__module__ == "contracts.schemas"
]


class HarnessState(TypedDict, total=False):
    turn: int
    user_message: str
    turn_meta: dict[str, Any]
    history: list[dict[str, str]]
    spec: RequestSpec | None
    delta: ConstraintDelta | None
    pending_update: ConstraintUpdate | None
    pending_hotel_request: str | None
    candidates: CandidateSet | None
    accepted_plan: Plan | None
    plan: Plan | None
    solve: SolveResult | None
    validation: ValidationReport | None
    scope_level: int
    budget: BudgetState
    broad_done: bool
    action: NextAction | None
    turn_started: float
    result: TurnResult | None
    decisions: list[dict[str, Any]]  # per-turn log of policy decisions (who chose, vetoes, guards)


class Harness:
    """Builds the modules named in a config once and hands out sessions
    (one session = one task / dialogue)."""

    def __init__(
        self,
        config: str | Path | dict[str, Any] = "full",
        db: TravelDB | None = None,
        llm: LLMClient | None = None,
        trace_dir: str | Path | None = None,
        run_id: str | None = None,
    ):
        self.cfg = config if isinstance(config, dict) else load_config(config)
        self.features = {**DEFAULT_FEATURES, **self.cfg.get("features", {})}
        self.db = db or TravelDB()
        self.llm = llm or LLMClient.from_config(self.cfg.get("llm"))
        self.run_id = run_id or f"{time.strftime('%Y%m%d-%H%M%S')}-{self.cfg.get('name', 'run')}"
        self.trace_dir = Path(trace_dir or ROOT / "runs" / "traces") / self.run_id
        mods, params = self.cfg["modules"], self.cfg.get("params", {})
        shared = {"db": self.db, "llm": self.llm}
        self.a = build("constraint_manager", mods["constraint_manager"], **shared, **params.get("constraint_manager", {}))
        self.b = build("retriever", mods["retriever"], **shared, **params.get("retriever", {}))
        self.c = build("planner", mods["planner"], **shared, **params.get("planner", {}))
        self.d = build("validator", mods["validator"], **shared, **params.get("validator", {}))
        self.policy = build("policy", mods["policy"], features=self.features, **shared, **params.get("policy", {}))
        self.k = int(params.get("retriever", {}).get("k", 20))
        self.checkpointer = InMemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=_CONTRACT_TYPES))

    def session(self, task_id: str, meta: dict[str, Any] | None = None) -> Session:
        return Session(self, task_id, meta or {})


class Session:
    def __init__(self, harness: Harness, task_id: str, meta: dict[str, Any]):
        self.h, self.task_id, self.meta = harness, task_id, meta
        self.thread_id = f"{harness.run_id}:{task_id}:{uuid.uuid4().hex[:8]}"
        path = harness.trace_dir / f"{task_id}.jsonl"
        n = 1
        while path.exists():
            n += 1
            path = harness.trace_dir / f"{task_id}-{n}.jsonl"
        self.trace_path = path
        self.tracer = Tracer(path, run_id=harness.run_id)
        self.results: list[TurnResult] = []
        self.graph = self._compile()

    # ------------------------------------------------------------- public
    @property
    def config(self) -> dict[str, Any]:
        return {"configurable": {"thread_id": self.thread_id}, "recursion_limit": 200}

    def handle_turn(self, user_message: str, meta: dict[str, Any] | None = None) -> TurnResult:
        out = self.graph.invoke({"user_message": user_message, "turn_meta": meta or {}}, self.config)
        result: TurnResult = out["result"]
        self.results.append(result)
        return result

    def state(self) -> dict[str, Any]:
        return self.graph.get_state(self.config).values

    @property
    def accepted_plan(self) -> Plan | None:
        return self.state().get("accepted_plan")

    # -------------------------------------------------------------- graph
    def _compile(self) -> Any:
        g = StateGraph(HarnessState)
        for name in ("parse", "retrieve", "solve", "validate", "decide", "expand", "finish"):
            g.add_node(name, getattr(self, f"_{name}"))
        g.add_edge(START, "parse")
        if self.h.features.get("revision_guard"):
            g.add_node("revision_guard", self._revision_guard)
            g.add_conditional_edges(
                "parse", lambda s: "revision_guard" if s.get("pending_update") else self._after_parse(s),
                ["revision_guard", "retrieve", "finish"],
            )
            g.add_conditional_edges("revision_guard", self._after_parse, ["retrieve", "finish"])
        else:
            g.add_conditional_edges("parse", self._after_parse, ["retrieve", "finish"])
        g.add_edge("retrieve", "solve")
        g.add_conditional_edges("solve", self._after_solve, ["validate", "decide"])
        g.add_edge("validate", "decide")
        g.add_conditional_edges("decide", self._after_decide, ["solve", "expand", "finish"])
        g.add_edge("expand", "solve")
        g.add_edge("finish", END)
        return g.compile(checkpointer=self.h.checkpointer)

    @staticmethod
    def _after_parse(s: HarnessState) -> str:
        a = s.get("action")
        return "finish" if a is not None and a.action == "clarify" else "retrieve"

    @staticmethod
    def _after_solve(s: HarnessState) -> str:
        sr = s["solve"]
        return "validate" if sr is not None and sr.status == "feasible" and sr.plan is not None else "decide"

    @staticmethod
    def _after_decide(s: HarnessState) -> str:
        a = s["action"].action  # type: ignore[union-attr]
        if a in ("call_c_solve", "call_c_repair"):
            return "solve"
        return "expand" if a == "call_b_expand" else "finish"

    # -------------------------------------------------------------- nodes
    @contextmanager
    def _measure_node(self, budget: BudgetState, started: float) -> Iterator[None]:
        """Charge one node to its own turn or replay branch."""
        with self.h.llm.measure_usage() as usage:
            yield
        budget.llm_calls += usage.calls
        budget.llm_tokens += usage.prompt_tokens + usage.completion_tokens
        budget.llm_cost_usd += usage.cost_usd
        budget.elapsed_s = round(time.time() - started, 3)

    def _parse(self, s: HarnessState) -> dict[str, Any]:
        started = time.time()
        turn = s.get("turn", -1) + 1
        budget = BudgetState(**self.h.cfg.get("budget", {}))
        accepted = s.get("accepted_plan")
        ctx = TaskContext(task_id=self.task_id, turn=turn, history=list(s.get("history", [])), plan=accepted,
                          meta={**self.meta, **(s.get("turn_meta") or {})})
        message = self._request_for_a(s)
        with self._measure_node(budget, started):
            upd = self.h.a.update(message, s.get("spec"), ctx)
        budget.tool_calls += 1
        resumed = {"resumed_request": s["pending_hotel_request"]} if message != s["user_message"] else {}
        self.tracer.event("parse", turn=turn, user_message=s["user_message"], spec=upd.spec, delta=upd.delta, **resumed)
        action = None
        if upd.spec.ambiguities:
            action = NextAction(action="clarify", reason="the request is ambiguous",
                                params={"questions": upd.spec.ambiguities})
        # A's proposed revision is visible in the parse trace. Keep the committed
        # state available until D either accepts the change or asks the user.
        if self.h.features.get("revision_guard") and turn > 0 and s.get("spec") is not None:
            revision = {"pending_update": upd}
        else:
            revision = {"spec": upd.spec, "delta": upd.delta}
        return {
            **revision, "turn": turn, "turn_started": started, "budget": budget,
            "solve": None, "validation": None, "plan": None, "broad_done": False, "action": action, "result": None,
            "decisions": [],
            "scope_level": initial_scope_level(accepted is not None, self.h.features),
            "history": [*s.get("history", []), {"role": "user", "text": s["user_message"]}],
        }

    @staticmethod
    def _request_for_a(s: HarnessState) -> str:
        message = s["user_message"]
        pending = s.get("pending_hotel_request")
        if pending and re.fullmatch(
            r"(?:please )?keep (?:my |the |our |this |that )?(?:hotel|accommodation)(?: (?:locked|unchanged))?"
            r"|(?:请)?(?:保留|锁定)(?:原来(?:的)?|原有(?:的)?|这家)?(?:酒店|住宿)(?:不变)?",
            message.strip().strip(".!?。！？").strip(), re.IGNORECASE,
        ):
            # D rolled back the entire proposal. Give A both actual user statements
            # so confirming the hotel also preserves the other requested edits.
            return pending + "\n" + message
        return message

    def _revision_guard(self, s: HarnessState) -> dict[str, Any]:
        previous, proposal = s["spec"], s["pending_update"]
        assert previous is not None and proposal is not None
        request = self._request_for_a(s)
        plan, history = s.get("accepted_plan"), s["history"][:-1]
        precise = self.h.features.get("precise_revisions", False)
        issue = revision_guard(request, previous, proposal, plan, history, precise=precise)
        original_version = proposal.spec.constraint_version
        action = s.get("action")
        reason = "a_requested_clarification" if action else "accepted"
        trace_detail = {}
        if precise:
            # Lodging revisions can be silently mis-scoped by A even when A is
            # ready to proceed. Other replays address an existing question.
            replay = recover_lodging_revision(request, previous, proposal, plan)
            if replay is None and (issue or action):
                replay = recover_explicit_revision(request, previous, proposal, plan)
            if replay is not None and not replay.spec.ambiguities and not revision_guard(
                request, previous, replay, plan, history, precise=True
            ):
                trace_detail = {"original_reason": issue[0] if issue else reason,
                                "replayed_ops": replay.extras.get("ops", []),
                                "recovery": replay.extras.get("recovery")}
                proposal, action, issue = replay, None, None
                reason = "explicit_revision_recovered"
            elif not issue and not action:
                # Only the scoped interpreter above can alter a confirmed
                # lodging obligation independently of the total trip budget.
                for rule in previous.active(hard=True):
                    if rule.type in {"lodging_budget", "same_accommodation"} and not any(
                        current.value == rule.value for current in proposal.spec.active(rule.type, hard=True)
                    ):
                        question = ("请确认是否要修改之前的住宿要求。" if re.search(r"[\u3400-\u9fff]", request)
                                    else "Should I change the previously confirmed lodging requirement?")
                        issue = ("unconfirmed_lodging_change", question)
                        break
        change = {"pending_update": None, "pending_hotel_request": None,
                  "spec": proposal.spec, "delta": proposal.delta, "action": action}
        if precise and action and not issue and previous.trip.dest:
            # Clarification is a question, not a partial commit.
            change.update(spec=previous.model_copy(update={"turn": s["turn"], "ambiguities": action.params["questions"]}),
                          delta=ConstraintDelta())
        if issue:
            reason, question = issue
            questions = [question]
            committed = previous.model_copy(update={"turn": s["turn"], "ambiguities": questions})
            action = NextAction(action="clarify", reason=reason, params={"questions": questions, "guard": reason})
            change.update(spec=committed, delta=ConstraintDelta(), action=action,
                          decisions=[{"action": "clarify", "by": "revision_guard", "guard": reason}])
            if reason == "unconfirmed_unlock":
                new_locks = proposal.spec.locks()
                affected = {k.split(".")[-1] for k, v in previous.locks().items() if new_locks.get(k) != v}
                if affected == {"accommodation"}:
                    change["pending_hotel_request"] = (
                        s["pending_hotel_request"] if request != s["user_message"] else s["user_message"]
                    )
        self.tracer.event("revision_guard", turn=s["turn"], reason=reason,
                          action="clarify" if action else "proceed",
                          questions=action.params["questions"] if action else [],
                          proposed_version=original_version, committed_version=change["spec"].constraint_version,
                          **trace_detail)
        return change

    def _retrieve(self, s: HarnessState) -> dict[str, Any]:
        spec, delta, cand = s["spec"], s["delta"], s.get("candidates")
        assert spec is not None and delta is not None
        touched = set(delta.added + delta.removed + delta.modified)
        if cand is not None and not any(c.type in FILTER_TYPES for c in spec.constraints if c.id in touched):
            # An exhausted set may support a database-wide infeasibility claim.
            # Refresh its coverage even for configurations that otherwise reuse candidates.
            certify_coverage = self.h.c.capabilities.exact and bool(cand.pools) and all(
                pool.exhausted for pool in cand.pools.values()
            )
            if cand.constraint_version != spec.constraint_version and (
                self.h.features.get("revalidate_candidates") or certify_coverage
            ):
                b = s["budget"].model_copy()
                b.tool_calls += 1
                with self._measure_node(b, s["turn_started"]):
                    cand = self.h.b.expand(spec, cand, [])
                self.tracer.event("retrieve", reused=True, revalidated=True, candidates=cand)
                return {"candidates": cand, "budget": b}
            self.tracer.event("retrieve", reused=True, candidate_version=cand.candidate_version)
            return {}
        b = s["budget"].model_copy()
        b.tool_calls += 1
        with self._measure_node(b, s["turn_started"]):
            cand = self.h.b.retrieve(spec, self.h.k)
        self.tracer.event("retrieve", reused=False, candidates=cand)
        return {"candidates": cand, "budget": b}

    def _solve(self, s: HarnessState) -> dict[str, Any]:
        a = s.get("action")
        params = a.params if a is not None and a.action in ("call_c_solve", "call_c_repair") else {}
        base = s.get("plan") if params.get("base") == "current" else s.get("accepted_plan")
        level = 0 if base is None else int(params.get("level", s.get("scope_level", 0)))
        scope = RepairScope(level=level, editable_slots=params.get("editable_slots"),
                            feedback=params.get("feedback", []))
        b = s["budget"].model_copy()
        b.tool_calls += 1
        if params.get("base") == "current":  # validation-driven repair
            b.repair_rounds += 1
        with self._measure_node(b, s["turn_started"]):
            sr = self.h.c.solve(s["spec"], s["candidates"], base, scope, b.solver_time_limit_s)
        self.tracer.event("solve", scope=scope, base_plan_version=base.plan_version if base else None,
                          status=sr.status, total_cost=sr.total_cost, changed_slots=sr.changed_slots,
                          conflict=sr.conflict, message=sr.message, solver_time_ms=sr.solver_time_ms, plan=sr.plan)
        return {"solve": sr, "plan": sr.plan, "validation": None, "scope_level": level, "budget": b}

    def _validate(self, s: HarnessState) -> dict[str, Any]:
        b = s["budget"].model_copy()
        with self._measure_node(b, s["turn_started"]):
            vr = self.h.d.validate(s["spec"], s["plan"], s.get("accepted_plan"))
        self.tracer.event("validate", plan_version=vr.plan_version, verdict=vr.verdict,
                          recomputed_cost=vr.recomputed_cost, violated_slots=vr.violated_slots,
                          problems=[c for c in vr.checks if c.status != "pass"])
        return {"validation": vr, "budget": b}

    def decision_view(self, s: HarnessState, budget: BudgetState) -> dict[str, Any]:
        return {
            "budget": budget, "spec": s.get("spec"), "candidates": s.get("candidates"), "solve": s.get("solve"),
            "validation": s.get("validation"), "scope_level": s.get("scope_level", 0),
            "has_prev": s.get("accepted_plan") is not None, "broad_done": s.get("broad_done", False),
            "planner_exact": self.h.c.capabilities.exact,
        }

    def _decide(self, s: HarnessState) -> dict[str, Any]:
        b = s["budget"].model_copy()
        b.elapsed_s = round(time.time() - s["turn_started"], 3)
        with self._measure_node(b, s["turn_started"]):
            proposal = self.h.policy.decide(self.decision_view(s, b))
        action = self._guard(proposal, b, s)
        self.tracer.event("decide", action=action, budget=b)
        decision = {"action": action.action, **action.params.get("policy", {})}
        if "guard" in action.params:
            decision["guard"] = action.params["guard"]
        return {"action": action, "budget": b, "decisions": [*s.get("decisions", []), decision]}

    @staticmethod
    def _guard(a: NextAction, b: BudgetState, s: HarnessState) -> NextAction:
        """The global budget and basic sanity hold whatever the policy returns (principle P3)."""
        why = None
        if b.exhausted() is not None and a.action not in ("finish_success", "finish_failure", "clarify"):
            why = f"budget exhausted ({b.exhausted()})"
        elif a.action == "call_b_expand" and (b.expansions >= b.max_expansions or not a.params.get("targets")):
            why = "no expansion available"
        elif a.action == "call_c_repair" and a.params.get("base") == "current" and b.repair_rounds >= b.max_repair_rounds:
            why = "no repair round left"
        elif a.action == "finish_success" and s.get("plan") is None:
            why = "no plan to return"
        if why is None:
            return a
        return NextAction(action="finish_failure", reason=f"harness guard: {why} (policy chose {a.action})",
                          params={"kind": "guard", "guard": why, "policy": a.params.get("policy", {})})

    def _expand(self, s: HarnessState) -> dict[str, Any]:
        params = s["action"].params  # type: ignore[union-attr]
        targets = [ExpansionTarget(**t) for t in params["targets"]]
        b = s["budget"].model_copy()
        b.tool_calls += 1
        b.expansions += 1
        before = len(s["candidates"].expansions)  # type: ignore[union-attr]
        with self._measure_node(b, s["turn_started"]):
            cand = self.h.b.expand(s["spec"], s["candidates"], targets)
        pages = cand.expansions[before:]
        added: dict[str, list[str]] = {}
        for page in pages:
            added.setdefault(page.target.pool_key, []).extend(page.added_ids)
        self.tracer.event("expand", broad=params.get("broad", False), targets=targets, pages=pages, added=added)
        has_prev = s.get("accepted_plan") is not None
        level = initial_scope_level(has_prev, self.h.features)  # local-first again on the larger pool
        nxt = NextAction(action="call_c_repair" if has_prev else "call_c_solve",
                         reason="re-solve with the expanded candidates", params={"base": "accepted", "level": level})
        return {"candidates": cand, "budget": b, "action": nxt, "scope_level": level,
                "broad_done": s.get("broad_done", False) or bool(params.get("broad"))}

    def _finish(self, s: HarnessState) -> dict[str, Any]:
        a = s["action"]
        assert a is not None
        b = s["budget"].model_copy()
        b.elapsed_s = round(time.time() - s["turn_started"], 3)
        accepted = s.get("accepted_plan")
        decisions = s.get("decisions", [])
        policy_stats = {
            "decisions": len(decisions),
            "llm": sum(d.get("by") == "llm" for d in decisions),
            "illegal": sum(bool(d.get("illegal")) for d in decisions),
            "vetoed": sum("vetoed" in d for d in decisions),
            "guarded": sum("guard" in d for d in decisions),
        }
        common = {"task_id": self.task_id, "turn": s["turn"], "spec": s.get("spec"), "budget": b,
                  "trace_path": str(self.tracer.path)}
        if a.action == "finish_success":
            plan, vr = s["plan"], s["validation"]
            assert plan is not None and vr is not None, "the guard only lets finish_success through with a plan"
            changed = plan.changed_slots(accepted)
            if vr.verdict == "pass":
                msg = f"Plan ready: total ${vr.recomputed_cost}."
            else:  # released without passing validation (baseline without release gate, or an LLM policy)
                msg = f"Plan returned without passing validation ({vr.verdict})."
            if accepted is not None:
                msg += f" Changed {len(changed)} slot(s): {', '.join(changed) or 'none'}."
            res = TurnResult(outcome="success", plan=plan, validation=vr, changed_slots=changed, message=msg, **common,
                             extras={"released_unverified": vr.verdict != "pass", "policy": policy_stats})
            accepted = plan
        elif a.action == "clarify":
            questions = a.params.get("questions", [])
            res = TurnResult(outcome="clarify", questions=questions,
                             message=" ".join(questions) or "I need a clarification before planning.", **common,
                             extras={"policy": policy_stats})
        else:
            extras = {k: v for k, v in a.params.items() if k in ("kind", "proved", "conflict", "scope_level",
                                                                   "violated_slots", "guard")}
            res = TurnResult(outcome="failure", validation=s.get("validation"), message=a.reason, **common,
                             extras={**extras, "policy": policy_stats})
        self.tracer.event("finish", outcome=res.outcome, message=res.message, changed_slots=res.changed_slots,
                          budget=b, extras=res.extras)
        return {"result": res, "accepted_plan": accepted, "budget": b,
                "history": [*s["history"], {"role": "assistant", "text": res.message}]}
