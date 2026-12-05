"""Replay fully specified lodging edits against the previous validated state."""

from __future__ import annotations

import re

from contracts.interfaces import TaskContext
from contracts.schemas import ConstraintUpdate, Plan, RequestSpec
from modules.a_constraints.ops import normalize_ops
from modules.a_constraints.update import apply_ops, trip_incomplete

# Split whole clauses without splitting separators inside a monetary amount.
_BOUNDARY = re.compile(r"(?<!\d)[,.]|[,.](?!\d)|[，；;。!?！？]|\band\b|并且|同时", re.I)
_POLITE = re.compile(r"^(?:(?:please|can you|could you) +|请(?:帮我)?|麻烦(?:你)?)")
_HOTEL = r"(?:hotel|lodging|accommodation)"
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
_MONEY = rf"(?:\$\s*{_NUMBER}|{_NUMBER}\s*(?:usd|dollars?|美元|美金))"
_LIMIT = r"(?:at most|no more than|up to|must not exceed|cannot exceed|is capped at)"
_SCOPE = r"(?:both nights|the (?:two|2) nights|the (?:whole|entire) (?:stay|trip)|all nights)"
_TOTAL = r"(?:total|combined)"
_ZH_NIGHTS = r"(?:[两二2]晚|全程|所有晚|整个(?:行程|住宿期间))"
_ZH_LODGING = r"(?:酒店|住宿)(?:费用|费|预算)?"
_ZH_LIMIT = r"(?:最多(?:为)?|不(?:得|能)?超过|上限(?:是|为)?|控制在)"
_ZH_TOTAL = r"(?:加起来|合计|总共|一共|总计)"
_CAP = re.compile(
    rf"(?:the )?{_TOTAL} {_HOTEL} (?:cost|budget|cap)(?: for {_SCOPE})? (?:is(?: now)?|{_LIMIT}) {_MONEY}"
    rf"|(?:cap|limit|set)(?: the)? (?:{_TOTAL} {_HOTEL} (?:cost|budget)|{_HOTEL} (?:costs? )?for {_SCOPE}) "
    rf"(?:at|to) {_MONEY}"
    rf"|(?:spend|pay) {_LIMIT} {_MONEY} (?:in total )?on {_HOTEL} for {_SCOPE}"
    rf"|(?:{_ZH_NIGHTS}的?{_ZH_LODGING}(?:{_ZH_TOTAL})?|{_ZH_LODGING}{_ZH_TOTAL}|(?:住宿|酒店)总(?:额|预算|费用))"
    rf"{_ZH_LIMIT}\s*{_MONEY}(?:以内)?"
)
_DROP_CAP = re.compile(
    rf"(?:remove|drop|withdraw|lift) (?:the |my |our )?(?:{_TOTAL} )?{_HOTEL} "
    r"(?:budget(?: (?:limit|cap))?|spending (?:limit|cap)|cost (?:limit|cap))"
    r"|(?:取消|撤销|去掉)(?:住宿|酒店)(?:费用|的)?(?:总预算|预算上限|预算|总额上限)"
)
_DROP_SAME = re.compile(
    r"(?:we|i) (?:can|may) (?:now )?stay (?:at|in) different (?:hotels|properties)"
    r"|(?:the )?(?:two|2) nights (?:do not|don't) have to be (?:at|in) the same hotel"
    r"|(?:这)?(?:两晚|全程)(?:现在)?(?:不用|不必|不需要)住(?:在)?同一家(?:酒店|旅馆)"
)
_USE_CAP = re.compile(
    r"(?:按|按照)(?:这个|该|上述)(?:总额|上限|预算)(?:来)?安排|use (?:that|this) (?:total|cap)"
)
_KEEP_COSTS = re.compile(
    r"(?:其[他余](?:的)?(?:开销|费用|支出)|其余要求)(?:照旧|(?:保持)?不变)"
    r"|(?:keep|leave) (?:all )?other (?:costs|expenses|requirements) (?:as (?:they are|before)|unchanged)"
    r"|(?:all )?other (?:costs|expenses|requirements) (?:stay the same|remain unchanged)"
)
_TWO = r"(?:both nights|(?:the )?(?:two|2) nights)"
_ONE = r"(?:(?:the |one and the )?same (?:hotel|place|property)|one (?:hotel|place|property))"
_NEW = r"(?:a (?:different|new)|another) (?:hotel|property)"
_SWITCH = re.compile(
    rf"(?:switch|move|change|rebook) {_TWO} (?:over )?to {_NEW}"
    rf"|(?:book|use|choose|find) {_NEW} for {_TWO}"
    r"|(?:把|将)?(?:这)?(?:两|2)晚(?:的住宿|的酒店)?(?:一起|都|统一)?(?:换成|换到|换|改住|改到)"
    r"(?:另一家|另外一家|一家新的|一家不同的)(?:酒店|旅馆)"
)
_SAME = re.compile(
    rf"(?:keep (?:me|us)|stay) (?:in|at) {_ONE} (?:for|throughout) {_SCOPE}"
    rf"|(?:stay|keep (?:me|us)) (?:in|at) {_ONE} (?:for )?{_TWO}"
    r"|(?:两晚|2晚|全程)(?:都)?(?:住在?|安排在)(?:同一家|一家)(?:酒店|旅馆)"
)
_CURRENT = re.compile(
    rf"(?:the )?{_TWO} are (?:at|in) the same hotel"
    rf"|(?:we are|we're|i am|i'm) (?:staying|booked) (?:at|in) the same hotel for {_TWO}"
    r"|(?:目前|现在|原来)(?:两|2)晚(?:都)?住(?:在)?同一家(?:酒店|旅馆)"
)
_TWO_MENTION = re.compile(r"\b(?:both|two|2) nights\b|[两二2]晚")


def _displayed_hotel(previous: RequestSpec, plan: Plan | None) -> bool:
    if plan is None or plan.task_id != previous.task_id or previous.trip.days != 3:
        return False
    slots = {d.day: d.accommodation for d in plan.days}
    # Every referenced night must exist, and the return day cannot add another stay.
    return (
        len(plan.days) == 3
        and slots.keys() == {1, 2, 3}
        and bool(slots[1])
        and slots[1] == slots[2]
        and slots[3] is None
        and not any(slot.endswith(".accommodation") for slot in previous.locks())
    )


def recover_lodging_revision(
    message: str, previous: RequestSpec, proposal: ConstraintUpdate, plan: Plan | None
) -> ConstraintUpdate | None:
    """Recover a lodging-only trip cap or a two-night switch to one new property."""
    if trip_incomplete(previous) or previous.trip.days < 2:
        return None
    parts = [part.strip() for part in _BOUNDARY.split(message) if part.strip()]
    clauses = [_POLITE.sub("", " ".join(part.casefold().split())) for part in parts]
    caps = [i for i, clause in enumerate(clauses) if _CAP.fullmatch(clause) or _DROP_CAP.fullmatch(clause)]
    switches = [i for i, clause in enumerate(clauses) if _SWITCH.fullmatch(clause)]
    allow_different = len(clauses) == 1 and _DROP_SAME.fullmatch(clauses[0]) is not None
    if len(caps) + len(switches) + int(allow_different) != 1:
        return None
    if allow_different:
        if _TWO_MENTION.search(clauses[0]) and previous.trip.days != 3:
            return None
        ops = [{"op": "withdraw", "type": "same_accommodation", "source": parts[0]}]
    elif caps:
        i = caps[0]
        drop = _DROP_CAP.fullmatch(clauses[i]) is not None
        if any(
            j != i and not (_KEEP_COSTS.fullmatch(c) or (not drop and _USE_CAP.fullmatch(c)))
            for j, c in enumerate(clauses)
        ):
            return None
        if _TWO_MENTION.search(clauses[i]) and previous.trip.days != 3:
            return None
        if drop:
            ops = [{"op": "withdraw", "type": "lodging_budget", "source": parts[i]}]
        else:
            amount = re.search(_MONEY, clauses[i])[0]
            ops = [
                {
                    "op": "add",
                    "type": "lodging_budget",
                    "value": int(re.search(_NUMBER, amount)[0].replace(",", "")),
                    "source": parts[i],
                }
            ]
    else:
        i = switches[0]
        if not _displayed_hotel(previous, plan):
            return None
        if any(j != i and not (_SAME.fullmatch(c) or _CURRENT.fullmatch(c)) for j, c in enumerate(clauses)):
            return None
        keep = next((j for j, c in enumerate(clauses) if _SAME.fullmatch(c)), i)
        ops = [
            {"op": "exclude", "field": "accommodation", "source": parts[i]},
            {"op": "add", "type": "same_accommodation", "value": True, "source": parts[keep]},
        ]
    normalized, errors = normalize_ops(ops, previous.trip.days, scoped_lodging=True)
    if errors:
        return None
    ctx = TaskContext(task_id=previous.task_id, turn=proposal.spec.turn, plan=plan)
    outcome = apply_ops(previous, normalized, message=message, ctx=ctx, require_source=True)
    if outcome.status not in {"ok", "noop"}:
        return None
    return ConstraintUpdate(
        spec=outcome.spec,
        delta=outcome.delta,
        extras={**proposal.extras, **outcome.extras(), "recovery": "lodging_revision"},
    )
