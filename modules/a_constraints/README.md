# Module A: dynamic constraint management (owner: A)

Implement `ConstraintManager.update(user_message, prev, ctx) -> ConstraintUpdate`
(`contracts/interfaces.py`).

* Input: the user's text this turn, the previous `RequestSpec` (None on turn 0), and a
  `TaskContext` carrying the dialogue history and the plan the user is looking at
  (`ctx.plan`), so you can resolve "keep the hotel I picked" to a slot and entity id.
* Output: the new `RequestSpec` (all constraints with status active, withdrawn or replaced)
  plus the `ConstraintDelta`. Put clarification questions in `spec.ambiguities`; the
  harness then asks the user instead of planning.
* Examples: `contracts/examples/a_update_*.json`.
* Replace the mock `mocks/oracle_constraints.py`, which reads gold constraints from the task
  row and structured revision ops. Its ops format is a ready-made annotation schema for
  your multi-turn evaluation set.
* LLM: use `common.llm.LLMClient`, passed to your `__init__` as `llm`. Calls are cached and
  counted toward the turn budget.

Register with `@register("constraint_manager", "<name>")`. See CONTRIBUTING.md.
