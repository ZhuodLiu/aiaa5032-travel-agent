"""D's pre-retrieval review of a revision against the last user-visible state.

The checks can only veto a proposed change and ask a question. They never
produce constraints, alter A's output, or consult annotations or a database.
"""

from __future__ import annotations

import re

from contracts.schemas import Constraint, ConstraintUpdate, Plan, RequestSpec
from modules.a_constraints.rule_parser import detect_room_type

# Only whole requests/clauses that ask for a cheaper trip without specifying
# a target. "Find a cheaper hotel" has an identifiable item and is left to A.
_VAGUE_COST = re.compile(
    r"(?:(?:can|could|would) (?:you|we) |please |let's )*"
    r"(?:make (?:it|this|the (?:trip|plan|itinerary)) (?:a (?:bit|little) |slightly )?(?:cheaper|less expensive)"
    r"|(?:reduce|lower|cut|raise|increase) (?:the |our |my )?(?:total )?budget(?: a (?:bit|little))?"
    r"|(?:a (?:bit|little) )?cheaper|spend (?:a (?:bit|little) )?less)"
    r"|(?:请|麻烦|能不能|可以|希望|再|把)*(?:(?:把)?(?:总?预算)(?:减|降|提|增)(?:少|低|高|加)?(?:一些|一点|点)?"
    r"|(?:行程|旅行)?(?:再)?便宜(?:一些|一点|点)|省(?:一点|点)钱)(?:吗)?"
)
_DEICTIC = re.compile(
    r"(?:(?:can|could|would) you |please )*(?:keep|replace|swap|change|remove) "
    r"(?:it|(?:this|that)(?: one)?|them|those|these)(?: please)?"
    r"|(?:请|麻烦)?(?:保留|留下|换掉|更换|替换|删除)(?:它|它们|这个|那个|这一项|那一项)"
)
_ITEM = re.compile(r"\b(?:hotel|accommodation|breakfast|lunch|dinner|flight|attraction)s?\b|酒店|住宿|早餐|午餐|晚餐|航班|景点")
# Recognize a specific item from the displayed itinerary, such as "the lunch on day 2".
# Full-clause matching keeps a generic preference, hypothetical or negated reference out.
_REFERENCE_PHRASE = re.compile(
    r"(?:(?:i|we) (?:really )?(?:liked?|loved?|disliked?|hated?|enjoy(?:ed)?|"
    r"(?:don't|didn't|do not|did not) (?:like|enjoy)) )?"
    r"(?:(?:the |this |that |my |our )?(?:item (?:on |of )?(?:the )?day|day(?:'s)? item)"
    r"|(?:the |this |that |my |our )item)"
    r"|(?:我(?:们)?(?:很|不太|不)?(?:喜欢|满意)|我(?:们)?讨厌)?(?:day的?item|这家item|那家item|原来(?:的)?item)"
)
_REF_DAY = re.compile(
    r"\bday\s*(\d+)\b|\b(first|second|third|fourth|fifth|\d+(?:st|nd|rd|th))[- ]day\b"
    r"|第\s*([一二三四五六七八九十\d]+)\s*[天日]"
)
_REF_FIELD = {
    "hotel": "accommodation", "酒店": "accommodation", "住宿": "accommodation",
    "早餐": "breakfast", "午餐": "lunch", "晚餐": "dinner",
    "flight": "transportation", "航班": "transportation", "attraction": "attractions", "景点": "attractions",
}
_AMENITY = re.compile(
    r"(?:\b(?:hotel|room|accommodation|lodging)\s+(?:with|has|offers|includes|must (?:have|offer))"
    r"|\b(?:must have|must include|we need|i need|we require))\s+(?:a |an )?"
    r"(?P<en>(?:free )?parking|(?:swimming )?pool|wi-?fi|gym|balcony)\b"
    r"|(?:酒店|住宿|房间)(?:必须|需要|要|得)?(?:提供|带有|有|带)(?P<zh>免费停车(?:位|场)?|游泳池|泳池|健身房|阳台)"
)
_RELEASE = re.compile(
    r"\b(?:unlock|release|lift|remove|drop)\b.{0,25}\b(?:lock|hold)\b|\bunlock\b"
    r"|\b(?:no longer (?:need to )?keep|(?:can|may) (?:now )?(?:be )?change[d]?|free to change)\b"
    r"|(?:解锁|解除(?:这个|这项|原有的)?锁定|解除住宿锁定|取消锁定|不用保留|不再保留|允许更换|可以更换)"
)
_HOTEL = re.compile(r"\b(?:hotels?|accommodations?|lodging)\b|酒店|住宿")
_REPLACE_HOTEL = re.compile(
    r"(?:\b(?:replace|swap|change) (?:my |our |this |the |that )?(?:hotel|accommodation)"
    r"|\b(?:a |some )?(?:different|new|another) (?:hotel|accommodation)"
    r"|(?:换掉|换家|换一家|更换|替换)(?:(?:原来|之前)的|这家|那家|现在的)?(?:酒店|住宿))"
)
_KEEP_HOTEL = re.compile(r"(?:don't|do not|never) (?:replace|change|swap)|(?:不想|不要|不用|不需要)(?:更?换|替换)")
_VALUE_WORDS = {
    "pets": r"pets?|dogs?|cats?|宠物|狗|猫", "smoking": r"smok\w*|吸烟",
    "visitors": r"visitors?|访客", "parties": r"part(?:y|ies)|派对",
    "children under 10": r"child(?:ren)?|kids?|儿童|小孩",
    "no flight": r"flights?|fly(?:ing)?|航班|飞机|乘机",
    "no self-driving": r"driv\w*|rental car|自驾|租车",
}
_REMOVE = re.compile(
    r"\b(?:remove|drop|withdraw|cancel|waive|forget|skip|ignore|relax|allow|no longer|don't care|do not care|"
    r"(?:don't|do not) (?:need|require)|instead|only|again|fine|allowed|anymore)\b"
    r"|取消|撤销|忽略|不再|不需要|无所谓|改成|改为|换成|允许|只要|不限|去掉"
)
_GROUP = {"cuisine": r"cuisines?|food|菜系|口味", "house_rule": r"house rules?|住宿规定",
          "transportation": r"transport(?:ation)? (?:rules?|restrictions?)|交通限制",
          "room_type": r"room types?|房型", "exclude_entity": r"exclusions?|排除项"}
_CLEAR_ALL = re.compile(
    r"\b(?:drop|remove|withdraw|clear|forget) all (?:my |our |prior |previous )?(?:constraints|requirements|restrictions)\b"
    r"|(?:撤销|取消|清除)(?:之前的|原有的)?(?:全部|所有)(?:约束|限制|要求)"
)
_YES = re.compile(r"(?:yes|sure|ok(?:ay)?|go ahead|是|是的|好|好的|可以|确认|同意)")


def _clauses(text: str) -> list[str]:
    return [
        c.strip(" .!?，。！？") for c in
        re.split(r"[,;，；。!?！？]|\b(?:and|but)\b|并且|同时|但是", text.casefold().replace("’", "'"))
        if c.strip(" .!?，。！？")
    ]


def _retained(old: Constraint, current: RequestSpec) -> bool:
    active = current.active(old.type, hard=True)
    if old.type == "cuisine":
        carried = {name for c in active for name in c.value}
        return set(old.value) <= carried
    return any(c.value == old.value for c in active)


_SLOT_WORDS = {
    "accommodation": _HOTEL.pattern, "breakfast": r"breakfast|早餐", "lunch": r"lunch|午餐",
    "dinner": r"dinner|晚餐", "attractions": r"attraction|景点", "transportation": r"transport|flight|交通|航班",
}
_DENY_RELEASE = re.compile(
    r"(?:don't|do not|never|cannot|can't|must not|should not)\s+(?:\w+\s+){0,2}"
    r"(?:unlock|release|withdraw|lift|remove|clear|drop|change|forget)"
    r"|(?:不能|不要|别|禁止|不允许|不可)(?:再)?(?:解锁|解除|取消|清除|更换|撤销)"
)
_DAYS = re.compile(r"\b(?:day|night)\s*(\d+)\b|\b(first|second|third|fourth|fifth|[1-9](?:st|nd|rd|th))"
                   r"\s+(?:day|night)|第\s*([一二三四五六七八九十\d]+)\s*(?:天|晚|夜)|\bday(\d+)\.")
_ORDINAL = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
            **{c: n for n, c in enumerate("零一二三四五六七八九十")}}


def _matches_day(clause: str, slot: str) -> bool:
    target = int(slot.split(".")[0][3:])
    references = [next(x for x in match if x) for match in _DAYS.findall(clause)]
    return not references or any(_ORDINAL.get(ref, re.sub(r"(st|nd|rd|th)$", "", ref)) in (target, str(target))
                                 for ref in references)


def _same_turn_reference(prefix: list[str], plan: Plan) -> bool | None:
    """None means no item was mentioned here, so the previous-turn check still applies."""
    context = " ".join(prefix)
    mentions = _ITEM.findall(context)
    if not mentions:
        return None
    days = _REF_DAY.findall(context)
    if len(mentions) != 1 or len(days) > 1:
        return False
    phrase = _REF_DAY.sub("day", _ITEM.sub("item", prefix[-1]))
    if not _REFERENCE_PHRASE.fullmatch(phrase):
        return False
    field = _REF_FIELD.get(mentions[0], mentions[0])
    if not days:
        return field == "accommodation" and len({d.accommodation for d in plan.days if d.accommodation}) == 1
    raw = next(part for part in days[0] if part)
    day = _ORDINAL.get(raw, re.sub(r"(st|nd|rd|th)$", "", raw))
    value = plan.slots().get(f"day{day}.{field}")
    if field == "transportation":
        return bool(value and value.get("flight_id"))
    return len(value) == 1 if isinstance(value, list) else bool(value)


def _permits_unlock(clauses: list[str], slot: str) -> bool:
    field = slot.split(".")[1]
    return any(_RELEASE.search(c) and not _DENY_RELEASE.search(c) and _matches_day(c, slot)
               and (re.search(_SLOT_WORDS.get(field, re.escape(field)), c)
                    or re.search(r"all (?:the )?locks|全部锁定|所有锁定", c))
               for c in clauses)


def _clear_all(clauses: list[str]) -> bool:
    return any(_CLEAR_ALL.search(c) and not _DENY_RELEASE.search(c) for c in clauses)


_ROOM_WORDS_ZH = re.compile(r"非合住房(?:间)?|不合住房(?:间)?|独立房(?:间)?|整套(?:公寓|住房|房源)|合住房(?:间)?|合住")
_ROOM_VALUES_ZH = {"非": "not shared room", "不": "not shared room", "独": "private room",
                   "整": "entire room", "合": "shared room"}
_ANY_ROOM = re.compile(
    r"(?:(?:i(?: am|'m)|we(?: are|'re)) (?:fine|ok(?:ay)?) with )?"
    r"(?:any (?:room type|(?:type|kind) of room)|all room types)(?: (?:is|are|will be) (?:fine|ok(?:ay)?|acceptable))?(?: now)?"
    r"|(?:the )?room type (?:no longer matters|does(?: not|n't) matter(?: (?:to (?:me|us)|anymore|any longer))*)"
    r"|(?:(?:i|we) (?:do not|don't|no longer) (?:care about|mind) (?:the )?room type)(?: anymore)?"
    r"|(?:(?:i|we) have )?no (?:room[- ]type preference|preference (?:on|about|for) (?:the )?room type)"
    r"|(?:取消|撤销)(?:之前的|原有的)?房型(?:要求|限制)|房型(?:不限|不再限制|无所谓)|(?:任何|什么)房型都(?:可以|行)"
)
_SET_ROOM = re.compile(
    r"(?:(?:please |now |let's )*(?:(?:book|choose|reserve|select|(?:switch|change)(?: (?:the|my|our) room type)? to|require|use)"
    r"|(?:i|we) (?:now )?(?:want|need|require|would like)(?: to (?:book|stay in))?) (?:only )?(?:(?:a|an|the) )?ROOM"
    r"|ROOM (?:only|is required|is mandatory)|only ROOM)"
    r"(?: only)?(?: (?:now|instead|please))?"
    r"|(?:请|现在|我们|我)*(?:改为|改成|换成|要|只要|只住|预订|安排)(?:一间|一套)?ROOM(?:即可)?"
)
_DROP_ROOM = re.compile(
    r"(?:(?:i|we) (?:no longer|don't|do not) (?:require|need) (?:a |an |the )?ROOM(?: anymore)?"
    r"|(?:remove|drop|withdraw|cancel) (?:the |our |my )?ROOM (?:requirement|restriction))"
    r"|(?:不再要求|不再需要|取消|撤销)ROOM(?:的?(?:要求|限制))?"
)
_ACCEPT_ROOM = re.compile(
    r"(?:a |an )?ROOM (?:is|are|would be) (?:also )?(?:fine|ok(?:ay)?|acceptable|allowed)(?: (?:now|too|again))?"
    r"|(?:(?:i|we) (?:can accept|(?:do not|don't|no longer) mind)|(?:i(?: am|'m)|we(?: are|'re)) (?:fine|ok(?:ay)?) with)"
    r" (?:a |an )?ROOM(?: (?:now|too|anymore))?"
    r"|ROOM(?:现在)?(?:也)?(?:可以|行|能接受)(?:了)?|(?:现在)?(?:也)?(?:可以|能接受)ROOM(?:了)?"
)


def explicit_room_change(clause: str, previous_value: str) -> tuple[str, str | None] | None:
    """Recognize a complete assertion about the single-valued hard room-type filter."""
    clause = clause.strip(" .!?。！？").casefold().replace("’", "'")
    if _ANY_ROOM.fullmatch(clause):
        return "withdraw", None
    room = detect_room_type(clause)
    if room:
        value, span = room
    elif sharing := re.search(r"\bsharing (?:a )?rooms?\b", clause):
        value, span = "shared room", sharing.group()
    elif found := _ROOM_WORDS_ZH.search(clause):
        span = found.group()
        value = _ROOM_VALUES_ZH[span[0]]
    else:
        return None
    # Match the surrounding instruction, not just the room noun; a conditional,
    # negated or unrelated mention does not authorize deleting the old condition.
    frame = clause.replace(span, "ROOM", 1)
    if _SET_ROOM.fullmatch(frame):
        return "set", value
    if previous_value == value and _DROP_ROOM.fullmatch(frame):
        return "withdraw", None
    if previous_value == "not shared room" and value == "shared room" and _ACCEPT_ROOM.fullmatch(frame):
        # The old filter excludes exactly this one database category. Admitting
        # it as an option removes the filter; it does not make sharing mandatory.
        return "withdraw", None
    return None


def _room_change_matches(old: Constraint, current: RequestSpec, clauses: list[str]) -> bool:
    """Check both intent and scope before dropping a trip-wide hard room filter."""
    qualifier = r"(?:only )?(?:on |for )?(?:the )?(?:first|second|third|last|one|single|[\d]+(?:st|nd|rd|th)?) (?:night|day)s?"
    if any(re.search(r"\b(?:if|unless)\b|如果|除非", c) or
           re.fullmatch(qualifier + r"(?: only)?|(?:仅|只限|仅限)?第[一二三\d]+[天晚夜]", c) for c in clauses):
        return False
    requested = []
    for clause in clauses:
        intent = explicit_room_change(clause, old.value)
        if intent is not None:
            requested.append(intent)
        elif detect_room_type(clause) or _ROOM_WORDS_ZH.search(clause) or re.search(r"room[- ]types?|房型", clause):
            # An unresolved qualification or competing room instruction invalidates
            # a seemingly clear withdrawal elsewhere in the same message.
            return False
    rooms = current.active("room_type", hard=True)
    proposed = ("set", rooms[-1].value) if rooms else ("withdraw", None)
    return set(requested) == {proposed} or (bool(rooms) and requested == [("withdraw", None), proposed])


def _allows_loss(old: Constraint, current: RequestSpec, clauses: list[str]) -> bool:
    """Look for evidence about the particular hard value that would disappear."""
    if old.type == "budget":
        if current.budget() is None:
            return any(re.search(r"budget|cap|预算|上限", c) and _REMOVE.search(c)
                       and not _DENY_RELEASE.search(c) for c in clauses)
        for clause in clauses:
            if re.search(r"keep (?:the |my |our )?budget|预算(?:保持)?不变", clause):
                continue
            explicit_cap = re.search(r"\b(?:budget|spending cap|total cost)\b|预算|总价", clause)
            if _ITEM.search(clause) and not explicit_cap:
                continue  # A price attached to a hotel or meal doesn't change the trip budget.
            if re.search(r"[$%]|dollars?|percent|half|double|美元|百分之|一半|四分之|折|\d", clause) and (
                explicit_cap or re.search(r"cut|reduce|increase|raise|lower|add|[$%]|dollars?|percent|美元|百分之|一半|折", clause)
                or re.fullmatch(r"[\d ,.]+", clause)
            ):
                return True
        return False
    if old.type == "room_type":
        # Replacing a single-valued room type also removes the previous type.
        for room in current.active("room_type", hard=True):
            if any(str(room.value).casefold() in c or re.search(r"改(?:为|成)(?:独立|整套|合住)", c) for c in clauses):
                return True
    release_clauses = [c for c in clauses if _REMOVE.search(c) and not _DENY_RELEASE.search(c)]
    if any(re.search(r"(?:all|any|所有|全部)", c) and re.search(_GROUP[old.type], c) for c in release_clauses):
        return True
    if old.type == "cuisine":
        carried = {v for entry in current.active("cuisine", hard=True) for v in entry.value}
        lost = set(old.value) - carried
        if any(re.search(r"(?:don't care|do not care|no longer care|无所谓|不在意)", c)
               and re.search(_GROUP["cuisine"], c) for c in release_clauses):
            return True
        return all(any(str(v).casefold() in c for c in release_clauses) for v in lost)
    names = _VALUE_WORDS.get(str(old.value), re.escape(str(old.value).casefold()))
    return any(re.search(names, c) for c in release_clauses)


def revision_guard(
    user_message: str,
    previous: RequestSpec | None,
    update: ConstraintUpdate,
    plan: Plan | None,
    history: list[dict[str, str]] | None = None,
    *,
    precise: bool = False,
) -> tuple[str, str] | None:
    """Return a stable reason and a question if D cannot safely proceed."""
    if previous is None or not previous.trip.dest or update.spec.ambiguities:
        return None
    clauses = _clauses(user_message)
    chinese = bool(re.search(r"[\u3400-\u9fff]", user_message))
    latest = next((m["text"] for m in reversed(history or []) if m["role"] == "user"), "")
    last_question = " ".join(previous.ambiguities).casefold()
    # A bare yes answers only a concrete yes/no question. A question asking
    # for an amount, a particular item or a replacement value is still open.
    yes = len(clauses) == 1 and bool(_YES.fullmatch(clauses[0]))
    if yes and any(last_question.startswith(prefix) for prefix in (
        "what total budget", "which itinerary item", "your confirmed requirement",
        "希望把总预算", "你指的是哪一天", "之前确认的要求是",
    )):
        return "missing_clarification_detail", previous.ambiguities[0]
    confirming_unlock = (yes and len(previous.ambiguities) == 1
                         and bool(re.search(r"should i release (?:that|the|this|the accommodation) lock|要解除.*锁定", last_question)))
    replace_referenced_hotel = False
    for i, clause in enumerate(clauses):
        if _VAGUE_COST.fullmatch(clause) and not any(
            re.fullmatch(r"(?:say |maybe |by |to |例如|比如|降到|减去|减少|改为|降至)*"
                         r"(?:[$￥]\s*)?[\d,.]+\s*(?:dollars?|percent|%|美元|美金)?", part)
            for part in clauses
        ):
            q = "希望把总预算改为多少美元，或调整多少金额或百分比？" if chinese else (
                "What total budget should I use, or by what amount or percentage should I change it?"
            )
            return "unspecified_budget", q
        sentences = re.split(r"\.\s+", clause)
        if _DEICTIC.fullmatch(sentences[-1]):
            # An initial itinerary request can name many requirements but never
            # refers to a previously shown item. Later revisions may establish one.
            focus = last_question or (latest.casefold() if previous.turn > 0 else "")
            prefix = [*clauses[:i], *sentences[:-1]]
            local = _same_turn_reference(prefix, plan) if plan else None
            resolved = local if local is not None else len(set(_ITEM.findall(focus))) == 1
            if plan is None or not resolved:
                q = "你指的是哪一天的哪一项，例如第二天的早餐或酒店？" if chinese else (
                    "Which itinerary item do you mean? Please name the item and its day, such as day two's breakfast."
                )
                return "unresolved_item", q
            if local and _HOTEL.search(prefix[-1]) and not re.search(r"\bkeep\b|保留|留下", sentences[-1]):
                replace_referenced_hotel = True
        amenity = _AMENITY.search(clause)
        if amenity and not re.search(
            r"\b(?:no longer|don't (?:want|need|require|care)|do not (?:want|need|require|care)|"
            r"doesn't (?:need|have) to|without|optional|ideally|if possible)\b|不需要|不用|不要求|最好|如果可以", clause
        ):
            feature = amenity["en"] or amenity["zh"]
            q = (f"住宿数据无法核实“{feature}”。可以按其余已确认的条件继续吗？" if chinese else
                 f"The accommodation data cannot verify {feature}. May I proceed with the other requirements?")
            return "unverifiable_amenity", q

    # A lock is released only for the addressed item. In particular, asking
    # for a different hotel in a later turn does not silently revoke its lock.
    old_locks = previous.locks()
    new_locks = update.spec.locks()
    text_clauses = [last_question] if confirming_unlock else clauses

    for slot, old_value in old_locks.items():
        if new_locks.get(slot) == old_value or _permits_unlock(text_clauses, slot) or _clear_all(text_clauses):
            continue
        q = (f"之前锁定了 {slot}。这次要解除这个锁定吗？如果还有其他改动，请一并重新说明。" if chinese else
             f"You previously locked {slot}. Should I release that lock? Please restate any other changes you want to make with it.")
        return "unconfirmed_unlock", q

    if plan:
        hotel_slots = {s for s, value in plan.slots().items() if s.endswith(".accommodation") and value}
        if hotel_slots and hotel_slots <= old_locks.keys() and not any(
            _permits_unlock(text_clauses, slot) for slot in hotel_slots
        ) and (replace_referenced_hotel or any(
            _REPLACE_HOTEL.search(c) and not _KEEP_HOTEL.search(c) for c in clauses
        )):
            q = ("之前确认要保留酒店。这次要解除住宿锁定并更换酒店吗？" if chinese else
                 "You previously asked to keep the hotel. Should I release the accommodation lock and replace it?")
            return "locked_replacement", q

    for old in previous.active(hard=True):
        if old.type not in {"budget", *_GROUP} or _retained(old, update.spec) or _clear_all(clauses):
            continue
        if precise and old.type == "room_type":
            # The canonical type in a proposal can differ from the user's words.
            # A proposed withdrawal must match an explicit relaxation, and a
            # replacement must match the requested replacement value.
            if _room_change_matches(old, update.spec, clauses):
                continue
        elif _allows_loss(old, update.spec, clauses):
            continue
        q = (f"之前确认的要求是 {old.type} = {old.value}。请重新说明这次要做的修改，以及这项要求应保留、替换为什么值或撤销。" if chinese else
             f"Your confirmed requirement was {old.type} = {old.value}. Please restate your requested changes and say whether to keep, replace or remove this requirement.")
        return "unconfirmed_constraint_change", q
    return None
