# Contributing

Step-by-step team guide in Chinese (setup, daily git workflow, worked
examples, experiment rules, FAQ): [GUIDE.zh-CN.md](GUIDE.zh-CN.md).

## Module boundaries

You own your module's package. Inside it, change anything at any time. What crosses
the boundary is fixed by `contracts/`:

1. **One entry point per module**, matching its Protocol in `contracts/interfaces.py`
   (`ConstraintManager.update`, `Retriever.retrieve/expand`, `Planner.solve`).
2. **Pure functions of their inputs.** The harness keeps cross-turn state (previous
   constraints, accepted plan, candidates) and passes it in. No module-level globals
   that remember earlier calls.
3. **Modules never call each other.** Say what you need in your output
   (`SolveResult.conflict.pool_keys`, `RequestSpec.ambiguities`) and D decides who runs next.
4. **Outcomes go in return fields**, not exceptions or prints: e.g.
   `SolveResult.status` in `feasible | infeasible | timeout | unknown | error` with a message.
   Raise only for programming errors.

Shared infrastructure lives in `common/` (owned by D): `db.py` (entities by id and
the official cost rules), `rules.py` (constraint-to-field mappings), `llm.py` (cached,
cost-counted LLM client) and `trace.py`. Use these instead of writing your own, so that
results stay comparable across configurations.

## Plugging in your implementation

```python
# modules/c_planner/z3_planner.py
from contracts.registry import register
from contracts.schemas import Capabilities

@register("planner", "z3")
class Z3Planner:
    capabilities = Capabilities(name="z3", exact=True, supports_locks=True,
                                supports_min_change=True, supports_repair_scope=True)

    def __init__(self, db, **params): ...
    def solve(self, spec, candidates, prev_plan, scope, time_limit_s): ...
```

1. Add your package to `_PACKAGES` in `contracts/registry.py` (one line).
2. Point a config at it: `modules: {planner: z3}` and put your settings under
   `params: {planner: {...}}`. Those settings arrive as keyword arguments to `__init__`.
3. Run `pytest -m "not db"`: the contract tests build every config and check that
   your class satisfies its Protocol.
4. Try it end to end: `scripts/run_experiment.py --config <your config> --split dev`.

Several implementations may coexist (`z3_feasibility`, `z3_local_repair`, ...).
Ablations are config changes, never `if` branches on experiment names.

`Capabilities` is how the harness adapts. For example, D reports infeasibility as
*proven* only if the planner declares `exact=True`.

## Changing the contracts

* **Adding** an optional field or an `extras` key: open a PR, no version bump.
  Prototype new outputs in `extras` first and promote them once they are stable.
* **Removing, renaming or changing the meaning** of a field: bump `SCHEMA_VERSION`,
  update `contracts/CHANGELOG.md`, regenerate `contracts/examples/`
  (`scripts/export_examples.py`), and update every consumer and mock **in the same PR**.
* PRs touching `contracts/`, `common/` or `modules/d_harness/` wait for D's review
  before merging.

## Branches, PRs, CI

* Never push to `main` directly; every change goes through a PR. This is a team rule,
  not a technical guard: branch protection and CODEOWNERS enforcement need GitHub Pro
  for private repositories. `.github/CODEOWNERS` documents ownership and takes effect
  if the owner upgrades (e.g. via the GitHub Student Developer Pack).
* Branch as `<module>/<topic>`, e.g. `c/local-repair`, `d/llm-policy`. Squash-merge.
* CI runs `ruff check .` and `pytest -m "not db"`, with no database or API key.
  Merge only when it is green.
* Tests that need the real database are marked `@pytest.mark.db`. Run them locally before
  you change anything that touches data semantics.
* Weekly integration review (proposal §7): merge to `main`, run the mock end-to-end test,
  then smoke-test 10 dev tasks with `scripts/run_experiment.py`.

## Data and experiments

* Never commit the database, `third_party/`, `.env` or `runs/`. The scripts in `scripts/`
  rebuild everything.
* Splits in `data/splits/` are frozen. Do not tune on `three_day_eval.json`; run it only
  in the formal experiments (from 23 November) with a frozen config.
* A formal result needs a config file. `runs/<id>/summary.json` records the config hash.
  Copy formal summaries to `results/<date>-<config>.json` and commit them; every number
  in a report cites config name, run id and commit hash.
* LLM calls go through `common/llm.py` with a pinned model tag and temperature 0.
