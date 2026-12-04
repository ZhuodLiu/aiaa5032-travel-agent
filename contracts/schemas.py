"""Versioned JSON contracts between modules A (constraints), B (candidates),
C (planning) and D (validation + orchestration).

Conventions
-----------
* Entity ids: flights use the dataset's own ``Flight Number`` (``"F0001234"``);
  restaurants / accommodations / attractions use ``"<kind>_<row>"`` where
  ``row`` is the row index in the clean CSV (see common/db.py). Everyone uses
  the same CSV files, so ids are stable across the team.
* Slots: ``"day{n}.{field}"`` with field in SLOT_FIELDS, e.g. ``"day2.lunch"``.
  Change counting, locks, repair scopes and violations all address slots.
* Money: integer US dollars (the TravelPlanner database has no cents).
* Every output model has ``extras`` for module-specific additions that are not
  (yet) part of the contract. Promote a field out of ``extras`` via a PR.
* Unknown top-level fields are rejected (``extra="forbid"``) to catch typos.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = "0.1.0"

SLOT_FIELDS = ("transportation", "breakfast", "lunch", "dinner", "attractions", "accommodation")

EntityKind = Literal["flight", "restaurant", "attraction", "accommodation"]
# "unknown" is produced only when parsing external text plans whose transport
# names no sandbox mode (e.g. "Rental Car"); planners must never emit it.
TransportMode = Literal["flight", "self-driving", "taxi", "unknown"]


class Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Capabilities(Base):
    """What an implementation supports. D's policy adapts to these flags."""

    name: str
    version: str = "0"
    uses_llm: bool = False
    supports_locks: bool = False
    supports_min_change: bool = False
    supports_repair_scope: bool = False
    supports_expansion: bool = False
    # Planner only: "infeasible" is a proof (complete search) within the given
    # candidates and scope. Heuristic planners leave this False, and D then
    # never reports infeasibility as proven.
    exact: bool = False


# --------------------------------------------------------------------------- A
ConstraintType = Literal[
    "budget",  # value: int dollars (total trip budget, <=)
    "lodging_budget",  # total accommodation cost for all people and nights, in USD
    "same_accommodation",  # all nights must use the same lodging entity
    "transportation",  # value: "no flight" | "no self-driving"
    "house_rule",  # value: "smoking" | "parties" | "children under 10" | "visitors" | "pets"
    "room_type",  # value: "shared room" | "not shared room" | "private room" | "entire room"
    "cuisine",  # value: list[str] of cuisines that must all appear
    "lock",  # value: {"slot": "day1.accommodation", "value": "accommodation_12"} (value = Plan.slot_value(slot))
    "exclude_entity",  # value: entity id the user asked to replace
    "preference",  # soft; value: free-form dict, e.g. {"field": "rating", "goal": "max"}
]

ConstraintStatus = Literal["active", "withdrawn", "replaced"]


class Constraint(Base):
    id: str
    type: ConstraintType
    value: Any
    hard: bool = True
    source: str = ""  # user text that introduced the constraint
    turn: int = 0  # turn in which it was introduced
    status: ConstraintStatus = "active"
    extras: dict[str, Any] = Field(default_factory=dict)


    @model_validator(mode="after")
    def validate_lodging_value(self):
        if self.type == "lodging_budget" and (type(self.value) is not int or self.value < 0):
            raise ValueError("lodging_budget must be a nonnegative integer in USD")
        if self.type == "same_accommodation" and self.value is not True:
            raise ValueError("same_accommodation requires true")
        return self


class TripFrame(Base):
    """Fixed frame of the task (TravelPlanner fields). Not a constraint: it
    cannot be withdrawn, only the whole task can be replaced."""

    org: str
    dest: str
    days: int
    dates: list[str]
    people_number: int
    visiting_city_number: int = 1


class RequestSpec(Base):
    schema_version: str = SCHEMA_VERSION
    task_id: str
    turn: int
    constraint_version: int
    trip: TripFrame
    constraints: list[Constraint] = Field(default_factory=list)
    ambiguities: list[str] = Field(default_factory=list)  # questions for the user; non-empty => clarify
    extras: dict[str, Any] = Field(default_factory=dict)

    def active(self, type_: ConstraintType | None = None, hard: bool | None = None) -> list[Constraint]:
        out = [c for c in self.constraints if c.status == "active"]
        if type_ is not None:
            out = [c for c in out if c.type == type_]
        if hard is not None:
            out = [c for c in out if c.hard == hard]
        return out

    def budget(self) -> int | None:
        b = self.active("budget", hard=True)
        return int(b[-1].value) if b else None

    def lodging_budget(self) -> int | None:
        return min((c.value for c in self.active("lodging_budget", hard=True)), default=None)

    def locks(self) -> dict[str, Any]:
        """slot -> locked slot value (same shape as Plan.slot_value)."""
        return {c.value["slot"]: c.value["value"] for c in self.active("lock")}

    def excluded(self) -> set[str]:
        return {str(c.value) for c in self.active("exclude_entity")}


class ConstraintDelta(Base):
    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    modified: list[str] = Field(default_factory=list)


class ConstraintUpdate(Base):
    """Output of A for one turn."""

    spec: RequestSpec
    delta: ConstraintDelta
    extras: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- B
class CandidatePool(Base):
    """One retrieval bucket. Keys follow ``"<kind>:<qualifier>"``:
    ``flight:out``, ``flight:back``, ``restaurant:<City>``,
    ``attraction:<City>``, ``accommodation:<City>``."""

    key: str
    kind: EntityKind
    ids: list[str]
    scores: dict[str, float] = Field(default_factory=dict)
    filters: list[str] = Field(default_factory=list)  # human-readable filters applied
    total_matching: int | None = None  # rows in the DB matching the filters
    exhausted: bool = False  # nothing more to fetch for these filters


class ExpansionTarget(Base):
    pool_key: str
    reason: str  # e.g. "budget", "cuisine:Chinese", "accommodation_capacity"
    hint: dict[str, Any] = Field(default_factory=dict)  # e.g. {"max_price": 120}
    k: int = 10


class ExpansionRecord(Base):
    target: ExpansionTarget
    added_ids: list[str]
    exhausted: bool


class CandidateSet(Base):
    schema_version: str = SCHEMA_VERSION
    task_id: str
    constraint_version: int
    candidate_version: int
    pools: dict[str, CandidatePool]
    expansions: list[ExpansionRecord] = Field(default_factory=list)
    extras: dict[str, Any] = Field(default_factory=dict)

    def ids(self, kind: EntityKind) -> list[str]:
        out: list[str] = []
        for p in self.pools.values():
            if p.kind == kind:
                out.extend(p.ids)
        return out


# ------------------------------------------------------------------------ Plan
class Transport(Base):
    mode: TransportMode
    origin: str
    dest: str
    flight_id: str | None = None  # required when mode == "flight"


class DayPlan(Base):
    day: int
    current_city: str  # "X" or "from X to Y" (official TravelPlanner convention)
    transportation: Transport | None = None
    breakfast: str | None = None  # restaurant id
    lunch: str | None = None
    dinner: str | None = None
    attractions: list[str] = Field(default_factory=list)  # attraction ids
    accommodation: str | None = None  # accommodation id

    def is_travel_day(self) -> bool:
        return self.current_city.startswith("from ")

    def cities(self) -> list[str]:
        if self.is_travel_day():
            body = self.current_city[len("from ") :]
            a, _, b = body.partition(" to ")
            return [a.strip(), b.strip()]
        return [self.current_city.strip()]


class Plan(Base):
    schema_version: str = SCHEMA_VERSION
    task_id: str
    plan_version: int
    days: list[DayPlan]
    extras: dict[str, Any] = Field(default_factory=dict)

    def day(self, n: int) -> DayPlan:
        for d in self.days:
            if d.day == n:
                return d
        raise KeyError(f"day {n} not in plan")

    def slot_value(self, slot: str) -> Any:
        """JSON-shaped value of one slot: entity id (str), list of attraction
        ids, Transport as dict, or None."""
        day_s, _, field = slot.partition(".")
        v = getattr(self.day(int(day_s.removeprefix("day"))), field)
        if isinstance(v, Transport):
            return v.model_dump(mode="json")
        if isinstance(v, list):
            return list(v)
        return v

    def slots(self) -> dict[str, Any]:
        """Flatten to {"day1.lunch": "restaurant_12", ...} for change counting."""
        return {f"day{d.day}.{f}": self.slot_value(f"day{d.day}.{f}") for d in self.days for f in SLOT_FIELDS}

    def entity_ids(self) -> list[str]:
        out: list[str] = []
        for d in self.days:
            if d.transportation and d.transportation.flight_id:
                out.append(d.transportation.flight_id)
            out += [x for x in (d.breakfast, d.lunch, d.dinner, d.accommodation) if x]
            out += d.attractions
        return out

    def changed_slots(self, other: Plan | None) -> list[str]:
        if other is None:
            return []
        a, b = self.slots(), other.slots()
        return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


# --------------------------------------------------------------------------- C
SolveStatus = Literal["feasible", "infeasible", "timeout", "unknown", "error"]


class RepairScope(Base):
    """Which slots C may change. level 0 = fresh solve (everything open);
    1 = directly affected slots; 2 = plus dependent slots (same day,
    transport<->accommodation); 3 = all unlocked slots."""

    level: int = 0
    editable_slots: list[str] | None = None  # None => all unlocked slots
    frozen_slots: list[str] = Field(default_factory=list)
    # validator evidence for this repair ("day2.lunch: unique_restaurants ..."), for planners that use it
    feedback: list[str] = Field(default_factory=list)


class Conflict(Base):
    constraint_ids: list[str] = Field(default_factory=list)
    slots: list[str] = Field(default_factory=list)
    pool_keys: list[str] = Field(default_factory=list)  # candidate pools implicated (hint for B)
    message: str = ""


class SolveResult(Base):
    schema_version: str = SCHEMA_VERSION
    task_id: str
    status: SolveStatus
    plan: Plan | None = None
    total_cost: int | None = None  # solver's own estimate; D recomputes independently
    changed_slots: list[str] = Field(default_factory=list)  # vs. the previous plan
    preference_score: float | None = None
    optimal: bool | None = None
    scope: RepairScope = Field(default_factory=RepairScope)
    conflict: Conflict | None = None
    solver_time_ms: int = 0
    message: str = ""
    extras: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- D
CheckStatus = Literal["pass", "fail", "unknown"]
Verdict = Literal["pass", "violation", "insufficient_info"]


class CheckResult(Base):
    check: str  # e.g. "entity_exists", "budget", "lock", "cuisine"; "ext_*" = beyond official rules
    status: CheckStatus
    slot: str | None = None
    constraint_id: str | None = None
    actual: Any = None
    expected: Any = None
    message: str = ""


class ValidationReport(Base):
    schema_version: str = SCHEMA_VERSION
    task_id: str
    plan_version: int
    verdict: Verdict
    checks: list[CheckResult] = Field(default_factory=list)
    recomputed_cost: int | None = None
    violated_slots: list[str] = Field(default_factory=list)
    missing_data: list[str] = Field(default_factory=list)
    extras: dict[str, Any] = Field(default_factory=dict)

    def failures(self) -> list[CheckResult]:
        return [c for c in self.checks if c.status == "fail"]


ActionType = Literal[
    "call_a",
    "call_b_retrieve",
    "call_b_expand",
    "call_c_solve",
    "call_c_repair",
    "clarify",
    "finish_success",
    "finish_failure",
]


class NextAction(Base):
    action: ActionType
    reason: str
    params: dict[str, Any] = Field(default_factory=dict)


class BudgetState(Base):
    """Global execution budget for one request turn (proposal §6.4)."""

    tool_calls: int = 0
    max_tool_calls: int = 20
    repair_rounds: int = 0
    max_repair_rounds: int = 3
    expansions: int = 0
    max_expansions: int = 2
    elapsed_s: float = 0.0
    max_elapsed_s: float = 120.0
    solver_time_limit_s: float = 15.0
    llm_calls: int = 0
    llm_tokens: int = 0
    llm_cost_usd: float = 0.0

    def exhausted(self) -> str | None:
        if self.tool_calls >= self.max_tool_calls:
            return "max_tool_calls"
        if self.elapsed_s >= self.max_elapsed_s:
            return "max_elapsed_s"
        return None


Outcome = Literal["success", "clarify", "failure"]


class TurnResult(Base):
    """What the harness returns to the UI / evaluation runner for one turn."""

    task_id: str
    turn: int
    outcome: Outcome
    plan: Plan | None = None
    spec: RequestSpec | None = None
    validation: ValidationReport | None = None
    changed_slots: list[str] = Field(default_factory=list)
    message: str = ""
    questions: list[str] = Field(default_factory=list)
    budget: BudgetState = Field(default_factory=BudgetState)
    trace_path: str | None = None
    extras: dict[str, Any] = Field(default_factory=dict)
