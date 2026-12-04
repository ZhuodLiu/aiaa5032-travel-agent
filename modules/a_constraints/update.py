"""Deterministic, validated state update (proposal A §3.2-3.3).

``apply_ops(prev, ops, ...)`` is the only code path that changes a
RequestSpec. It is shared by every parser (LLM incremental, LLM full-history
reconstruction, rules), so differences between them come from interpretation,
never from different update semantics.

Guarantees
----------
* **Atomic.** The ops are applied to a copy. If any op is invalid, or the turn
  needs clarification, the previous validated state is returned unchanged
  (only ``turn`` and ``ambiguities`` differ).
* **Provenance.** With ``require_source`` every state-changing op must quote a
  span of the user's words; a span that does not occur in the user text is an
  error. Provenance makes changes inspectable; it does not prove that the
  interpretation is right.
* **Audit history.** Superseded constraints stay in ``spec.constraints`` with
  status ``replaced`` / ``withdrawn``; only the current versions are active.
* **No silent relaxation.** Nothing here removes a lock or a hard constraint
  unless an op explicitly asks for it. Conflicts between ops and existing
  locks (replace a locked hotel, forbid flights while a flight is locked)
  become clarification questions.
* Money is integer dollars, computed here (``scale_budget`` /
  ``adjust_budget``), not by the language model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from contracts.interfaces import TaskContext
from contracts.schemas import Constraint, ConstraintDelta, Plan, RequestSpec, TripFrame
from modules.a_constraints import vocab
from modules.a_constraints.ops import NO_SOURCE_NEEDED

Status = Literal["ok", "noop", "clarify", "invalid"]

# Canonical application order: releases before new bindings, so "unlock the
# hotel and replace it" works regardless of the order the parser listed it in,
# and "replace the hotel but keep it" is caught as a conflict.
ORDER = {"set_trip": 0, "withdraw": 1, "unlock": 2, "set_budget": 3, "scale_budget": 3, "adjust_budget": 3,
         "add": 4, "exclude": 5, "lock": 6, "unsupported": 7, "clarify": 8, "noop": 9}

INCOMPLETE_TRIP_QUESTION = ("To plan the trip I need the departure city, the destination, the travel dates and "
                            "the number of travellers. Could you tell me the missing details?")


@dataclass
class Outcome:
    spec: RequestSpec
    delta: ConstraintDelta
    status: Status
    questions: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    applied: list[dict[str, Any]] = field(default_factory=list)

    def extras(self) -> dict[str, Any]:
        return {"status": self.status, "ops": self.applied, "errors": self.errors, "notes": self.notes}


def placeholder_trip() -> TripFrame:
    """Frame used until the user has given enough to build a real one."""
    return TripFrame(org="", dest="", days=0, dates=[], people_number=0)


def trip_incomplete(spec: RequestSpec | None) -> bool:
    return spec is None or bool(spec.extras.get("trip_incomplete")) or not spec.trip.dest


def _entity_ids(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(v) for v in value]
    if isinstance(value, dict):
        return [value["flight_id"]] if value.get("flight_id") else []
    return []


def _field_label(slot: str) -> str:
    day, _, f = slot.partition(".")
    names = {"accommodation": "the accommodation", "transportation": "the transportation",
             "attractions": "the attractions"}
    return f"{names.get(f, 'the ' + f)} on {day.replace('day', 'day ')}"


class _Work:
    """Mutable working copy for one turn."""

    def __init__(self, prev: RequestSpec | None, ctx: TaskContext, message: str, semantic_checks: bool = True):
        self.ctx, self.message, self.turn = ctx, message, ctx.turn
        self.semantic_checks = semantic_checks
        if prev is None:
            self.spec = RequestSpec(task_id=ctx.task_id, turn=ctx.turn, constraint_version=0,
                                    trip=placeholder_trip(), extras={"trip_incomplete": True})
        else:
            self.spec = prev.model_copy(deep=True)
            self.spec.turn = ctx.turn
            self.spec.ambiguities = []
        self.new_ids: set[str] = set()
        self.delta = ConstraintDelta()
        self.questions: list[str] = []
        self.errors: list[str] = []
        self.notes: list[str] = []
        self.changed = False
        self.next_id = 1 + max((int(c.id[1:]) for c in self.spec.constraints if c.id[1:].isdigit()), default=0)

    # --------------------------------------------------------------- edits
    def new(self, type_: str, value: Any, op: dict[str, Any], hard: bool = True,
            replaces: list[Constraint] | None = None, **extras: Any) -> Constraint:
        replaces = list(replaces or [])
        kind = "modified" if replaces else "added"
        for old in replaces:
            if old.id in self.new_ids:
                # superseded within this same turn: drop the intermediate version entirely
                kind = "modified" if old.id in self.delta.modified else "added"
                self.spec.constraints.remove(old)
                self.new_ids.discard(old.id)
                for lst in (self.delta.added, self.delta.modified):
                    if old.id in lst:
                        lst.remove(old.id)
                extras.setdefault("supersedes", old.extras.get("supersedes"))
            else:
                old.status = "replaced"
                extras.setdefault("supersedes", old.id)
        if extras.get("supersedes") is None:
            extras.pop("supersedes", None)
        c = Constraint(id=f"c{self.next_id}", type=type_, value=value, hard=hard,  # type: ignore[arg-type]
                       source=op.get("source") or self.message, turn=self.turn,
                       extras={"op": op["op"], **extras})
        self.next_id += 1
        self.spec.constraints.append(c)
        self.new_ids.add(c.id)
        (self.delta.modified if kind == "modified" else self.delta.added).append(c.id)
        self.changed = True
        return c

    def withdraw(self, c: Constraint) -> None:
        if c.id in self.new_ids:  # added and withdrawn in the same turn: never happened
            self.spec.constraints.remove(c)
            self.new_ids.discard(c.id)
            for lst in (self.delta.added, self.delta.modified):
                if c.id in lst:
                    lst.remove(c.id)
            return
        c.status = "withdrawn"
        self.delta.removed.append(c.id)
        self.changed = True

    # ------------------------------------------------------------- lookups
    @property
    def plan(self) -> Plan | None:
        return self.ctx.plan

    def plan_days(self) -> int:
        if self.plan is not None:
            return len(self.plan.days)
        return self.spec.trip.days

    def resolve_slots(self, op: dict[str, Any], require_value: bool) -> list[str]:
        if "slot" in op:
            slots = [op["slot"]]
        elif "field" in op:
            slots = [f"day{d}.{op['field']}" for d in range(1, self.plan_days() + 1)]
        else:
            return []
        if not require_value:
            return slots
        if self.plan is None:
            return []
        out = []
        for s in slots:
            try:
                v = self.plan.slot_value(s)
            except (KeyError, ValueError, AttributeError):
                continue
            if v not in (None, [], ""):
                out.append(s)
        return out

    def locked_entities(self) -> dict[str, str]:
        """entity id -> slot of an active lock binding it."""
        out: dict[str, str] = {}
        for c in self.spec.active("lock"):
            for e in _entity_ids(c.value.get("value")):
                out[e] = c.value["slot"]
        return out


# ------------------------------------------------------------------- per op
def _op_set_trip(w: _Work, op: dict[str, Any]) -> None:
    frame = TripFrame(org=op["org"], dest=op["dest"], days=op["days"], dates=op["dates"],
                      people_number=op["people_number"], visiting_city_number=op.get("visiting_city_number", 1))
    if not trip_incomplete(w.spec):
        if frame.model_dump() == w.spec.trip.model_dump():
            w.notes.append("set_trip repeats the current trip frame")
            return
        if w.semantic_checks:
            w.questions.append("Changing the origin, destination, dates or party size makes this a new trip request. "
                               "Should I start a new plan from scratch?")
            return
    w.spec.trip = frame
    w.spec.extras.pop("trip_incomplete", None)
    w.changed = True


def _op_budget(w: _Work, op: dict[str, Any]) -> None:
    old = w.spec.active("budget")
    cur = int(old[-1].value) if old else None
    if op["op"] == "set_budget":
        value = op["value"]
    elif cur is None:
        w.questions.append("There is no budget yet, so I cannot change it relatively. "
                           "What total budget should I use?")
        return
    elif op["op"] == "scale_budget":
        value = int(round(cur * op["factor"]))
    else:
        value = cur + op["delta"]
    if value <= 0:
        w.errors.append(f"{op['op']}: the new budget would be ${value}")
        return
    if value == cur:
        w.notes.append(f"budget already ${cur}")
        return
    extras = {"previous": cur} if cur is not None else {}
    if op["op"] == "scale_budget":
        extras["factor"] = op["factor"]
    w.new("budget", value, op, replaces=old, **extras)


def _op_add(w: _Work, op: dict[str, Any]) -> None:
    type_, value, hard = op["type"], op["value"], op.get("hard", True)
    old = w.spec.active(type_)
    if type_ in {"room_type", "lodging_budget", "same_accommodation"}:
        if any(c.value == value and c.hard == hard for c in old):
            w.notes.append(f"{type_} already {value!r}")
            return
        w.new(type_, value, op, hard=hard, replaces=old)
    elif type_ in vocab.MULTI_VALUED:
        if any(c.value == value for c in old):
            w.notes.append(f"{type_} {value!r} already active")
            return
        if type_ == "transportation" and w.semantic_checks:
            banned = {"no flight": "flight", "no self-driving": "self-driving"}[value]
            for c in w.spec.active("lock"):
                v = c.value.get("value")
                if isinstance(v, dict) and v.get("mode") == banned:
                    w.questions.append(f"{_field_label(c.value['slot']).capitalize()} is locked and uses "
                                       f"{banned}, which conflicts with '{value}'. Should I release that lock?")
                    return
        w.new(type_, value, op, hard=hard)
    elif type_ == "cuisine":
        current = [x for c in old for x in c.value]
        merged = list(value) if op.get("replace") else current + [x for x in value if x not in current]
        if merged == current:
            w.notes.append(f"cuisines already include {value}")
            return
        w.new(type_, merged, op, hard=hard, replaces=old)
    elif type_ == "preference":
        if any(c.value == value for c in old):
            w.notes.append("preference already recorded")
            return
        w.new(type_, value, op, hard=False)


def _op_withdraw(w: _Work, op: dict[str, Any]) -> None:
    if "id" in op:
        hit = [c for c in w.spec.active() if c.id == op["id"]]
        if not hit:
            if w.semantic_checks:
                w.errors.append(f"withdraw: no active constraint with id {op['id']!r}")
            else:
                w.notes.append(f"withdraw: ignored missing id {op['id']!r}")
            return
        targets = hit
    else:
        targets = w.spec.active(op["type"])
        if op["type"] == "cuisine" and "value" in op:
            drop = set(op["value"])
            for c in targets:
                rest = [x for x in c.value if x not in drop]
                if rest == c.value:
                    continue
                if rest:
                    w.new("cuisine", rest, op, hard=c.hard, replaces=[c])
                else:
                    w.withdraw(c)
            if not any(set(c.value) & drop for c in targets):
                w.notes.append(f"no active cuisine requirement among {sorted(drop)}")
            return
        if "value" in op:
            targets = [c for c in targets if c.value == op["value"]]
    if not targets:
        w.notes.append(f"nothing to withdraw for {op.get('type', op.get('id'))!r}")
        return
    for c in targets:
        w.withdraw(c)


def _op_unlock(w: _Work, op: dict[str, Any]) -> None:
    locks = w.spec.active("lock")
    if not op.get("all"):
        slots = set(w.resolve_slots(op, require_value=False))
        locks = [c for c in locks if c.value["slot"] in slots]
    if not locks:
        w.notes.append("no matching lock to release")
        return
    for c in locks:
        w.withdraw(c)


def _op_exclude(w: _Work, op: dict[str, Any]) -> None:
    if "entity_id" in op:
        ids, origin = [op["entity_id"]], None
    else:
        slots = w.resolve_slots(op, require_value=True)
        if w.plan is None:
            w.questions.append("There is no itinerary yet. Which item would you like me to avoid?")
            return
        ids = list(dict.fromkeys(e for s in slots for e in _entity_ids(w.plan.slot_value(s))))
        origin = op.get("slot") or op.get("field")
    if not ids:
        w.questions.append("I could not find that item in the current itinerary. Which item would you like to replace?")
        return
    if w.semantic_checks:
        locked = w.locked_entities()
        clash = [e for e in ids if e in locked]
        if clash:
            w.questions.append(f"{_field_label(locked[clash[0]]).capitalize()} is locked because you asked to keep it. "
                               "Should I release the lock and replace it?")
            return
    excluded = w.spec.excluded()
    for e in ids:
        if e in excluded:
            w.notes.append(f"{e} already excluded")
            continue
        w.new("exclude_entity", e, op, **({"slot": origin} if origin else {}))


def _op_lock(w: _Work, op: dict[str, Any]) -> None:
    if w.plan is None:
        w.questions.append("There is no itinerary yet, so there is nothing to keep. What would you like to fix?")
        return
    slots = w.resolve_slots(op, require_value=True)
    if not slots:
        w.questions.append("I could not find that part in the current itinerary. Which part would you like to keep?")
        return
    excluded = w.spec.excluded()
    current = {c.value["slot"]: c for c in w.spec.active("lock")}
    if w.semantic_checks:
        for s in slots:
            value = w.plan.slot_value(s)
            if set(_entity_ids(value)) & excluded:
                w.questions.append(f"You asked me to replace {_field_label(s)} but also to keep it. Which one do you want?")
                return
    for s in slots:
        value = w.plan.slot_value(s)
        old = current.get(s)
        if old is not None and old.value["value"] == value:
            w.notes.append(f"{s} already locked")
            continue
        w.new("lock", {"slot": s, "value": value}, op, replaces=[old] if old else None)


# ------------------------------------------------------------------ driver
def _source_ok(op: dict[str, Any], sources: list[str]) -> bool:
    span = op.get("source")
    if not span:
        return False
    s = vocab.norm_text(span)
    return bool(s) and any(s in vocab.norm_text(t) for t in sources)


def apply_ops(
    prev: RequestSpec | None,
    ops: list[dict[str, Any]],
    *,
    message: str,
    ctx: TaskContext,
    require_source: bool = False,
    sources: list[str] | None = None,
    unsupported_policy: Literal["clarify", "record"] = "clarify",
    semantic_checks: bool = True,
) -> Outcome:
    """Apply normalised ops (``ops.normalize_ops``) to ``prev``.

    ``sources``: texts a provenance span may quote (default: ``message``;
    full-history reconstruction passes every user turn).
    ``semantic_checks``: when False (schema-only ablation, proposal A §4.2),
    skip provenance, lock/exclusion/trip conflict, missing-id, and unsupported
    clarification checks while keeping schema validation in ``ops.py``.
    """
    w = _Work(prev, ctx, message, semantic_checks=semantic_checks)
    sources = sources if sources is not None else [message]
    ordered = sorted(ops, key=lambda o: ORDER.get(o["op"], 99))

    if require_source and semantic_checks:
        for i, op in enumerate(ops):
            # "trusted" ops come from the system, not the parser: the gold trip frame in controlled
            # runs, or removals implied by a full-state reconstruction (no span to quote)
            if op["op"] not in NO_SOURCE_NEEDED and not op.get("trusted") and not _source_ok(op, sources):
                w.errors.append(f"op {i} ({op['op']}): source span {op.get('source')!r} does not occur in the "
                                "user's message; quote the exact words")

    unsupported: list[str] = []
    if not w.errors:
        for op in ordered:
            k = op["op"]
            if k == "set_trip":
                _op_set_trip(w, op)
            elif k in ("set_budget", "scale_budget", "adjust_budget"):
                _op_budget(w, op)
            elif k == "add":
                _op_add(w, op)
            elif k == "withdraw":
                _op_withdraw(w, op)
            elif k == "unlock":
                _op_unlock(w, op)
            elif k == "exclude":
                _op_exclude(w, op)
            elif k == "lock":
                _op_lock(w, op)
            elif k == "unsupported":
                unsupported.append(op["text"])
                if unsupported_policy == "clarify" and semantic_checks:
                    w.questions.append(f"I cannot check “{op['text']}” against the travel database. "
                                       "Should I plan without this requirement?")
                else:
                    w.notes.append(f"unsupported requirement recorded: {op['text']}")
            elif k == "clarify":
                w.questions.append(op["question"])

    if trip_incomplete(w.spec) and not w.errors and not w.questions:
        w.questions.append(INCOMPLETE_TRIP_QUESTION)

    if w.errors:
        base = prev.model_copy(deep=True) if prev is not None else _Work(None, ctx, message).spec
        base.turn, base.ambiguities = ctx.turn, []
        return Outcome(base, ConstraintDelta(), "invalid", errors=w.errors, notes=w.notes, applied=ops)

    if unsupported:
        w.spec.extras["unsupported"] = [*w.spec.extras.get("unsupported", []), *unsupported]

    if w.questions:
        if prev is not None and not trip_incomplete(prev):
            # retain the previous validated state until the user resolves the question
            base = prev.model_copy(deep=True)
            base.turn, base.ambiguities = ctx.turn, list(dict.fromkeys(w.questions))
            return Outcome(base, ConstraintDelta(), "clarify", questions=base.ambiguities, notes=w.notes,
                           applied=ops)
        # nothing to retain yet: keep what the first message established and ask about the rest
        w.spec.ambiguities = list(dict.fromkeys(w.questions))
        w.spec.constraint_version = (prev.constraint_version if prev else 0) + 1
        return Outcome(w.spec, w.delta, "clarify", questions=w.spec.ambiguities, notes=w.notes, applied=ops)

    if not w.changed:
        assert prev is not None
        return Outcome(w.spec, ConstraintDelta(), "noop", notes=w.notes, applied=ops)
    w.spec.constraint_version = (prev.constraint_version if prev else 0) + 1
    return Outcome(w.spec, w.delta, "ok", notes=w.notes, applied=ops)
