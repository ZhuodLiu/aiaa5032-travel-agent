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
