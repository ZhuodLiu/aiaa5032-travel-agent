"""Closed vocabularies of module A and their normalisers.

Everything that becomes a constraint value is normalised here, so the LLM
parsers, the rule parser and the evaluation all agree on one spelling. The
value sets mirror ``common/rules.py`` (the field specifications shared with
B, C and D): a value outside them could not be checked downstream, so A
rejects it instead of inventing a constraint nobody can enforce.
"""

from __future__ import annotations

import re
from typing import Any

from common import rules
from contracts.schemas import SLOT_FIELDS

HOUSE_RULES = tuple(rules.HOUSE_RULE_FORBIDDEN)  # smoking, parties, children under 10, visitors, pets
ROOM_TYPES = tuple(rules.ROOM_TYPE)  # shared room, not shared room, private room, entire room
TRANSPORT = tuple(rules.TRANSPORT_FORBIDDEN)  # no flight, no self-driving

# The seven cuisines used by TravelPlanner queries, plus restaurant categories
# that appear in the sandbox's comma-separated ``cuisines`` field. Matching is
# the official substring test (common/rules.cuisines_matched), so any of these
# can be checked.
CUISINES = (
    "Chinese", "American", "Italian", "Mexican", "Indian", "Mediterranean", "French",
    "Pizza", "Cafe", "Bakery", "Fast Food", "Desserts", "Seafood", "BBQ", "Tea",
)

# Types the update layer accepts in ``add``. "lock" and "exclude_entity" are
# created by the lock / exclude ops (they need the itinerary), "budget" by the
# budget ops.
ADDABLE_TYPES = ("house_rule", "room_type", "cuisine", "transportation", "preference")
SINGLE_VALUED = ("budget", "room_type")  # a new value replaces the old one
MULTI_VALUED = ("house_rule", "transportation")  # values accumulate, duplicates are no-ops

_HOUSE_RULE_ALIASES = {
    "smoking": "smoking", "smoke": "smoking", "smoker": "smoking", "smokers": "smoking",
    "party": "parties", "parties": "parties",
    "children": "children under 10", "child": "children under 10", "kids": "children under 10",
    "children under 10": "children under 10", "kid": "children under 10", "children under ten": "children under 10",
    "visitor": "visitors", "visitors": "visitors", "guests": "visitors", "guest": "visitors",
    "pet": "pets", "pets": "pets", "dog": "pets", "dogs": "pets", "cat": "pets", "cats": "pets",
}
_ROOM_TYPE_ALIASES = {
    "shared room": "shared room", "shared": "shared room",
    "not shared room": "not shared room", "not shared": "not shared room", "non-shared room": "not shared room",
    "non-shared": "not shared room", "non shared": "not shared room", "no shared room": "not shared room",
    "private room": "private room", "private": "private room",
    "entire room": "entire room", "entire home": "entire room", "entire home/apt": "entire room",
    "entire apartment": "entire room", "entire place": "entire room", "whole place": "entire room",
    "entire": "entire room", "whole home": "entire room", "entire rooms": "entire room",
}
_TRANSPORT_ALIASES = {
    "no flight": "no flight", "no flights": "no flight", "no flying": "no flight", "flight": "no flight",
    "no self-driving": "no self-driving", "no self driving": "no self-driving", "no driving": "no self-driving",
    "self-driving": "no self-driving", "no self-drive": "no self-driving",
}
_FIELD_ALIASES = {
    "accommodation": "accommodation", "accommodations": "accommodation", "hotel": "accommodation",
    "hotels": "accommodation", "stay": "accommodation", "lodging": "accommodation", "room": "accommodation",
    "airbnb": "accommodation",
    "transportation": "transportation", "transport": "transportation", "flight": "transportation",
    "flights": "transportation",
    "breakfast": "breakfast", "lunch": "lunch", "dinner": "dinner",
    "attraction": "attractions", "attractions": "attractions", "sights": "attractions",
}

SLOT_RE = re.compile(r"^day(\d+)\.(" + "|".join(SLOT_FIELDS) + r")$")
ENTITY_RE = re.compile(r"^(F\d+|(restaurant|attraction|accommodation)_\d+)$")


def _key(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text).strip().lower().replace("_", " "))


def house_rule(v: Any) -> str | None:
    return _HOUSE_RULE_ALIASES.get(_key(v))


def room_type(v: Any) -> str | None:
    return _ROOM_TYPE_ALIASES.get(_key(v))


def transport(v: Any) -> str | None:
    return _TRANSPORT_ALIASES.get(_key(v))


def cuisine(v: Any) -> str | None:
    k = _key(v)
    for c in CUISINES:
        if c.lower() == k:
            return c
    return None


def cuisines(v: Any) -> list[str] | None:
    """Normalise a cuisine value (string or list) to a de-duplicated list in
    first-seen order; None if any item is unknown or the list is empty."""
    items = v if isinstance(v, list) else re.split(r",|\band\b", str(v))
    out: list[str] = []
    for item in items:
        if not str(item).strip():
            continue
        c = cuisine(item)
        if c is None:
            return None
        if c not in out:
            out.append(c)
    return out or None


def field(v: Any) -> str | None:
    return _FIELD_ALIASES.get(_key(v))


def slot(v: Any) -> tuple[int, str] | None:
    m = SLOT_RE.match(str(v).strip())
    return (int(m.group(1)), m.group(2)) if m else None


def is_entity_id(v: Any) -> bool:
    return bool(ENTITY_RE.match(str(v).strip()))


def normalize_value(type_: str, value: Any) -> Any:
    """Normalised constraint value, or None when the value is not in the
    vocabulary of ``type_``."""
    if type_ == "house_rule":
        return house_rule(value)
    if type_ == "room_type":
        return room_type(value)
    if type_ == "transportation":
        return transport(value)
    if type_ == "cuisine":
        return cuisines(value)
    if type_ == "preference":
        return value if isinstance(value, dict) and value else None
    if type_ == "lodging_budget":
        return value if type(value) is int and value >= 0 else None
    if type_ == "same_accommodation":
        return True if value is True else None
    if type_ == "budget":
        try:
            n = int(round(float(str(value).replace(",", "").replace("$", ""))))
        except (TypeError, ValueError):
            return None
        return n if n > 0 else None
    return None


def norm_text(text: str) -> str:
    """Lower-case, unify quotes and collapse whitespace: the comparison form
    for provenance spans."""
    t = str(text).lower().replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", t).strip(" .,!?;:\"'")
