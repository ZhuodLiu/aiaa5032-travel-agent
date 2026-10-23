# Contracts changelog

Additive changes (new optional fields, new `extras` keys) do not bump the
version. Removing/renaming a field or changing its meaning bumps the minor
version and must update `contracts/examples/`, `mocks/` and every consumer in
the same PR.

## Unreleased (additive)

- `TransportMode` gains `"unknown"` for external text plans whose transport
  names no sandbox mode (only `modules/d_harness/official_parser.py` emits it;
  planners must not). The validator reports such legs as not in the sandbox.
- `RepairScope.feedback`: human-readable validator evidence for a
  validation-driven repair (one line per failed check). Planners may ignore it.

## 0.1.0 — 2026-10-22

Initial draft by D, following group proposal v3 Table 4.

- `RequestSpec` / `Constraint` / `ConstraintUpdate` (A)
- `CandidateSet` / `CandidatePool` / `ExpansionTarget` (B)
- `Plan` / `DayPlan` / `Transport` (shared)
- `SolveResult` / `RepairScope` / `Conflict` (C)
- `ValidationReport` / `CheckResult` / `NextAction` / `BudgetState` / `TurnResult` (D)
- Entity ids: `F…` for flights, `<kind>_<row>` otherwise. Slots: `day{n}.{field}`.
