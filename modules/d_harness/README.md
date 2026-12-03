# Module D: validation and orchestration harness (owner: D)

| File | What |
|---|---|
| `harness.py` | LangGraph state graph for one turn, sessions, checkpointing, budgets, trace |
| `validator.py` | independent, id-based validator; every violation with slot and evidence; anti-vacuity |
| `policy.py` | rule-based next-action policy (proposal Table 5); feature flags give the baselines |
| `faults.py` | fault-injection operators with expected detections |
| `official_format.py` | id-based plan -> TravelPlanner strings; spec -> official query row |
| `official_parser.py` | TravelPlanner strings or "Day N:" text -> id-based plan; strict mode resolves names exactly like the official evaluator, lenient mode (B0/B1) also drops text copied after a ";" |
| `judge.py` | `validator:llm_judge` / `llm_judge_thinking`: the learned baseline for RQ-D1 (same rules and evidence as the validator; without / with Qwen3 reasoning) |
| `baselines.py` | `planner:llm_direct`: TravelPlanner's direct prompt over fixed candidates (B0; B1 with validator feedback) |

Policies (`policy.py`): `rules` (default), `llm` (the LLM picks from the full action menu; illegal choices
are executed and counted) and `hybrid` (LLM proposals vetoed by `legal_actions`, rules decide instead).
Whatever the policy returns, the harness guard enforces the global budget and never returns a missing plan.

Configs: `full`, `b2`, `global_stable`, `fixed_workflow` (rule policy, mock modules); `b0`, `b1`
(LLM direct planner, no release gate); `llm_policy`, `hybrid_policy` (RQ-D2). Compare two runs with
`scripts/compare_runs.py` (paired bootstrap over tasks); `--repeats k` in `run_experiment.py` gives pass^k.

## Evidence so far

**Fault injection** (`scripts/fault_injection.py`, 20 dev seed plans from the mock pipeline): the
validator flags all 13 fault types with no false alarms on clean plans. The official evaluator
misses wrong destinations (3-day trips), wrong flight dates, locked-item changes (except by side
effect) and unsupported hard constraints. The operators were written by the validator's author;
held-out operators from another member are still needed.

**Fidelity on natural LLM plans** (`scripts/validator_fidelity.py`, the 180 plans in TravelPlanner's
`example_evaluation.jsonl`, 161 non-empty): per official check category, D and the official evaluator
agree on 95.7-100% of plans in 12 of 13 categories (82.6% for "current city"); on the 56 non-empty
three-day plans every category agrees on at least 94.6%. All 45 disagreements are explained:

| Cause | Plans | Who is right |
|---|---|---|
| Official string-format rules (transport text must repeat both city names; missing JSON keys; day-1 transport required even if the plan never leaves the origin) | 28 | format only |
| Transport naming no sandbox mode ("Rental Car", "Cost: 55, from A to B"): the official evaluator neither checks nor prices it | 5 (+ the only plan it passes) | D |
| Last attraction without a trailing ";" is ignored by the official parser (hallucinated or repeated entries slip through) | 3 | D |
| Several legs in one transport string: only the first is checked and priced (one unchecked second flight departs before the first lands) | 4 | D |
| Plan never leaves the origin / does not start there; the same restaurant written two ways | 3 | D |

In addition, D reports *unknown* (never pass) for 8 category verdicts that the official evaluator
passes vacuously or computes from partial data. The single plan the official evaluator accepts in
that file is a vacuous pass: none of its three transport legs names a mode.

Next: run the LLM components against the team's model (`LLM_BASE_URL`, `LLM_MODEL`), held-out fault
operators, counterfactual failure attribution via checkpoint forks, and a user simulator.
