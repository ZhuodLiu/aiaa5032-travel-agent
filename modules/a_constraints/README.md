# Module A: dynamic constraint management (owner: A, Yanbi Wu)

Turns each user message into an explicit, versioned constraint state and keeps it
correct across turns. It implements `ConstraintManager.update(user_message, prev, ctx) -> ConstraintUpdate`
(`contracts/interfaces.py`). It does not plan and it does not judge feasibility: those are C's and D's jobs.

## Implementations

| registry name | config | method |
|---|---|---|
| `incremental` | `configs/a_incremental.yaml` | **Proposed method.** The LLM proposes *ops* for this turn only; the deterministic update layer validates and applies them. |
| `incremental` (`semantic_checks: false`) | `configs/a_incremental_nosem.yaml` | **Ablation.** Same incremental LLM ops and schema validation (`ops.py`), with semantic update checks (provenance, lock/exclusion/trip conflicts, missing-id rejection, forced unsupported clarification) disabled. |
| `full_history` | `configs/a_full_history.yaml` | **Baseline.** The LLM reconstructs the complete state from the whole dialogue every turn. The reconstruction is diffed against the previous state and goes through the *same* update layer, so both methods share schema, vocabulary and validation. |
| `rules` | `configs/a_rules.yaml` | Pattern-based parser, no LLM. A reference point, a zero-cost fallback for demos/CI, and a sanity check on the dialogue set. |

The configs are `full.yaml` with only `constraint_manager` (and its params) swapped.

## How a turn is processed

```
user text ─▶ parser (LLM / rules) ─▶ proposed ops ─▶ ops.normalize_ops  (schema, vocabulary, units, slot range)
                                                     ─▶ update.apply_ops (state checks, conflicts, provenance)
                                                     ─▶ RequestSpec + ConstraintDelta
```

* **Ops** (`ops.py`) are a superset of the oracle's revision ops, so gold annotations are valid
  parser output: `set_trip`, `set_budget`, `scale_budget`, `adjust_budget`, `add`, `withdraw`,
  `lock`, `unlock`, `exclude`, `clarify`, `unsupported`, `noop`. Every state-changing op carries
  `source`, the user's words it is based on.
* **Update layer** (`update.py`), shared by all three managers:
  * *Atomic.* If any op is invalid, or the turn needs clarification, the previous validated
    state is returned unchanged; only `turn` and `ambiguities` differ.
  * *Provenance.* With `require_source: true`, a `source` span that does not occur in the user's
    text is an error (the LLM managers then retry once with the error message).
  * *Audit history.* Superseded constraints stay in `spec.constraints` as `replaced` / `withdrawn`.
    New versions carry `extras.supersedes`.
  * *Money* is computed here (`round(old * factor)`, `old + delta`), never by the model.
  * *Conflicts become questions:* replacing a locked item, banning flights while a flight is
    locked, keeping and replacing the same item, changing origin/destination/dates (a new trip),
    relative budget changes with no budget, references to items not in the itinerary.
  * *Unsupported requirements* (pool, wifi, vegetarian, ...) are never mapped to another
    constraint. Default `unsupported_policy: clarify` asks the user; `record` only notes them in
    `spec.extras.unsupported`.
  * Value semantics: `budget` and `room_type` are single-valued (a new value replaces the old one);
    `house_rule` and `transportation` accumulate; `cuisine` is one constraint whose list grows with
    `add` (or is set with `replace: true`; `withdraw` with a value drops just those cuisines).
* Ops are applied in a fixed order (withdraw, unlock, budget, add, exclude, lock), so "unlock the
  hotel and replace it" works whichever order the parser listed it in.
* `lock {field: accommodation}` locks every day that has an accommodation in `ctx.plan`, with the
  slot value at that moment (same shape as `Plan.slot_value`). A user lock is never removed except
  by an explicit `unlock`; A does not relax anything because solving failed.
* Turn 0 builds the `TripFrame`. If origin, destination, dates or party size are missing, A asks.
  The next turn re-reads all user messages so far as one request. Controlled runs can take the gold
  frame from the task row (`trip_from_task: true`).

## Outputs for other modules

* `spec`: the full state. Use `spec.active(...)`, `spec.budget()`, `spec.locks()`, `spec.excluded()`.
* `delta`: `added` / `modified` (ids of the *new* versions) / `removed` (withdrawn ids).
  `constraint_version` increases only when the state changed.
* Non-empty `spec.ambiguities` means the harness should ask instead of planning (existing D behaviour).
* `ConstraintUpdate.extras`:

| key | meaning |
|---|---|
| `status` | `ok` \| `noop` \| `clarify` (invalid parser output after retries also ends as `clarify` with `errors` set) |
| `ops` | the normalised ops of this turn |
| `errors`, `notes` | validation errors (state kept) / harmless no-ops such as "budget already $800" |
| `attempts` | LLM attempts used (1 + retries) |
| `cost` | `{llm_calls, cached, tokens, latency_s}` for this turn |
| `manager`, `prompt_version` | which implementation produced it; prompts are frozen by `PROMPT_VERSION` |

`Constraint.extras` keeps `op`, and `supersedes`, `previous`/`factor` (budget) or `slot` (exclusions
made from an itinerary slot) where they apply.

## Parameters (`params.constraint_manager`)

`require_source` (true), `unsupported_policy` (`clarify` | `record`), `trip_from_task` (false),
`max_retries` (1, the same for both LLM methods), `history_window` (6 messages of context for
`incremental`), `semantic_checks` (true; set `false` for the schema-only ablation in
`configs/a_incremental_nosem.yaml`). The LLM client comes from the config's `llm:` block
(`common/llm.py`, cached, temperature 0).

## Evaluation (proposal A §4)

**Data:** `data/a_dialogues/{dev,eval}.json` contains 20 + 40 dialogues, one per three-day base task,
inheriting the frozen task split. Each dialogue is the TravelPlanner request plus two revisions,
built by `scripts/a_make_dialogues.py` from 12 scripted pairs over 13 revision categories (budget
scale/set/adjust, budget+lock, lock, unlock, exclude, add, withdraw, ambiguous, conflict,
unsupported, no-op). Each revision stores the user's text, gold ops in the oracle vocabulary, its
category, and the itinerary the user is looking at (synthetic ids). Gold states come from replaying
the ops through D's oracle, i.e. code independent of this module's update layer. `*_scenarios.json`
is the same data in the `run_experiment.py --scenarios` format.

```bash
python scripts/a_make_dialogues.py                                  # rebuild (needs data/travelplanner/validation.jsonl)
python scripts/a_eval_constraints.py --cm incremental  --split dev  # rollout: own predicted state
python scripts/a_eval_constraints.py --cm full_history --split dev
python scripts/a_eval_constraints.py --cm incremental  --config a_incremental_nosem --split dev  # semantic-check ablation
python scripts/a_eval_constraints.py --cm incremental  --split dev --mode teacher_forced         # gold previous state
python scripts/a_eval_constraints.py --compare runs/a_eval/<run A> runs/a_eval/<run B>           # paired bootstrap
python scripts/a_demo.py --cm incremental --export results/20261130-a_demo-transcript.md         # reproducible 6-turn demo
python scripts/a_plot_results.py                                                                 # SVG figures + tables
```

**Metrics** (`evaluation.py`): states are compared as sets of normalised tuples (ids and wording
are ignored; one tuple per cuisine). Reported: field-level micro P/R/F1 (all turns, turn 0,
revisions), exact state accuracy (state and the clarify decision both right) overall and per turn,
dialogues correct at every turn, active-constraint omission rate, lock retention, unsupported lock
additions and removals, clarification precision and recall, accuracy by revision category, and cost
(LLM calls, tokens, latency, retried turns). `--compare` gives the paired difference with a 95% CI
from resampling dialogues.

**Formal results (`deepseek-flash`, `temperature=0.0`, frozen `PROMPT_VERSION="a-2026-11-30"`).**

Prompts were tuned on `dev` (20 dialogues / 60 turns) and frozen before running held-out `eval` (40 dialogues / 120 turns). Archived summaries and paired bootstrap statistics live in `results/20261130-a_*.json`.

On `dev` (60 turns, frozen prompt):
* `incremental` (rollout & teacher-forced): Field F1 `1.0000`, exact state accuracy `1.0000` (60/60), `1825.5` tok/turn, `1.93 s`/turn, `0` retries.
* `full_history` (rollout): Field F1 `1.0000`, exact state accuracy `0.9833` (59/60), `2899.9` tok/turn, `10.28 s`/turn, `2` retries.
* `a_incremental_nosem` (ablation, rollout): Field F1 `0.9978`, exact state accuracy `0.9333` (56/60), clarification recall `0.4286`.

On held-out `eval` (40 dialogues / 120 turns, frozen prompt):

| Config / mode | Run ID | Exact Acc | Dialogues All OK | Field F1 (Rev F1) | Omission | Clarify R | Tok/turn | Latency/turn |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `a_incremental` (rollout) | `20261130-181518-incremental-eval-rollout` | **0.9750** | **0.9500** | 0.9890 (**0.9945**) | 0.0126 | **1.0000** | **1873.0** | **1.95 s** |
| `a_incremental` (teacher-forced) | `20261130-181935-incremental-eval-teacher_forced` | **0.9833** | **0.9500** | **0.9928** (**1.0000**) | **0.0000** | **1.0000** | *(cached)* | *(cached)* |
| `a_full_history` (rollout) | `20261130-181534-full_history-eval-rollout` | 0.9333 | 0.9000 | **0.9934** (0.9937) | **0.0072** | **1.0000** | 2962.9 | 10.12 s |
| `a_incremental_nosem` (ablation) | `20261130-181956-incremental-eval-rollout` | 0.9167 | 0.7750 | 0.9868 (0.9913) | 0.0126 | 0.5000 | *(cached)* | *(cached)* |
| `a_rules` (no-LLM reference) | `20261130-181506-rules-eval-rollout` | 0.9583 | 0.9500 | 0.9906 (0.9897) | 0.0162 | 1.0000 | 0 | 0.0006 s |

Paired bootstrap (over 40 base dialogues, `results/20261130-a_comparisons-eval.json`):
* `incremental` vs `full_history`: exact accuracy `+0.0417` (`95% CI [0.0000, 0.1000]`, `5` vs `0` disagreed turns), `36.8%` fewer tokens/turn, `5.18×` lower latency, `0` vs `3` retries.
* `incremental` vs `a_incremental_nosem`: exact accuracy `+0.0583` (`95% CI [0.0250, 0.1000]`, `7` vs `0` disagreed turns); disabling semantic checks drops `conflict` (4/4 -> 0/4) and `unsupported` (3/3 -> 0/3) to 0%.
* `incremental` rollout vs teacher-forced: `-0.0083` (`1` propagated turn on `validation-123` turn 1); teacher-forced achieves `80/80` (`100%`) across all held-out revision turns. Both turn-0 misses (`validation-019`, `validation-123`) are TravelPlanner queries that omit `people_number`, where `incremental` asks instead of guessing.

**Formal results on team model (`Qwen/Qwen3-8B`, `enable_thinking=False`, `temperature=0.0`, frozen `PROMPT_VERSION="a-2026-11-30"`, HPC2 GPU).**

Archived summaries, comparisons, figures and tables live in `results/20261201-a_*qwen3_8b*.json`, `results/20261201-a_tables_qwen3_8b.md`, `results/qwen3-8b-demo-transcript.md`, and `results/figures/fig{4,5}_*.svg`.

| Config / mode (`qwen3-8b`, eval 120 turns) | Run ID | Exact Acc (T0/T1/T2) | All-OK | Field F1 (Rev F1) | Omission | Unsup. Lock Add | Retries |
|---|---|---|---:|---:|---:|---:|---:|
| `a_incremental` (rollout) | `20261201-214601-incremental-eval-rollout` | **0.8167** (0.975 / **0.750** / **0.725**) | **0.6500** | **0.9689** (**0.9617**) | 0.0486 | **2** | **5** |
| `a_incremental` (teacher-forced) | `20261201-215429-incremental-eval-teacher_forced` | **0.8833** (0.975 / 0.775 / 0.900) | 0.6500 | **0.9847** (**0.9842**) | **0.0198** | **2** | 3 |
| `a_full_history` (rollout) | `20261201-223055-full_history-eval-rollout` | 0.7333 (0.975 / 0.675 / 0.550) | 0.4250 | 0.9455 (0.9290) | 0.0324 | 20 | 9 |
| `a_incremental_nosem` (ablation) | `20261201-215515-incremental-eval-rollout` | 0.8417 (1.000 / 0.775 / 0.750) | 0.6750 | 0.9836 (0.9764) | 0.0216 | 2 | 2 |

Key `qwen3-8b` findings (`results/20261201-a_comparisons-qwen3_8b-eval.json`):
* `incremental` vs `full_history`: exact accuracy `+0.0833` (`22` vs `12` disagreed turns; `95% CI [-0.0333, 0.2083]`), `+0.1750` on Turn 2 (`0.725` vs `0.550`), `+0.2250` on Dialogues All-OK (`0.650` vs `0.425`), `10×` fewer unsupported lock additions (`2` vs `20`), and `2.24×` lower cold A800 latency (`4.45 s/turn` vs `9.94 s/turn` on `dev`). `full_history` drops to `0%` on `withdraw` (0/6), `unlock` (0/4), and `noop` (0/3), where `incremental` scores `100%`, `75%`, and `100%`.
* Error propagation (`rollout` vs `teacher_forced`): `-0.0667` (`95% CI [-0.1167, -0.0250]`, statistically significant, `0` vs `8` turns), showing measurable error propagation on an 8B model.
* Semantic-check ablation (`incremental` vs `a_incremental_nosem`): `-0.0250` (`0` vs `3` turns, all in `validation-122` where `qwen3-8b` slightly paraphrased its `source` span on turn 0, triggering strict substring provenance rejection). Contrasting with `deepseek-flash` (`+0.0583`, significant) highlights the precision–recall trade-off of strict verbatim provenance on smaller models.

## Known limitations / to do

* The revision texts are template paraphrases. Before final submission, a teammate should
  cross-check the labels, and we can add hand-written paraphrases (proposal A §4.1).
* The itineraries in the dialogue set are synthetic, so A's reference resolution is tested on slot
  values, not on entity names. In live use, `incremental` shows entity names from `db` when
  available.
* If the team freezes a different shared model tag for end-to-end experiments, re-run the same
  eval commands under that model tag for cross-module consistency.
