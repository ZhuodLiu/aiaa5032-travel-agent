"""Conservative Chinese surface forms for the demo's local RuleParser only."""

from __future__ import annotations

import re
import unicodedata
from calendar import month_name
from datetime import date

_CITIES = {
    "华盛顿": "Washington",
    "默特尔比奇": "Myrtle Beach",
    "默特尔海滩": "Myrtle Beach",
    "美特尔海滩": "Myrtle Beach",
    "圣安娜": "Santa Ana",
    "休斯顿": "Houston",
    "休斯敦": "Houston",
    "阿什维尔": "Asheville",
    "阿什维勒": "Asheville",
    "明尼阿波利斯": "Minneapolis",
    "纽约": "New York",
    "洛杉矶": "Los Angeles",
    "底特律": "Detroit",
    "旧金山": "San Francisco",
    "西雅图": "Seattle",
    "波士顿": "Boston",
    "芝加哥": "Chicago",
    "迈阿密": "Miami",
    "亚特兰大": "Atlanta",
    "费城": "Philadelphia",
    "奥兰多": "Orlando",
    "丹佛": "Denver",
    "拉斯维加斯": "Las Vegas",
    "圣地亚哥": "San Diego",
    "达拉斯": "Dallas",
    "奥斯汀": "Austin",
    "巴尔的摩": "Baltimore",
    "匹兹堡": "Pittsburgh",
    "纳什维尔": "Nashville",
}
_CITY = (
    "(?:"
    + "|".join(map(re.escape, sorted(_CITIES, key=len, reverse=True)))
    + r"|(?:St\.|[A-Z][a-zA-Z'-]*)(?:\s+(?:St\.|[A-Z][a-zA-Z'-]*))*)"
)
_ROUTE = re.compile(
    rf"(?:从|由)?\s*({_CITY})\s*(?:出发\s*[,，]?\s*)?(?:前往|飞往|自驾到|到|去|至|→)\s*({_CITY})"
)
_DIGITS = "零一二三四五六七八九"
_SMALL = r"(?:\d+|[零一二两三四五六七八九十]+)"
_RANGE = re.compile(
    r"(?P<y>20\d{2})[年/-]\s*(?P<m>\d{1,2})[月/-]\s*(?P<d>\d{1,2})[日号]?\s*(?:至|到|~|–|—|-)\s*(?:(?P<ey>20\d{2})[年/-]\s*)?(?:(?P<em>\d{1,2})[月/-]\s*)?(?P<ed>\d{1,2})[日号]?"
)
_MONEY = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_BUDGET = re.compile(
    rf"(?:总?预算|预算上限)(?:上限)?\s*(?:设为|调整为|改为|改成|降到|降至|调到|提高到|增加到|不超过|不能超过|最多|为|是|[:=])?\s*(?:\$\s*({_MONEY})(?:\s*美元)?|({_MONEY})\s*(?:美元|美金|USD))",
    re.I,
)
_PERCENT_VERB = r"降低|减少|削减|下调|压缩|减|增加|提高|上调"
_FRACTION = re.compile(
    rf"(?:总?预算\s*({_PERCENT_VERB})|({_PERCENT_VERB})总?预算)(?:了)?\s*(\d+(?:\.\d+)?)\s*%"
)
_LOCK = re.compile(
    r"(?:保留|锁定|保持|不换|不更换|不要换|不要更换)\s*(?:原有的?|原来的?|原|同一家|这家|当前的?|现有的?)?\s*(?:酒店|住宿|旅馆)(?:不变)?|(?:酒店|住宿|旅馆)(?:保持)?不变"
)
_MEALS = {
    "早餐": "breakfast",
    "早饭": "breakfast",
    "午餐": "lunch",
    "午饭": "lunch",
    "晚餐": "dinner",
    "晚饭": "dinner",
}
_MEAL_SLOT = rf"第\s*({_SMALL})\s*天的?\s*({'|'.join(_MEALS)})"
_CHANGE_MEAL = r"(?:换掉|更换|替换|换一下|换)"
_FILLER = re.compile(
    r"(?:请帮(?:助)?我(?:们)?|请给我(?:们)?|我(?:们)?(?:想要|想|计划|打算)|帮我(?:们)?|请|麻烦|谢谢|规划|安排|制定|行程|旅游|旅行|出游|出行|一(?:份|个|次)|一共|共计|总共|一行|共|并且|同时|并|但是|但|以及|然后|再|把|将|的|在|和|[\s,，。.!！?？:：;；、])"
)


def _number(s: str) -> int:
    s = s.replace("两", "二")
    if s.isdigit():
        return int(s)
    if re.fullmatch("[一二三四五六七八九]?十[一二三四五六七八九]?", s):
        tens, units = s.split("十")
        return (10 * (_DIGITS.index(tens) if tens else 1)) + (_DIGITS.index(units) if units else 0)
    return _DIGITS.index(s) if len(s) == 1 else 0


def adapt_local_request(text: str, *, initial: bool | None = None) -> tuple[str | None, str | None]:
    """Return (parser input, None) or (None, clarification). English is passed through verbatim.

    If provided, ``initial`` disallows interpreting a change as a fresh request or vice versa.
    Chinese input is accepted only when the entire request can be accounted for.
    """
    if not re.search(r"[\u3400-\u9fff]", text):
        return text, None
    remaining = unicodedata.normalize("NFKC", text).strip()

    def take(pattern):
        nonlocal remaining
        match = re.search(pattern, remaining)
        if match:
            remaining = remaining[: match.start()] + " " + remaining[match.end() :]
        return match

    route = take(_ROUTE)
    dates = take(_RANGE)
    people = take(rf"({_SMALL})\s*(?:个|位|名)?\s*人")
    duration = None
    if route or dates:
        duration = take(rf"(?<!第)({_SMALL})\s*天")
    budget = take(_BUDGET)
    absolute = f"Set the budget to ${budget[1] or budget[2]}." if budget else ""
    is_trip = bool(route or dates or people or duration)
    if initial is False and is_trip:
        return None, "本地规则暂不支持在已有行程中更换路线、日期或人数。可以新建对话并提交完整行程。"
    if is_trip or initial is True:
        missing = [
            k
            for k, v in [
                ("出发地和目的地", route),
                ("含年份的起止日期", dates),
                ("人数", people),
                ("美元预算", budget),
            ]
            if not v
        ]
        if missing:
            return None, "请补充" + "、".join(missing) + "，并重新提交完整的旅行请求。"
        if "飞往" in route[0] or "自驾到" in route[0]:
            return None, "这句话指定了交通方式。请使用模型模式处理这项要求，或明确是否接受不限交通方式。"
        try:
            start = date(int(dates["y"]), int(dates["m"]), int(dates["d"]))
            end = date(int(dates["ey"] or dates["y"]), int(dates["em"] or dates["m"]), int(dates["ed"]))
        except ValueError:
            return None, "起止日期中有无效日期，请核对后重新提交完整请求。"
        days = (end - start).days + 1
        if days < 1 or (duration and days != _number(duration[1])) or _number(people[1]) < 1:
            return None, "请核对起止日期、行程天数和人数后重新提交。"
        org, dest = (_CITIES.get(v, v) for v in route.groups())
        result = [
            f"Go from {org} to {dest}, for {_number(people[1])} people, for {days} days starting {month_name[start.month]} {start.day}, {start.year}.",
            absolute,
        ]
    else:
        result = [absolute] if absolute else []
        change = take(_FRACTION)
        if change:
            down = (change[1] or change[2]) in {"降低", "减少", "削减", "下调", "压缩", "减", "降低了"}
            if budget or (down and float(change[3]) >= 100):
                return None, "请明确此次修改后的美元预算，或给出一个有效的调整百分比。"
            result.append(f"{'Reduce' if down else 'Increase'} the budget by {change[3]}%.")
        if take(_LOCK):
            result.append("Keep the hotel.")
        meal = take(_CHANGE_MEAL + r"\s*" + _MEAL_SLOT) or take(_MEAL_SLOT + r"\s*" + _CHANGE_MEAL)
        if meal:
            day = _number(meal[1])
            if day < 1:
                return None, "请说明要更换第几天的餐食。"
            result.append(f"Replace the {_MEALS[meal[2]]} on day {day}.")
        if take(r"(?:再)?便宜(?:一点|点|些)|(?:再)?省点钱"):
            result.append("A bit cheaper?")
    leftover = _FILLER.sub("", remaining)
    if leftover or not result:
        return (
            None,
            f"本地规则暂时无法完整识别“{(leftover or text)[:100]}”。请说明确切要求，或使用模型模式处理原文。",
        )
    return " ".join(result), None
