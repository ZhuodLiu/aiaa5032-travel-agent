# Module C: formal planning and repair (owner: C)

Implement `Planner.solve(spec, candidates, prev_plan, scope, time_limit_s) -> SolveResult`
(`contracts/interfaces.py`).

* `prev_plan is None` or `scope.level == 0`: fresh solve.
* Otherwise repair from `prev_plan`. Level 1 = directly affected slots, 2 = + dependent
  slots, 3 = all unlocked slots. `scope.editable_slots` (from the validator's violations)
  must be editable too. Locks (`spec.locks()`) are never changed.
* Report `status`, `changed_slots`, `optimal`, and on failure a `Conflict` naming the
  constraint ids, slots and **candidate pools** involved. D turns `pool_keys` into
  targeted expansion requests for B.
* Declare `Capabilities(exact=True)` if "infeasible" is a proof within the given
  candidates and scope (complete Z3 search). D only reports proven infeasibility then.
* Cost rules: `common/db.py` (`flight_cost`, `ground_cost`, `meal_cost`, `stay_cost`) mirror
  the official evaluator exactly. All values are integer dollars.
* D's validator re-checks every plan independently and never reads your solver
  expressions. Do not rely on it to catch modelling bugs silently: violations come back
  as repair requests and count against the repair budget.
* Examples: `contracts/examples/c_solve_*.json`. Mock to replace: `mocks/greedy_planner.py`
  (heuristic, `exact=False`).

Register with `@register("planner", "<name>")`. See CONTRIBUTING.md.

## Implementations

* `z3` (`z3_planner.py`) is the exact finite-domain implementation used by
  `configs/full.yaml`. It minimises changed slots during repair, then maximises
  ratings and minimises cost. `greedy` remains available as the heuristic mock.
