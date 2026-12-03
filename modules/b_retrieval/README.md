# Module B: candidate retrieval and expansion (owner: B)

Implement `Retriever.retrieve(spec, k)` and `Retriever.expand(spec, candidates, targets)`
(`contracts/interfaces.py`).

* Pools are keyed `flight:out`, `flight:back`, `restaurant:<City>`, `attraction:<City>`,
  `accommodation:<City>`. Fill `total_matching` and `exhausted` honestly: D only reports
  infeasibility as covered when the relevant pools are exhausted.
* `expand` receives `ExpansionTarget`s built from the planner's conflict
  (`pool_key`, `reason`, `hint` such as `{"order": "price"}` or `{"max_price": 120}`).
  Record each expansion in `CandidateSet.expansions`.
* Never relax user requirements. Budget, locks and exclusions are enforced by the planner;
  hard filters (room type, house rules, minimum nights, cuisine coverage, transport mode)
  belong here.
* Entity universe: `common/db.py` (`TravelDB`). It already applies the official evaluator's
  row filtering: rows with any empty field are dropped, which removes 762 of the 5,047
  accommodations (707 of them only lack house rules). They are invisible to the official
  scorer, so they are not in the database either.
* Examples: `contracts/examples/b_candidates*.json`. Mock to replace: `mocks/topk_retriever.py`.

Register with `@register("retriever", "<name>")`. See CONTRIBUTING.md.

## Implementations

* `retrieval_mvp` (`modules/b_retrieval/retriever.py`, default in `b_retrieval_mvp.yaml`):
  orders flights by departure time, restaurants and accommodations by rating, and attractions
  by entity ID. Restaurant selection reserves slots within `k` for required cuisines. Eligible
  locked entities are included in addition to `k`.
* `retrieval_diverse` (`modules/b_retrieval/diverse_retriever.py`, `b_ranking_diverse.yaml`):
  interleaves two baseline selections, one lower-cost selection, and one selection covering an
  unseen attribute (cuisines, room types, departure-time bands); attractions retain ID order;
  hotel cost uses nightly cost for the full party.
* **Versioned cache & stale-request protection**: eligible filtered pools are cached by
  `(db_path, task_id, constraint_version, pool_key, trip, normalized_hard_predicates)`. Same-turn
  expansion pages reuse the cached pool without issuing extra SQLite queries; constraint-version
  changes invalidate the cache and trigger revalidation; older `spec.constraint_version` values
  raise `ValueError`. Runtime counters (`cache_hits`, `cache_misses`, `retrieve_ms`, `expand_ms`)
  are exposed on `retriever.stats` without altering deterministic `CandidateSet` outputs.

Run unit tests with:

```bash
.venv/bin/pytest tests/test_b_retrieval.py
```

## Dev evaluation & diagnostics

1. **Full-candidate offline Z3 reference** (`dev`, 20 tasks):

```bash
.venv/bin/python scripts/run_full_candidate_precheck.py --split dev \
  --out runs/dev-full-candidates-latest.json
```

2. **Initial ranking ablation** (`k=10, 20, 40`, cold vs. warm cache latency, paired bootstrap CIs):

```bash
.venv/bin/python scripts/run_ranking_ablation.py \
  --reference runs/dev-full-candidates-latest.json
```

3. **Matched retrieval comparison** (`R-Fixed` vs. `R-Targeted` vs. `R-Broad`, equal 6-page / 30-record
   budget, cumulative record-budget curves, recovery rate, and 95% base-task bootstrap CIs):

```bash
# Provisional integration setting (k=10, 10 dev revision scenarios)
.venv/bin/python scripts/run_retrieval_comparison.py --config b_retrieval_dev_review \
  --split dev --limit 10 --k 10 \
  --scenarios data/splits/revisions_dev.json \
  --reference runs/dev-full-candidates-latest.json --official

# Tight-cap stress test (k=3, same 10 dev revision scenarios)
.venv/bin/python scripts/run_retrieval_comparison.py --config b_retrieval_dev_review \
  --split dev --limit 10 --k 3 \
  --scenarios data/splits/revisions_dev.json \
  --reference runs/dev-full-candidates-latest.json --official
```

4. **Controlled infeasibility & bounded-exhaustion diagnosis** (`data/splits/unsat_seed.json`, 12 cases):

```bash
.venv/bin/python scripts/run_unsat_diagnosis.py --config b_retrieval_dev_review
```

## Held-out `eval` reproduction (run only after team config freeze)

Do not tune parameters after viewing `eval` results. Once the team freezes configs and the shared
eval revision scenario file (e.g., `eval_scenarios.json` from Module A):

```bash
.venv/bin/python scripts/run_full_candidate_precheck.py --split eval \
  --out runs/eval-full-candidates.json
.venv/bin/python scripts/run_ranking_ablation.py --split eval \
  --reference runs/eval-full-candidates.json
.venv/bin/python scripts/run_retrieval_comparison.py --config b_retrieval_dev_review \
  --split eval --k 10 \
  --scenarios <frozen-eval-scenarios.json> \
  --reference runs/eval-full-candidates.json --official
```

Copy formal `summary.json` / `comparison.json` files into `results/<YYYYMMDD>-<name>.json` before
committing.

## Demo traces for `ui/app.py`

* **Successful recovery (k=3 dev comparison)**: replay `validation-004` (Atlanta lunch replacement)
  under `targeted/` (recovers in 2 restaurant pages / 10 records) vs. `broad/` (4 pages / 20 records).
* **Bounded failure (no constraint relaxation)**: replay `validation-005` turn 1 (San Diego locked
  hotel + budget cut to \$2,400) or `unsat-02` / `unsat-04` from `runs/*-unsat-diagnosis/traces/`
  (empty accommodation pool honestly flagged `exhausted=True`).
