"""Module A implementations (``ConstraintManager.update``).

=================  ==========================================================
registry name      method
=================  ==========================================================
``incremental``    LLM proposes ops for this turn only; the deterministic
                   update layer validates and applies them (the proposed
                   method, proposal A §3.2).
``full_history``   LLM reconstructs the complete state from the whole
                   dialogue every turn (the baseline, proposal A §4.2). The
                   reconstruction is diffed against the previous state into
                   ops and goes through the same update layer, so both
                   methods share schema, vocabulary and validation rules.
``rules``          Pattern-based parser, no LLM (reference point / fallback).
=================  ==========================================================

All three are pure functions of (message, prev, ctx); the harness keeps the
state between turns. Outcomes are reported in the returned update: invalid
or ambiguous turns keep the previous state and put a question in
``spec.ambiguities``; nothing raises.

``ConstraintUpdate.extras`` (documented in modules/a_constraints/README.md):
``status`` (ok | noop | clarify | invalid->clarify), ``ops`` (accepted ops),
``errors``, ``notes``, ``attempts``, ``cost`` {llm_calls, cached, tokens,
latency_s}, ``manager``, ``prompt_version``.
"""

from __future__ import annotations

import ast
import json
import time
from typing import Any

from common.llm import LLMClient
from contracts.interfaces import TaskContext
from contracts.registry import register
from contracts.schemas import Capabilities, ConstraintDelta, ConstraintUpdate, Plan, RequestSpec
from modules.a_constraints import vocab
from modules.a_constraints.ops import normalize_ops
from modules.a_constraints.prompts import FULL_HISTORY_SYSTEM, INCREMENTAL_SYSTEM, PROMPT_VERSION, REPAIR_HINT
from modules.a_constraints.rule_parser import RuleParser
from modules.a_constraints.update import Outcome, apply_ops, trip_incomplete

FALLBACK_QUESTION = ("Sorry, I could not interpret that change reliably. Could you rephrase it, for example "
                     "\"set the budget to $800\" or \"keep the hotel\"?")


def _lit(v: Any) -> Any:
    return ast.literal_eval(v) if isinstance(v, str) else v


def trip_op_from_task(task: dict[str, Any]) -> dict[str, Any]:
    """Gold trip frame from a TravelPlanner row, for controlled experiments
    (``trip_from_task: true``) that isolate constraint tracking."""
    dates = [str(d) for d in _lit(task["date"])]
    return {"op": "set_trip", "org": task["org"], "dest": task["dest"], "days": int(task["days"]), "dates": dates,
            "people_number": int(task["people_number"]),
            "visiting_city_number": int(task.get("visiting_city_number", 1) or 1), "trusted": True}


class _Base:
    name = "base"
    capabilities = Capabilities(name="base")

    def __init__(self, llm: LLMClient | None = None, db: Any = None, require_source: bool = True,
                 unsupported_policy: str = "clarify", trip_from_task: bool = False, max_retries: int = 1,
                 history_window: int = 6, semantic_checks: bool = True, **_: Any):
        self._llm = llm
        self.db = db
        self.require_source = require_source
        self.unsupported_policy = unsupported_policy
        self.trip_from_task = trip_from_task
        self.max_retries = max_retries
        self.history_window = history_window
        self.semantic_checks = semantic_checks

    @property
    def llm(self) -> LLMClient:
        if self._llm is None:  # built lazily so configs construct without an endpoint (contract tests, CI)
            self._llm = LLMClient()
        return self._llm

    # ------------------------------------------------------------------ API
    def update(self, user_message: str, prev: RequestSpec | None, ctx: TaskContext) -> ConstraintUpdate:
        t0 = time.time()
        before = self._llm.stats.as_dict() if self._llm is not None else None
        initial = trip_incomplete(prev)
        message = user_message
        if initial and prev is not None:
            # the frame is still incomplete: read every user message so far as one request
            message = " ".join([*(h["text"] for h in ctx.history if h.get("role") == "user"), user_message])
        outcome, attempts = self._interpret(message, user_message, None if initial else prev, ctx)
        if outcome.status == "invalid":
            outcome = self._fallback(outcome, prev, ctx)
        if initial and prev is not None:
            outcome.spec.constraint_version = prev.constraint_version + 1
        after = self._llm.stats.as_dict() if self._llm is not None else None
        extras = outcome.extras() | {"manager": self.name, "attempts": attempts,
                                     "cost": self._cost(before, after, time.time() - t0)}
        if self.capabilities.uses_llm:
            extras["prompt_version"] = PROMPT_VERSION
        return ConstraintUpdate(spec=outcome.spec, delta=outcome.delta, extras=extras)

    # ---------------------------------------------------------- subclasses
    def _interpret(self, message: str, user_message: str, prev: RequestSpec | None,
                   ctx: TaskContext) -> tuple[Outcome, int]:
        raise NotImplementedError

    # ------------------------------------------------------------- helpers
    def _apply(self, ops: list[dict[str, Any]], message: str, prev: RequestSpec | None, ctx: TaskContext,
               sources: list[str] | None = None) -> Outcome:
        if prev is None and self.trip_from_task and ctx.meta.get("task"):
            ops = [o for o in ops if o["op"] != "set_trip"] + [trip_op_from_task(ctx.meta["task"])]
        return apply_ops(prev, ops, message=message, ctx=ctx, require_source=self.require_source,
                         sources=sources, unsupported_policy=self.unsupported_policy,
                         semantic_checks=self.semantic_checks)  # type: ignore[arg-type]

    def _fallback(self, outcome: Outcome, prev: RequestSpec | None, ctx: TaskContext) -> Outcome:
        """Out of retries: keep the last validated state and ask the user."""
        spec = outcome.spec
        spec.ambiguities = [FALLBACK_QUESTION]
        out = Outcome(spec, ConstraintDelta(), "clarify", questions=[FALLBACK_QUESTION], errors=outcome.errors,
                      notes=outcome.notes, applied=outcome.applied)
        out.notes.append("invalid parser output after retries; previous state kept")
        return out

    @staticmethod
    def _cost(before: dict[str, Any] | None, after: dict[str, Any] | None, elapsed: float) -> dict[str, Any]:
        if before is None or after is None:
            return {"llm_calls": 0, "cached": 0, "tokens": 0, "latency_s": round(elapsed, 4)}
        return {"llm_calls": after["calls"] - before["calls"], "cached": after["cached"] - before["cached"],
                "tokens": (after["prompt_tokens"] + after["completion_tokens"])
                - (before["prompt_tokens"] + before["completion_tokens"]),
                "latency_s": round(elapsed, 4)}

    def _itinerary(self, plan: Plan | None) -> dict[str, Any] | None:
        if plan is None:
            return None
        out: dict[str, Any] = {}
        for slot, v in plan.slots().items():
            if v in (None, [], ""):
                continue
            out[slot] = self._label(v)
        return out

    def _label(self, v: Any) -> Any:
        if isinstance(v, list):
            return [self._label(x) for x in v]
        if isinstance(v, dict):
            return {k: x for k, x in v.items() if x is not None}
        if self.db is not None:
            try:
                row = self.db.get(v)
            except Exception:  # noqa: BLE001 - labels are cosmetic; a missing table must not break parsing
                row = None
            if row and row.get("name"):
                return f"{v} ({row['name']})"
        return v

    @staticmethod
    def _state(prev: RequestSpec | None) -> dict[str, Any] | None:
        if prev is None:
            return None
        return {"trip": prev.trip.model_dump(),
                "constraints": [{"id": c.id, "type": c.type, "value": c.value, "hard": c.hard}
                                for c in prev.active()]}

    def _ask(self, messages: list[dict[str, str]], tag: str, parse: Any) -> tuple[Any, int, list[str]]:
        """Call the LLM, parse with ``parse(raw_json) -> (result, errors)``,
        retry with the errors up to ``max_retries`` times."""
        errors: list[str] = []
        for attempt in range(1, self.max_retries + 2):
            resp = self.llm.chat(messages, json_mode=True, tag=tag)
            try:
                raw = resp.json()
            except (json.JSONDecodeError, ValueError):
                errors = ["the reply is not a JSON object"]
            else:
                result, errors = parse(raw)
                if not errors:
                    return result, attempt, []
            messages = [*messages, {"role": "assistant", "content": resp.text},
                        {"role": "user", "content": REPAIR_HINT.format(errors="\n".join(f"- {e}" for e in errors))}]
        return None, self.max_retries + 1, errors


# --------------------------------------------------------------------------- incremental
@register("constraint_manager", "incremental")
class IncrementalConstraintManager(_Base):
    """Validated incremental updates: the LLM proposes this turn's ops."""

    name = "incremental"
    capabilities = Capabilities(name="incremental", version="1", uses_llm=True, supports_locks=True)

    def _interpret(self, message: str, user_message: str, prev: RequestSpec | None,
                   ctx: TaskContext) -> tuple[Outcome, int]:
        payload = {
            "current_state": self._state(prev),
            "itinerary": self._itinerary(ctx.plan) if prev is not None else None,
            "recent_dialogue": ctx.history[-self.history_window:] if prev is not None else [],
            "user_message": message,
        }
        if prev is None and self.trip_from_task and ctx.meta.get("task"):
            payload["given_trip"] = {k: v for k, v in trip_op_from_task(ctx.meta["task"]).items()
                                     if k not in ("op", "trusted")}
        messages = [{"role": "system", "content": INCREMENTAL_SYSTEM},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
        days = prev.trip.days if prev is not None else None

        def parse(raw: Any) -> tuple[Outcome | None, list[str]]:
            ops, errors = normalize_ops(raw, days)
            if errors:
                return None, errors
            out = self._apply(ops, message, prev, ctx)
            return (out, out.errors) if out.status == "invalid" else (out, [])

        outcome, attempts, errors = self._ask(messages, "a_incremental", parse)
        if outcome is None:
            outcome = self._apply([], message, prev, ctx)
            outcome.status, outcome.errors = "invalid", errors
        return outcome, attempts


# --------------------------------------------------------------------------- full history
@register("constraint_manager", "full_history")
class FullHistoryConstraintManager(_Base):
    """Baseline: reconstruct the whole state from the full dialogue each turn."""

    name = "full_history"
    capabilities = Capabilities(name="full_history", version="1", uses_llm=True, supports_locks=True)

    def _interpret(self, message: str, user_message: str, prev: RequestSpec | None,
                   ctx: TaskContext) -> tuple[Outcome, int]:
        conversation, user_texts, n = [], [], 0
        for h in ctx.history:
            if h.get("role") == "user":
                conversation.append({"turn": n, "role": "user", "text": h["text"]})
                user_texts.append(h["text"])
                n += 1
            else:
                conversation.append({"role": "assistant", "text": h.get("text", "")})
        conversation.append({"turn": n, "role": "user", "text": user_message})
        user_texts.append(user_message)
        payload = {"conversation": conversation, "itinerary": self._itinerary(ctx.plan)}
        messages = [{"role": "system", "content": FULL_HISTORY_SYSTEM},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
        current_turn = n
        days = prev.trip.days if prev is not None else None

        def parse(raw: Any) -> tuple[Outcome | None, list[str]]:
            if not isinstance(raw, dict):
                return None, ["expected a JSON object"]
            ops, errors = reconcile(prev, raw, ctx.plan, current_turn, days)
            if errors:
                return None, errors
            out = self._apply(ops, message, prev, ctx, sources=user_texts)
            return (out, out.errors) if out.status == "invalid" else (out, [])

        outcome, attempts, errors = self._ask(messages, "a_full_history", parse)
        if outcome is None:
            outcome = self._apply([], message, prev, ctx)
            outcome.status, outcome.errors = "invalid", errors
        return outcome, attempts


def reconcile(prev: RequestSpec | None, target: dict[str, Any], plan: Plan | None, current_turn: int,
              days: int | None) -> tuple[list[dict[str, Any]], list[str]]:
    """Turn a reconstructed full state into ops relative to ``prev``.

    Removals that the reconstruction implies (a constraint simply missing
    from it) have no source span to quote; they are marked ``trusted``. Locks
    and exclusions introduced in earlier turns are matched to the previous
    state's bindings instead of being re-resolved against the current
    itinerary, which may have changed since ("the lunch on day 2" of turn 1
    is not the lunch on day 2 of turn 3).
    """
    raw: list[dict[str, Any]] = []
    trusted: list[dict[str, Any]] = []

    def src(item: dict[str, Any]) -> dict[str, Any]:
        return {"source": item["source"]} if isinstance(item.get("source"), str) else {}

    trip = target.get("trip")
    if isinstance(trip, dict) and (prev is None or not _same_trip(prev, trip)):
        raw.append({"op": "set_trip", **trip})

    budget = target.get("budget")
    cur_budget = prev.budget() if prev is not None else None
    if isinstance(budget, dict) and budget.get("value") is not None:
        b = vocab.normalize_value("budget", budget["value"])
        if b is None or b != cur_budget:
            raw.append({"op": "set_budget", "value": budget["value"], **src(budget)})
    elif budget in (None, {}) and cur_budget is not None:
        trusted.append({"op": "withdraw", "type": "budget"})

    items = target.get("constraints") or []
    if not isinstance(items, list):
        return [], ["'constraints' must be a list"]
    by_type: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        if not isinstance(it, dict) or "type" not in it:
            return [], [f"malformed constraint item {it!r}"]
        by_type.setdefault(str(it["type"]), []).append(it)
    unknown = set(by_type) - set(vocab.ADDABLE_TYPES) - {"budget"}
    if unknown:
        return [], [f"unsupported constraint types {sorted(unknown)}"]
    for it in by_type.pop("budget", []):  # tolerate budget inside the list
        raw.append({"op": "set_budget", "value": it.get("value"), **src(it)})
    active = prev.active() if prev is not None else []

    for type_ in ("house_rule", "transportation"):
        want = {}
        for it in by_type.get(type_, []):
            v = vocab.normalize_value(type_, it.get("value"))
            want[v if v is not None else it.get("value")] = it
        have = {c.value for c in active if c.type == type_}
        raw += [{"op": "add", "type": type_, "value": it.get("value"), **src(it)}
                for v, it in want.items() if v not in have]
        trusted += [{"op": "withdraw", "type": type_, "value": v} for v in have if v not in want]

    rts = by_type.get("room_type", [])
    have_rt = [c.value for c in active if c.type == "room_type"]
    if rts:
        it = rts[-1]
        v = vocab.normalize_value("room_type", it.get("value"))
        if v is None or [v] != have_rt:
            raw.append({"op": "add", "type": "room_type", "value": it.get("value"), **src(it)})
    elif have_rt:
        trusted.append({"op": "withdraw", "type": "room_type"})

    cuis = by_type.get("cuisine", [])
    have_c = [x for c in active if c.type == "cuisine" for x in c.value]
    if cuis:
        merged: list[Any] = []
        for it in cuis:
            vals = it.get("value") if isinstance(it.get("value"), list) else [it.get("value")]
            merged += [x for x in vals if x not in merged]
        norm = vocab.cuisines(merged)
        if norm is None or set(norm) != set(have_c):
            raw.append({"op": "add", "type": "cuisine", "value": merged, "replace": True,
                        "source": cuis[0].get("source", "")})
    elif have_c:
        trusted.append({"op": "withdraw", "type": "cuisine"})

    prefs = by_type.get("preference", [])
    have_p = [c for c in active if c.type == "preference"]
    raw += [{"op": "add", "type": "preference", "value": it.get("value"), **src(it)}
            for it in prefs if all(c.value != it.get("value") for c in have_p)]
    trusted += [{"op": "withdraw", "id": c.id} for c in have_p if all(c.value != it.get("value") for it in prefs)]

    # locks: keep previous bindings on the slots the reconstruction still locks
    n_days = len(plan.days) if plan is not None else (days or 0)
    kept: set[str] = set()
    prev_locks = {c.value["slot"]: c for c in active if c.type == "lock"}
    for it in target.get("locks") or []:
        if not isinstance(it, dict):
            return [], [f"malformed lock item {it!r}"]
        if it.get("slot"):
            slots = [str(it["slot"])]
        elif it.get("field") and vocab.field(it["field"]):
            f = vocab.field(it["field"])
            slots = [f"day{d}.{f}" for d in range(1, n_days + 1)]
        else:
            return [], [f"lock item needs slot or field: {it!r}"]
        hit = [s for s in slots if s in prev_locks]
        kept |= set(hit)
        if not hit:
            raw.append({"op": "lock", **{k: it[k] for k in ("slot", "field") if it.get(k)}, **src(it)})
    trusted += [{"op": "unlock", "slot": s} for s in prev_locks if s not in kept]

    # exclusions: earlier-turn items keep their original entity binding
    prev_ex = [c for c in active if c.type == "exclude_entity"]
    kept_ex: set[str] = set()
    for it in target.get("exclusions") or []:
        if not isinstance(it, dict):
            return [], [f"malformed exclusion item {it!r}"]
        if it.get("entity_id"):
            match = [c for c in prev_ex if c.value == it["entity_id"]]
        else:
            ref = it.get("slot") or vocab.field(it.get("field", "")) or it.get("field")
            turn = it.get("turn")
            match = [c for c in prev_ex if c.extras.get("slot") == ref and (turn is None or c.turn == turn)] or \
                ([c for c in prev_ex if c.extras.get("slot") == ref] if turn != current_turn else [])
        if match:
            kept_ex |= {c.id for c in match}
        else:
            raw.append({"op": "exclude", **{k: it[k] for k in ("slot", "field", "entity_id") if it.get(k)},
                        **src(it)})
    trusted += [{"op": "withdraw", "id": c.id} for c in prev_ex if c.id not in kept_ex]

    for it in target.get("unsupported") or []:
        if isinstance(it, dict) and it.get("turn", current_turn) == current_turn:
            raw.append({"op": "unsupported", "text": it.get("text", ""), **src(it)})
    for q in target.get("clarify") or []:
        raw.append({"op": "clarify", "question": str(q)})

    ops, errors = normalize_ops(raw, days)
    t_ops, t_errors = normalize_ops(trusted, days)
    for o in t_ops:
        o["trusted"] = True
    return ops + t_ops, errors + t_errors


def _same_trip(prev: RequestSpec, trip: dict[str, Any]) -> bool:
    t = prev.trip
    try:
        return (str(trip.get("org", "")).strip().lower() == t.org.lower()
                and str(trip.get("dest", "")).strip().lower() == t.dest.lower()
                and [str(d) for d in trip.get("dates", [])] == t.dates
                and int(trip.get("people_number", -1)) == t.people_number)
    except (TypeError, ValueError):
        return False


# --------------------------------------------------------------------------- rules
@register("constraint_manager", "rules")
class RuleConstraintManager(_Base):
    """Pattern-based parser through the same update layer; no LLM."""

    name = "rules"
    capabilities = Capabilities(name="rules", version="1", uses_llm=False, supports_locks=True)

    def __init__(self, **kwargs: Any):
        super().__init__(**kwargs)
        self.parser = RuleParser()

    def _interpret(self, message: str, user_message: str, prev: RequestSpec | None,
                   ctx: TaskContext) -> tuple[Outcome, int]:
        if prev is None:
            raw = self.parser.initial(message, need_trip=not (self.trip_from_task and ctx.meta.get("task")))
        else:
            raw = self.parser.revision(message, prev, ctx.plan)
        ops, errors = normalize_ops(raw, prev.trip.days if prev is not None else None)
        if errors:
            out = self._apply([], message, prev, ctx)
            out.status, out.errors = "invalid", errors
            return out, 1
        return self._apply(ops, message, prev, ctx), 1
