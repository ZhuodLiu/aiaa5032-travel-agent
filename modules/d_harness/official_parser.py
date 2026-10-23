"""Parse TravelPlanner-format plans into our typed Plan (inverse of
official_format.py).

Two inputs are supported: the official list of day dicts (what eval.py scores)
and the raw "Day N:" text that TravelPlanner's direct-planning prompt
produces. Entities are resolved exactly like the official evaluator does:
"Name, City" -> the first database row in City whose name contains Name.
Anything that cannot be resolved keeps a marker id ("unresolved:<text>"), so
the validator reports a missing entity instead of the parser silently
dropping it.

Deliberate differences from the official parser, all reported as issues:
attraction lists are split on ";" without dropping the last item (the
official code ignores an attraction that lacks a trailing ";"), and a
trailing "." after a city is stripped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from common.db import TravelDB
from contracts.schemas import DayPlan, Plan, Transport

NAME_CITY = re.compile(r"(.*?),\s*([^,]+)(\(\w[\w\s]*\))?$")  # official get_valid_name_city
FROM_TO = re.compile(r"from\s+(.+?)\s+to\s+([^,]+)(?=[,\s]|$)")  # official extract_from_to
TEXT_KEYS = {
    "current city": "current_city",
    "transportation": "transportation",
    "breakfast": "breakfast",
    "attraction": "attraction",
    "attractions": "attraction",
    "lunch": "lunch",
    "dinner": "dinner",
    "accommodation": "accommodation",
}
UNRESOLVED = "unresolved:"


def before_paren(s: str) -> str:
    m = re.search(r"^(.*?)\([^)]*\)", s)
    return (m.group(1) if m else s).strip()


def leg_city(s: str) -> str:
    """City captured from a transport string; a second leg may follow without a
    comma (the official regex stops only at ","), so also stop at ";"."""
    return before_paren(s.split(";")[0])


def is_empty(v: Any) -> bool:
    return v is None or str(v).strip() in ("", "-")


def split_name_city(text: str) -> tuple[str, str] | None:
    m = NAME_CITY.search(text.strip())
    if not m:
        return None
    return m.group(1).strip(), before_paren(m.group(2).strip()).rstrip(".").strip()


def parse_text_plan(text: str) -> list[dict[str, str]]:
    """'Day 1:\\nCurrent City: ...\\nTransportation: ...' -> official day dicts."""
    days: list[dict[str, str]] = []
    for line in text.splitlines():
        line = line.strip().strip("*").strip()
        if m := re.match(r"^Day\s+(\d+)\s*:?\s*$", line, re.I):
            days.append({"days": int(m.group(1))})
            continue
        if not days or ":" not in line:
            continue
        key, _, value = line.partition(":")
        if (k := TEXT_KEYS.get(key.strip().lower())) is not None:
            days[-1][k] = value.strip()
    return days


@dataclass
class ParseResult:
    plan: Plan
    issues: list[str] = field(default_factory=list)
    unresolved: int = 0


class PlanParser:
    """``lenient=False`` (default) resolves names exactly like the official
    evaluator. ``lenient=True`` additionally retries with the text before the
    first ";" (models often copy "Name, City; Cuisines: ...; Cost: ..." from the
    reference information), standing in for TravelPlanner's GPT-4 post-processing
    of free-text plans. Every lenient fix is reported as an issue."""

    def __init__(self, db: TravelDB, lenient: bool = False):
        self.db = db
        self.lenient = lenient

    def parse(self, days: list[dict[str, Any]], task_id: str, n_days: int, plan_version: int = 1) -> ParseResult:
        issues: list[str] = []
        out: list[DayPlan] = []
        for i, unit in enumerate(days[:n_days]):
            if not isinstance(unit, dict) or is_empty(unit.get("current_city")):
                issues.append(f"day {i + 1}: no current_city")
                continue
            cities = self._cities(str(unit["current_city"]))
            current = f"from {cities[0]} to {cities[1]}" if len(cities) == 2 else cities[0]
            d = i + 1
            out.append(DayPlan(
                day=d,
                current_city=current,
                transportation=self._transport(unit.get("transportation"), cities, d, issues),
                breakfast=self._entity("restaurant", unit.get("breakfast"), f"day{d}.breakfast", issues),
                lunch=self._entity("restaurant", unit.get("lunch"), f"day{d}.lunch", issues),
                dinner=self._entity("restaurant", unit.get("dinner"), f"day{d}.dinner", issues),
                attractions=self._attractions(unit.get("attraction"), d, issues),
                accommodation=self._entity("accommodation", unit.get("accommodation"), f"day{d}.accommodation", issues),
            ))
        plan = Plan(task_id=task_id, plan_version=plan_version, days=out)
        unresolved = sum(1 for e in plan.entity_ids() if e.startswith(UNRESOLVED))
        return ParseResult(plan, issues, unresolved)

    # ------------------------------------------------------------------
    @staticmethod
    def _cities(text: str) -> list[str]:
        if "from" in text and (m := FROM_TO.search(text)):
            return [before_paren(m.group(1)), before_paren(m.group(2))]
        return [before_paren(text)]

    def _entity(self, kind: str, text: Any, slot: str, issues: list[str]) -> str | None:
        if is_empty(text):
            return None
        text = str(text).strip()
        nc = split_name_city(text)
        eid = self.db.resolve(kind, *nc) if nc else None
        if eid is None and self.lenient and ";" in text:
            head = text.split(";")[0].strip()
            nc = split_name_city(head)
            eid = self.db.resolve(kind, *nc) if nc else None
            if eid is not None:
                issues.append(f"{slot}: lenient: dropped text after ';' in {text!r}")
        if eid is None:
            issues.append(f"{slot}: cannot resolve {kind} {text!r}")
            return f"{UNRESOLVED}{text}"
        return eid

    def _attractions(self, text: Any, day: int, issues: list[str]) -> list[str]:
        if is_empty(text):
            return []
        items = [a.strip() for a in str(text).split(";") if a.strip() and a.strip() != "-"]
        if items and not str(text).strip().endswith(";"):
            issues.append(f"day{day}.attractions: no trailing ';' (the official parser ignores the last item)")
        return [e for a in items if (e := self._entity("attraction", a, f"day{day}.attractions", issues))]

    def _transport(self, text: Any, cities: list[str], day: int, issues: list[str]) -> Transport | None:
        if is_empty(text):
            return None
        text = str(text)
        low = text.lower()
        if len(FROM_TO.findall(text)) > 1:
            issues.append(f"day{day}.transportation: several legs in one slot; only the first is represented")
        m = FROM_TO.search(text)
        if m:
            origin, dest = leg_city(m.group(1)), leg_city(m.group(2))
        elif len(cities) == 2:
            origin, dest = cities
        else:
            origin = dest = "?"
        if "flight number" in low:
            fid = text.split("Flight Number: ")[1].split(",")[0].strip() if "Flight Number: " in text else ""
            if not fid or not self.db.exists(fid):
                issues.append(f"day{day}.transportation: unknown flight {fid or text!r}")
                fid = f"{UNRESOLVED}{fid or text}"
            return Transport(mode="flight", origin=origin, dest=dest, flight_id=fid)
        for mode in ("self-driving", "taxi"):
            if mode in low:
                return Transport(mode=mode, origin=origin, dest=dest)
        # A transport is claimed but names no sandbox mode (e.g. "Rental Car").
        # Keep it as "unknown" so it is reported as unverifiable, not as absent.
        issues.append(f"day{day}.transportation: no sandbox mode in {text!r}")
        return Transport(mode="unknown", origin=origin, dest=dest)
