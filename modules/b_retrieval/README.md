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

The `b_retrieval_mvp` config selects the `retrieval_mvp` implementation. Initial
pools use departure time for flights, rating for restaurants and accommodations,
and entity ID for attractions. Restaurant selection reserves places within `k`
for required cuisines. Eligible locked entities are included in addition to `k`.

Expansion adds unseen IDs to the requested pools, cheapest first by default.
A numeric `max_price` hint limits that expansion page in the record's price units.
Coverage counts the full eligible pool. When the harness carries candidates
across a constraint revision, expansion rechecks their eligibility.

Run the mini-database checks with `pytest tests/test_b_retrieval.py`.

## Dev retrieval comparison

Run `.venv/bin/python scripts/run_retrieval_comparison.py --limit 10 --official`.
The runner compares fixed candidates, targeted price-first expansion, and
broad round-robin expansion in the initial ranking order. It replays each
revision from the same validated pre-turn plan and candidate state. Revisions
without a validated shared pre-turn plan are listed separately. The planner
can edit every unlocked slot in each arm.

The default limit per turn is three expansion rounds. Each round may use two
logical query pages of one pool and at most five new records each. Empty pages
count toward the six-page limit. The runner checks the common initial
candidate lists and the page limits against each trace. Query pages describe
the retrieval policy's requests. The local SQLite reader can reuse a pool
scan across pages.

Results, exact configs, and traces are saved under `runs/`. Use `--k 3` to
repeat the comparison with smaller initial pools.
