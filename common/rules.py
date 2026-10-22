"""Field specifications shared by retrieval filters, planners and the
validator: how a constraint value maps onto database fields. These mirror
evaluation/hard_constraint.py in the official TravelPlanner code.

Sharing *field specifications* is allowed by the proposal (§4.5); sharing
*solver expressions* between C and D is not. A bug here would be shared by
everyone, which is why D also measures agreement with the official evaluator.
"""

from __future__ import annotations

# constraint value -> (predicate on accommodations.room_type)
ROOM_TYPE = {
    "shared room": lambda rt: rt == "Shared room",
    "not shared room": lambda rt: rt != "Shared room",
    "private room": lambda rt: rt == "Private room",
    "entire room": lambda rt: rt == "Entire home/apt",
}

ROOM_TYPE_SQL = {
    "shared room": "room_type = 'Shared room'",
    "not shared room": "room_type != 'Shared room'",
    "private room": "room_type = 'Private room'",
    "entire room": "room_type = 'Entire home/apt'",
}

# constraint value -> the house-rule text that forbids it
HOUSE_RULE_FORBIDDEN = {
    "smoking": "No smoking",
    "parties": "No parties",
    "children under 10": "No children under 10",
    "visitors": "No visitors",
    "pets": "No pets",
}

TRANSPORT_FORBIDDEN = {
    "no flight": "flight",
    "no self-driving": "self-driving",
}


def room_type_ok(value: str, room_type: str) -> bool:
    if value not in ROOM_TYPE:
        raise ValueError(f"unknown room type constraint {value!r}")
    return ROOM_TYPE[value](room_type)


def house_rule_ok(value: str, house_rules: str | None) -> bool:
    if value not in HOUSE_RULE_FORBIDDEN:
        raise ValueError(f"unknown house rule constraint {value!r}")
    return HOUSE_RULE_FORBIDDEN[value] not in str(house_rules or "")


def cuisines_matched(wanted: list[str], cuisines: str | None) -> set[str]:
    """Official semantics: substring test against the comma-separated field."""
    text = str(cuisines or "")
    return {c for c in wanted if c in text}


def transport_allowed(value: str, mode: str) -> bool:
    if value not in TRANSPORT_FORBIDDEN:
        raise ValueError(f"unknown transportation constraint {value!r}")
    return TRANSPORT_FORBIDDEN[value] != mode


def modes_conflict(modes: set[str]) -> bool:
    """Official commonsense rule: self-driving cannot be mixed with flights or taxis."""
    return "self-driving" in modes and bool(modes & {"flight", "taxi"})
