"""Recover a completely specified revision from the user's words and the published itinerary.

D only attempts this replay when its ordinary path would ask the user a question.
Any unaccounted-for clause, unavailable reference or failed semantic check leaves
that question in place. All state changes go through A's normal update machinery.
"""

from __future__ import annotations

import re
from typing import Any

from contracts.interfaces import TaskContext
from contracts.schemas import ConstraintUpdate, Plan, RequestSpec
from modules.a_constraints.ops import normalize_ops
from modules.a_constraints.update import apply_ops, trip_incomplete
from modules.d_harness.revision_guard import explicit_room_change

# Commas inside thousands, and decimal points inside numbers, are not boundaries.
_BOUNDARY = re.compile(r"(?<!\d)[,.]|[,.](?!\d)|[;!?。！？；，]|\b(?:and|but)\b|并且|同时|然后", re.I)
_QUESTION = re.compile(r"(?:^|(?<=[.!?。！？;；]))([^.!?。！？;；]+)[?？]")
_REQUEST_QUESTION = re.compile(r"^(?:can (?:you|we)|could you)\b|^请", re.I)
_POLITE = re.compile(r"^(?:(?:please|could you|can you|can we|let's)\s+|请(?:帮我)?)")
_NUMBER = r"(?:[1-9]\d{0,2}(?:,\d{3}){1,3}|[1-9]\d{0,11})"
_AMOUNT = rf"(?:\$\s*{_NUMBER}|{_NUMBER}\s*(?:dollars?|usd|美元|美金))"
_PERCENT = r"(?:[1-9]\d?|100)\s*(?:%|percent)"
_BUDGET = r"(?:(?:the|my|our) )?(?:(?:total|trip|overall) )?(?:budget|spending cap)"
_SET = re.compile(
    rf"(?:(?:set|change|adjust|cap) {_BUDGET} (?:to|at)|{_BUDGET} (?:is(?: now)?|can go back to)) "
    rf"(?P<en>{_AMOUNT})|(?:把|将)?(?:总预算|预算)(?:改为|降至|调到|设为|调整为)(?P<zh>{_AMOUNT})"
)
_RELATIVE = re.compile(
    rf"(?:(?P<down>cut|reduce|lower|decrease)|(?P<up>increase|raise)) {_BUDGET} by "
    rf"(?P<en>{_AMOUNT}|{_PERCENT})|(?:把|将)?(?:总预算|预算)(?P<zhverb>减少|降低|削减|增加|提高)"
    rf"(?P<zh>{_AMOUNT}|{_PERCENT})"
)
_ADD_BUDGET = re.compile(rf"(?:we can |we may )?add (?:another )?(?P<amount>{_AMOUNT}) to {_BUDGET}")
_NUMBERS = {
    "one": 1,
    "first": 1,
    "一": 1,
    "two": 2,
    "second": 2,
    "二": 2,
    "three": 3,
    "third": 3,
    "三": 3,
    "four": 4,
    "fourth": 4,
    "四": 4,
    "five": 5,
    "fifth": 5,
    "五": 5,
}
_DAY = r"(?:day (?:[1-9]\d?|one|two|three|four|five)|(?:first|second|third|fourth|fifth) day)"
_MEAL = r"(?:breakfast|lunch|dinner|attractions?)"
_FIELD = {
    "早餐": "breakfast",
    "午餐": "lunch",
    "晚餐": "dinner",
    "景点": "attractions",
    "attraction": "attractions",
}
_SLOT = re.compile(
    rf"(?:the |my |our )?(?:restaurant for )?(?P<after_field>{_MEAL}) on (?:the )?(?P<after_day>{_DAY})"
    rf"|(?:the |my |our )?(?P<before_day>{_DAY})(?:'s)? (?P<before_field>{_MEAL})(?: restaurant)?"
    r"|第(?P<zh_day>[1-9]\d?|[一二三四五])天的?(?P<zh_field>早餐|午餐|晚餐|景点)"
)
_HOTEL = r"(?:(?:the |this |my |our )?(?:current )?(?:accommodation|hotel)(?: for both nights)?|(?:这家|原来(?:的)?|原有(?:的)?)?(?:酒店|住宿))"
_KEEP = r"(?:keep |lock |retain |don't change |do not change |保留|锁定|不要更换|别换)"
_REPLACE = r"(?:replace |change |swap(?: out)? |(?:find|pick|choose) a different |替换|换掉|更换)"
_STAY = re.compile(rf"(?P<keep>{_KEEP}){_HOTEL}|(?P<replace>{_REPLACE}){_HOTEL}")
_UNLOCK = re.compile(
    rf"(?:unlock |(?:you )?no longer need to keep |(?:you )?(?:may|can) change ){_HOTEL}(?: again)?"
    rf"|(?:remove|release|lift) the (?:hotel|accommodation) lock"
    r"|(?:解除|取消)(?:酒店|住宿)(?:的)?锁定|解锁(?:酒店|住宿)"
)
_SLOT_VERB = re.compile(rf"(?P<keep>{_KEEP})(?P<kept>.+)|(?P<replace>{_REPLACE})(?P<replaced>.+)")
_REFERENCE = re.compile(
    r"(?:i|we) (?:don't like|do not like|dislike|hate|like|love|loved|enjoyed) (?P<en>.+)"
    r"|我(?:们)?(?:不喜欢|喜欢|很满意)(?P<zh>.+)"
)
_PRONOUN = re.compile(rf"(?P<keep>{_KEEP})(?:it|them|它|它们)|(?P<replace>{_REPLACE})(?:it|them|它|它们)")
_PRESERVE = re.compile(
    r"(?:all )?other (?:requirements|constraints) stay(?: the same)?|其余(?:要求|条件)(?:保持)?不变"
)
_FLIGHTS = re.compile(
    r"(?:keep|retain|lock) (?:the |both )(?:flights)(?: as they are)?|保留(?:往返|两段)航班"
)
_DROP_CUISINE = re.compile(
    r"(?:we|i) (?:don't|do not|no longer) care about (?:the |our )?cuisines?(?: anymore)?"
    r"|cuisine no longer matters|(?:不再要求|不限制)菜系"
)
_TRANSPORT = {
    "no self-driving": (
        r"(?:we|i) (?:don't|do not) want to drive (?:ourselves|myself)|不(?:要|想)自驾",
        r"(?:self-driving|driving ourselves) is (?:fine|okay|allowed)(?: again)?|可以自驾了?",
    ),
    "no flight": (
        r"(?:we|i) (?:don't|do not) want to fly|(?:不要|不想)坐飞机",
        r"(?:flying is|flights are) (?:fine|okay|allowed)(?: again)?|可以坐飞机了?",
    ),
}


def _slot(phrase: str, action: str, plan: Plan | None, pronoun: str | None = None) -> dict | None:
    m = _SLOT.fullmatch(phrase)
    if not m or not plan:
        return None
    day_text = m["zh_day"] or m["before_day"] or m["after_day"]
    day_text = day_text.removeprefix("day ").removesuffix(" day")
    day = int(day_text) if day_text.isdigit() else _NUMBERS[day_text]
    raw = m["zh_field"] or m["before_field"] or m["after_field"]
    field = _FIELD.get(raw, raw)
    key = f"day{day}.{field}"
    value = plan.slots().get(key)
    if not value or (raw == "attraction" and len(value) != 1):
        return None
    if pronoun:
        plural = pronoun.endswith(("them", "它们"))
        if (plural and not isinstance(value, list)) or (not plural and isinstance(value, list) and len(value) > 1):
            return None
    if action == "exclude":
        # A's exclusion is entity-wide. It cannot target just this occurrence
        # if the published itinerary shows the entity in another slot as well.
        ids = value if isinstance(value, list) else [value]
        if any(plan.entity_ids().count(item) != 1 for item in ids):
            return None
    return {"op": action, "slot": key}


def _budget(part: str) -> dict | None:
    if m := _SET.fullmatch(part):
        amount = re.search(_NUMBER, m["en"] or m["zh"])[0]
        return {"op": "set_budget", "value": int(amount.replace(",", ""))}
    if m := _ADD_BUDGET.fullmatch(part):
        amount = re.search(_NUMBER, m["amount"])[0]
        return {"op": "adjust_budget", "delta": int(amount.replace(",", ""))}
    if m := _RELATIVE.fullmatch(part):
        amount = m["en"] or m["zh"]
        sign = -1 if m["down"] or m["zhverb"] in {"减少", "降低", "削减"} else 1
        n = int(re.search(_NUMBER, amount)[0].replace(",", ""))
        if re.fullmatch(_PERCENT, amount):
            return {"op": "scale_budget", "factor": (100 + sign * n) / 100}
        return {"op": "adjust_budget", "delta": sign * n}
    return None


def _clause(part: str, plan: Plan | None, previous: RequestSpec) -> list[dict] | None:
    if op := _budget(part):
        budgets = previous.active("budget")
        if len(budgets) > 1 or any(not c.hard for c in budgets):
            return None
        return [op]
    if _UNLOCK.fullmatch(part):
        stays = [day.accommodation for day in plan.days if day.accommodation] if plan else []
        locked_stays = [value for slot, value in previous.locks().items() if slot.endswith(".accommodation")]
        if len(set(stays + locked_stays)) != 1 or ("both nights" in part and len(stays) != 2):
            return None
        return [{"op": "unlock", "field": "accommodation"}]
    if m := _STAY.fullmatch(part):
        # A singular reference must identify a single property across the stay.
        if not plan or len({day.accommodation for day in plan.days if day.accommodation}) != 1:
            return None
        if "both nights" in part and (m["replace"] or len([d for d in plan.days if d.accommodation]) != 2):
            return None
        return [{"op": "lock" if m["keep"] else "exclude", "field": "accommodation"}]
    if _FLIGHTS.fullmatch(part) and plan:
        slots = [
            f"day{d.day}.transportation"
            for d in plan.days
            if d.transportation and d.transportation.mode == "flight" and d.transportation.flight_id
        ]
        if slots and ("both" not in part and not re.search("往返|两段", part) or len(slots) == 2):
            return [{"op": "lock", "slot": slot} for slot in slots]
    if m := _SLOT_VERB.fullmatch(part):
        op = _slot(m["kept"] or m["replaced"], "lock" if m["keep"] else "exclude", plan)
        return [op] if op else None
    rooms = previous.active("room_type", hard=True)
    if len(previous.active("room_type")) == len(rooms) <= 1 and (
        room := explicit_room_change(part, rooms[0].value if rooms else "")
    ):
        kind, value = room
        if kind == "set":
            return [{"op": "add", "type": "room_type", "value": value}]
        return [{"op": "withdraw", "type": "room_type"}]
    if _DROP_CUISINE.fullmatch(part):
        return [{"op": "withdraw", "type": "cuisine"}]
    for value, (ban, release) in _TRANSPORT.items():
        for pattern, action in ((ban, "add"), (release, "withdraw")):
            if re.fullmatch(pattern, part):
                return [{"op": action, "type": "transportation", "value": value}]
    return [] if _PRESERVE.fullmatch(part) or part == "please" else None


def recover_explicit_revision(
    user_message: str, previous: RequestSpec, proposal: ConstraintUpdate, plan: Plan | None
) -> ConstraintUpdate | None:
    """Return a grounded alternative for a blocked proposal, or None to keep the question."""
    if trip_incomplete(previous) or proposal.spec.task_id != previous.task_id:
        return None
    if plan and plan.task_id != previous.task_id:
        return None
    if any(not _REQUEST_QUESTION.match(m[1].strip()) for m in _QUESTION.finditer(user_message)):
        return None
    if re.search(r"(?:\b(?:and|but)\b|并且|同时|然后)[\s.!?。！？,，；;]*$", user_message, re.I):
        return None
    raw = [part.strip() for part in _BOUNDARY.split(user_message) if part.strip()]
    parts = [_POLITE.sub("", p.casefold().replace("’", "'")) for p in raw]
    ops: list[dict[str, Any]] = []
    index = 0
    while index < len(parts):
        part = parts[index]
        start = index
        if ref := _REFERENCE.fullmatch(part):
            if index + 1 == len(parts) or not (action := _PRONOUN.fullmatch(parts[index + 1])):
                return None
            op = _slot(ref["en"] or ref["zh"], "lock" if action["keep"] else "exclude", plan, action[0])
            batch = [op] if op else None
            index += 1
        else:
            batch = _clause(part, plan, previous)
        if batch is None:
            return None
        # Keep the literal original span, including any punctuation between a
        # reference and the pronoun that selects the action.
        source = raw[start]
        if start != index:
            begin = user_message.index(source)
            end = user_message.index(raw[index], begin + len(source)) + len(raw[index])
            source = user_message[begin:end]
        ops.extend({**op, "source": source} for op in batch)
        index += 1

    if not ops or sum(op["op"].endswith("_budget") for op in ops) > 1:
        return None
    if any(op["op"] == "unlock" for op in ops) and any(
        op["op"] == "lock" and op.get("field") == "accommodation" for op in ops
    ):
        return None
    # Never let A's canonical application order choose between competing changes.
    typed = [op["type"] for op in ops if "type" in op]
    if len(set(typed)) != len(typed):
        return None
    forbids_flight = any(op["op"] == "add" and op.get("value") == "no flight" for op in ops)
    if forbids_flight and any(
        op["op"] == "lock" and op.get("slot", "").endswith(".transportation") for op in ops
    ):
        return None
    normalized, errors = normalize_ops(ops, previous.trip.days)
    if errors:
        return None
    # No task annotations, cached answer or model-suggested op is available to this replay.
    ctx = TaskContext(task_id=previous.task_id, turn=proposal.spec.turn, plan=plan)
    outcome = apply_ops(previous, normalized, message=user_message, ctx=ctx, require_source=True)
    if outcome.status not in {"ok", "noop"}:
        return None
    return ConstraintUpdate(
        spec=outcome.spec,
        delta=outcome.delta,
        extras={**proposal.extras, **outcome.extras(), "recovery": "explicit_revision"},
    )
