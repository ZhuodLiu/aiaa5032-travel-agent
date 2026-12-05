"""Module A stand-in: gold constraints, no language understanding.

Turn 0 reads the TravelPlanner task row in ``ctx.meta["task"]``. Later turns
apply structured revision ops from ``ctx.meta["revision"]``, e.g.::

    [{"op": "scale_budget", "factor": 0.8}, {"op": "lock", "field": "accommodation"}]

Ops: set_budget{value} | scale_budget{factor} | add{type, value, hard?} |
withdraw{id | type} | lock{slot | field} | unlock{slot | field} |
exclude{slot | field | entity_id} | ambiguous{question}.

The same ops double as gold annotations for A's evaluation (proposal §6.4:
controlled experiments use manually verified constraints).
"""

from __future__ import annotations

import ast
from typing import Any

from contracts.interfaces import TaskContext
from contracts.registry import register
from contracts.schemas import (
    SLOT_FIELDS,
    Capabilities,
    Constraint,
    ConstraintDelta,
    ConstraintUpdate,
    RequestSpec,
    TripFrame,
)

LOCAL_KEYS = {"house rule": "house_rule", "room type": "room_type", "cuisine": "cuisine", "transportation": "transportation"}
SINGLE_VALUED = {"budget", "house_rule", "room_type", "transportation", "cuisine"}


def _lit(v: Any) -> Any:
    return ast.literal_eval(v) if isinstance(v, str) else v


def _entity_ids(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return list(value)
    if isinstance(value, dict):
        return [value["flight_id"]] if value.get("flight_id") else []
    return []


@register("constraint_manager", "oracle")
class OracleConstraintManager:
    capabilities = Capabilities(name="oracle", supports_locks=True)

    def __init__(self, **_: Any):
        pass

    def update(self, user_message: str, prev: RequestSpec | None, ctx: TaskContext) -> ConstraintUpdate:
        if prev is None:
            return self._initial(user_message, ctx)
        return self._revise(user_message, prev, ctx)

    # ------------------------------------------------------------------
    def _initial(self, msg: str, ctx: TaskContext) -> ConstraintUpdate:
        task = ctx.meta.get("task")
        if task is None:
            raise ValueError("oracle constraint manager needs ctx.meta['task'] (a TravelPlanner row)")
        local = _lit(task.get("local_constraint")) or {}
        trip = TripFrame(
            org=task["org"],
            dest=task["dest"],
            days=int(task["days"]),
            dates=list(_lit(task["date"])),
            people_number=int(task["people_number"]),
            visiting_city_number=int(task.get("visiting_city_number", 1)),
        )
        cons: list[Constraint] = []

        def add(type_: str, value: Any) -> None:
            cons.append(Constraint(id=f"c{len(cons) + 1}", type=type_, value=value, source=msg, turn=0))

        if task.get("budget") is not None:
            add("budget", int(task["budget"]))
        for key, type_ in LOCAL_KEYS.items():
            v = local.get(key)
            if v:
                add(type_, list(v) if type_ == "cuisine" else v)
        spec = RequestSpec(task_id=ctx.task_id, turn=ctx.turn, constraint_version=1, trip=trip, constraints=cons)
        return ConstraintUpdate(spec=spec, delta=ConstraintDelta(added=[c.id for c in cons]))

    def _revise(self, msg: str, prev: RequestSpec, ctx: TaskContext) -> ConstraintUpdate:
        spec = prev.model_copy(deep=True)
        spec.turn = ctx.turn
        spec.constraint_version = prev.constraint_version + 1
        spec.ambiguities = []
        delta = ConstraintDelta()
        next_id = 1 + max((int(c.id[1:]) for c in spec.constraints if c.id[1:].isdigit()), default=0)

        def new(type_: str, value: Any, hard: bool = True) -> Constraint:
            nonlocal next_id
            c = Constraint(id=f"c{next_id}", type=type_, value=value, hard=hard, source=msg, turn=ctx.turn)
            next_id += 1
            spec.constraints.append(c)
            return c

        for op in ctx.meta.get("revision", []):
            kind = op["op"]
            if kind in ("set_budget", "scale_budget"):
                old = spec.active("budget")
                if kind == "scale_budget" and not old:
                    spec.ambiguities.append("There is no budget yet. What budget should I use?")
                    continue
                value = int(op["value"]) if kind == "set_budget" else int(round(old[-1].value * op["factor"]))
                for o in old:
                    o.status = "replaced"
                c = new("budget", value)
                (delta.modified if old else delta.added).append(c.id)
            elif kind == "add":
                old = spec.active(op["type"]) if op["type"] in SINGLE_VALUED else []
                for o in old:
                    o.status = "replaced"
                c = new(op["type"], op["value"], op.get("hard", True))
                (delta.modified if old else delta.added).append(c.id)
            elif kind == "withdraw":
                for c in spec.active():
                    if c.id == op.get("id") or c.type == op.get("type"):
                        c.status = "withdrawn"
                        delta.removed.append(c.id)
            elif kind == "lock":
                slots = self._slots(op, ctx)
                if not slots:
                    spec.ambiguities.append("Which part of the itinerary would you like to keep?")
                    continue
                assert ctx.plan is not None
                for s in slots:
                    delta.added.append(new("lock", {"slot": s, "value": ctx.plan.slot_value(s)}).id)
            elif kind == "unlock":
                slots = set(self._slots(op, ctx, require_value=False))
                for c in spec.active("lock"):
                    if c.value["slot"] in slots:
                        c.status = "withdrawn"
                        delta.removed.append(c.id)
            elif kind == "exclude":
                if "entity_id" in op:
                    ids = [op["entity_id"]]
                else:
                    assert ctx.plan is not None or not self._slots(op, ctx)
                    ids = [e for s in self._slots(op, ctx) for e in _entity_ids(ctx.plan.slot_value(s))]  # type: ignore[union-attr]
                if not ids:
                    spec.ambiguities.append("Which item would you like to replace?")
                    continue
                for e in ids:
                    delta.added.append(new("exclude_entity", e).id)
            elif kind == "ambiguous":
                spec.ambiguities.append(op.get("question", "Could you clarify your request?"))
            else:
                raise ValueError(f"unknown revision op {kind!r}")
        return ConstraintUpdate(spec=spec, delta=delta)

    @staticmethod
    def _slots(op: dict[str, Any], ctx: TaskContext, require_value: bool = True) -> list[str]:
        if "slot" in op:
            candidates = [op["slot"]]
        elif "field" in op:
            if op["field"] not in SLOT_FIELDS:
                raise ValueError(f"unknown slot field {op['field']!r}")
            candidates = [f"day{d.day}.{op['field']}" for d in ctx.plan.days] if ctx.plan else []
        else:
            return []
        if not require_value:
            return candidates
        if ctx.plan is None:
            return []
        # A free-text baseline may release a plan with missing days. Such a reference cannot bind.
        shown = ctx.plan.slots()
        return [s for s in candidates if shown.get(s) not in (None, [], "")]
