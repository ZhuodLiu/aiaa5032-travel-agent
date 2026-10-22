"""Module interfaces. Each module exposes exactly one class satisfying its
Protocol; anything inside the module is free to change.

Rules of the road (same for every module):
* Pure functions of their inputs: cross-turn state is held by the harness and
  passed back in. No module-level globals that remember earlier calls.
* Modules never call each other. Say what you need in your output
  (``Conflict.pool_keys``, ``RequestSpec.ambiguities``) and D decides.
* Report outcomes in return fields (``SolveResult.status`` ...), not by raising
  or printing. Raise only for programming errors.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from contracts.schemas import (
    CandidateSet,
    Capabilities,
    ConstraintUpdate,
    ExpansionTarget,
    NextAction,
    Plan,
    RepairScope,
    RequestSpec,
    SolveResult,
    ValidationReport,
)


class TaskContext(BaseModel):
    """Per-call context handed to A. ``plan`` is the plan the user is looking
    at, so "keep the hotel I picked" can be resolved to a slot and entity id.
    ``meta`` carries the TravelPlanner task row and, for scripted scenarios,
    the structured revision ops (used by the oracle implementation)."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    turn: int
    history: list[dict[str, str]] = Field(default_factory=list)  # [{"role": "user"|"assistant", "text": ...}]
    plan: Plan | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


@runtime_checkable
class ConstraintManager(Protocol):
    """Module A."""

    capabilities: Capabilities

    def update(self, user_message: str, prev: RequestSpec | None, ctx: TaskContext) -> ConstraintUpdate: ...


@runtime_checkable
class Retriever(Protocol):
    """Module B."""

    capabilities: Capabilities

    def retrieve(self, spec: RequestSpec, k: int) -> CandidateSet: ...

    def expand(self, spec: RequestSpec, candidates: CandidateSet, targets: list[ExpansionTarget]) -> CandidateSet: ...


@runtime_checkable
class Planner(Protocol):
    """Module C."""

    capabilities: Capabilities

    def solve(
        self,
        spec: RequestSpec,
        candidates: CandidateSet,
        prev_plan: Plan | None,
        scope: RepairScope,
        time_limit_s: float,
    ) -> SolveResult: ...


@runtime_checkable
class Validator(Protocol):
    """Module D, validation half. Must not reuse C's solver expressions."""

    def validate(self, spec: RequestSpec, plan: Plan, prev_plan: Plan | None = None) -> ValidationReport: ...


@runtime_checkable
class Policy(Protocol):
    """Module D, orchestration half: maps harness state to the next action."""

    capabilities: Capabilities

    def decide(self, state: dict[str, Any]) -> NextAction: ...
