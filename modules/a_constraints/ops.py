"""The update operations a parser may propose for one turn (the proposal's
ConstraintDelta, before validation).

A parser (LLM or rules) never writes the state directly: it proposes a list
of ops, and ``update.apply_ops`` validates and applies them. The vocabulary is
a superset of the oracle's revision ops (``mocks/oracle_constraints.py``), so
gold annotations written for the oracle are valid parser output too.

    set_trip      {org, dest, days, dates, people_number[, visiting_city_number]}   turn 0 only
    set_budget    {value}             new total budget in dollars
    scale_budget  {factor}            "cut the budget by 20%" -> 0.8 (computed from the current budget)
    adjust_budget {delta}             "$200 less" -> -200
    add           {type, value[, hard]}   type in vocab.ADDABLE_TYPES
                                      (cuisine: added to the list; with replace=true the list is set)
    withdraw      {id} | {type[, value]}  deactivate constraints (value: the cuisines to drop)
    lock          {slot} | {field[, day]} bind slot(s) of the current itinerary to their entity
    unlock        {slot} | {field[, day]} | {all: true}
    exclude       {slot} | {field[, day]} | {entity_id}   the user wants this entity replaced
    clarify       {question}          (alias: ambiguous) ask instead of guessing
    unsupported   {text}              a requirement the database cannot check
    noop          {}                  nothing to change ("everything else stays")

Every op may carry ``source``: the span of the user's words it comes from.
"""

from __future__ import annotations

from typing import Any

from contracts.schemas import SLOT_FIELDS
from modules.a_constraints import vocab

OP_KINDS = ("set_trip", "set_budget", "scale_budget", "adjust_budget", "add", "withdraw", "lock", "unlock",
            "exclude", "clarify", "unsupported", "noop")
ALIASES = {"ambiguous": "clarify", "ask": "clarify", "remove": "withdraw", "replace_entity": "exclude"}
# ops that change nothing by themselves and therefore need no provenance span
NO_SOURCE_NEEDED = ("clarify", "noop")


def _int(v: Any) -> int | None:
    try:
        f = float(str(v).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None
    return int(round(f)) if f == f else None  # NaN guard


def _slot_ref(op: dict[str, Any], out: dict[str, Any], days: int | None) -> str | None:
    """Normalise the slot reference of lock / unlock / exclude into ``slot``
    or ``field`` (+ optional ``day``). Returns an error message or None."""
    if op.get("slot") not in (None, ""):
        s = vocab.slot(op["slot"])
        if s is None:
            return f"malformed slot {op['slot']!r}; expected day<n>.<{'|'.join(SLOT_FIELDS)}>"
        if days is not None and not 1 <= s[0] <= days:
            return f"slot {op['slot']!r} is outside the {days}-day trip"
        out["slot"] = f"day{s[0]}.{s[1]}"
        return None
    if op.get("field") not in (None, ""):
        f = vocab.field(op["field"])
        if f is None:
            return f"unknown itinerary field {op['field']!r}; expected one of {list(SLOT_FIELDS)}"
        if op.get("day") not in (None, ""):
            d = _int(op["day"])
            if d is None or (days is not None and not 1 <= d <= days):
                return f"day {op['day']!r} is outside the trip"
            out["slot"] = f"day{d}.{f}"
        else:
            out["field"] = f
        return None
    return "missing slot or field"


def normalize_op(op: Any, days: int | None = None, *, scoped_lodging: bool = False) -> tuple[dict[str, Any] | None, str | None]:
    """Validate one proposed op. Returns (normalised op, None) or (None, error).

    ``days`` is the trip length when known, to range-check slot references.
    Checks here are schema-level (shape, vocabulary, units); checks against
    the current state (does the id exist, is there a budget to scale, is the
    slot locked) happen in ``update.apply_ops``.
    """
    if not isinstance(op, dict):
        return None, f"op must be an object, got {type(op).__name__}"
    kind = ALIASES.get(str(op.get("op", "")), str(op.get("op", "")))
    if kind not in OP_KINDS:
        return None, f"unknown op {op.get('op')!r}; expected one of {list(OP_KINDS)}"
    addable = (*vocab.ADDABLE_TYPES, "lodging_budget", "same_accommodation") if scoped_lodging else vocab.ADDABLE_TYPES
    out: dict[str, Any] = {"op": kind}
    if isinstance(op.get("source"), str) and op["source"].strip():
        out["source"] = op["source"].strip()

    if kind == "set_trip":
        try:
            dates = [str(d) for d in op["dates"]]
            people = _int(op["people_number"])
            n_days = _int(op.get("days", len(dates)))
            org, dest = str(op["org"]).strip(), str(op["dest"]).strip()
        except (KeyError, TypeError):
            return None, "set_trip needs org, dest, dates and people_number"
        if not org or not dest:
            return None, "set_trip: origin and destination must be non-empty"
        if not dates or any(len(d) != 10 or d[4] != "-" or d[7] != "-" for d in dates):
            return None, "set_trip: dates must be a non-empty list of YYYY-MM-DD strings"
        if n_days != len(dates):
            return None, f"set_trip: days={n_days} but {len(dates)} dates given"
        if people is None or people < 1:
            return None, "set_trip: people_number must be a positive integer"
        out.update(org=org, dest=dest, days=n_days, dates=dates, people_number=people,
                   visiting_city_number=_int(op.get("visiting_city_number", 1)) or 1)
    elif kind == "set_budget":
        v = vocab.normalize_value("budget", op.get("value"))
        if v is None:
            return None, f"set_budget: value must be a positive amount, got {op.get('value')!r}"
        out["value"] = v
    elif kind == "scale_budget":
        try:
            f = float(op.get("factor"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None, f"scale_budget: factor must be a number, got {op.get('factor')!r}"
        if not 0 < f <= 5:
            return None, f"scale_budget: factor {f} out of range (0, 5]; 'cut by 20%' is 0.8"
        out["factor"] = f
    elif kind == "adjust_budget":
        d = _int(op.get("delta"))
        if d is None or d == 0:
            return None, f"adjust_budget: delta must be a non-zero amount, got {op.get('delta')!r}"
        out["delta"] = d
    elif kind == "add":
        type_ = str(op.get("type", ""))
        if type_ == "budget":  # tolerate {"op": "add", "type": "budget"} as set_budget
            return normalize_op({**op, "op": "set_budget"}, days)
        if type_ not in addable:
            return None, f"add: unsupported type {type_!r}; expected one of {list(addable)}"
        v = vocab.normalize_value(type_, op.get("value"))
        if v is None:
            return None, f"add: value {op.get('value')!r} is not a supported {type_}"
        out.update(type=type_, value=v, hard=False if type_ == "preference" else bool(op.get("hard", True)))
        if type_ == "cuisine" and op.get("replace"):
            out["replace"] = True  # set the cuisine list exactly instead of adding to it
    elif kind == "withdraw":
        if op.get("id"):
            out["id"] = str(op["id"])
        elif op.get("type"):
            type_ = str(op["type"])
            if type_ not in (*addable, "budget", "lock", "exclude_entity"):
                return None, f"withdraw: unknown type {type_!r}"
            out["type"] = type_
            if op.get("value") not in (None, "", []):
                if type_ in addable:
                    v = vocab.normalize_value(type_, op["value"])
                    if v is None:
                        return None, f"withdraw: value {op['value']!r} is not a supported {type_}"
                    out["value"] = v
                else:
                    out["value"] = op["value"]
        else:
            return None, "withdraw needs id or type"
    elif kind in ("lock", "unlock", "exclude"):
        if kind == "unlock" and op.get("all"):
            out["all"] = True
        elif kind == "exclude" and op.get("entity_id"):
            if not vocab.is_entity_id(op["entity_id"]):
                return None, f"exclude: {op['entity_id']!r} is not an entity id"
            out["entity_id"] = str(op["entity_id"]).strip()
        else:
            err = _slot_ref(op, out, days)
            if err:
                return None, f"{kind}: {err}"
    elif kind == "clarify":
        q = str(op.get("question") or "").strip()
        out["question"] = q or "Could you clarify your request?"
    elif kind == "unsupported":
        t = str(op.get("text") or op.get("source") or "").strip()
        if not t:
            return None, "unsupported needs text"
        out["text"] = t
    return out, None


def normalize_ops(raw: Any, days: int | None = None, *, scoped_lodging: bool = False) -> tuple[list[dict[str, Any]], list[str]]:
    """Validate a list of ops. Returns (normalised ops, errors); ops with
    errors are dropped, and the caller decides whether to apply the rest
    (the update layer does not: one invalid op rejects the whole turn)."""
    if isinstance(raw, dict) and "ops" in raw:
        raw = raw["ops"]
    if not isinstance(raw, list):
        return [], [f"expected a list of ops, got {type(raw).__name__}"]
    ops, errors = [], []
    for i, op in enumerate(raw):
        norm, err = normalize_op(op, days, scoped_lodging=scoped_lodging)
        if err:
            errors.append(f"op {i}: {err}")
        else:
            ops.append(norm)  # type: ignore[arg-type]
    return ops, errors
