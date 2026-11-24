# Module A: dynamic constraint management (owner: A, Yanbi Wu)

Turns each user message into an explicit, versioned constraint state and keeps it
correct across turns. It implements `ConstraintManager.update(user_message, prev, ctx) -> ConstraintUpdate`
(`contracts/interfaces.py`). It does not plan and it does not judge feasibility: those are C's and D's jobs.

## Implementations

| registry name | config | method |
|---|---|---|
| `incremental` | `configs/a_incremental.yaml` | **Proposed method.** The LLM proposes *ops* for this turn only; the deterministic update layer validates and applies them. |
| `full_history` | `configs/a_full_history.yaml` | **Baseline.** The LLM reconstructs the complete state from the whole dialogue every turn. The reconstruction is diffed against the previous state and goes through the *same* update layer, so both methods share schema, vocabulary and validation. |
| `rules` | `configs/a_rules.yaml` | Pattern-based parser, no LLM. A reference point, a zero-cost fallback for demos/CI, and a sanity check on the dialogue set. |

The three configs are `full.yaml` with only `constraint_manager` swapped.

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
`incremental`). The LLM client comes from the config's `llm:` block (`common/llm.py`, cached,
temperature 0).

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
python scripts/a_eval_constraints.py --cm incremental  --split dev --mode teacher_forced   # gold previous state
python scripts/a_eval_constraints.py --compare runs/a_eval/<run A> runs/a_eval/<run B>     # paired bootstrap
```

**Metrics** (`evaluation.py`): states are compared as sets of normalised tuples (ids and wording
are ignored; one tuple per cuisine). Reported: field-level micro P/R/F1 (all turns, turn 0,
revisions), exact state accuracy (state and the clarify decision both right) overall and per turn,
dialogues correct at every turn, active-constraint omission rate, lock retention, unsupported lock
additions and removals, clarification precision and recall, accuracy by revision category, and cost
(LLM calls, tokens, latency, retried turns). `--compare` gives the paired difference with a 95% CI
from resampling dialogues.

**Results so far (dev only).**

* `rules`, rollout and teacher-forced: field F1 1.00, exact state accuracy 1.00 on 60 turns.
* `rules` on the initial request alone, over all 60 single-city validation queries: 59/60 frames and
  constraints match the gold labels. The miss is validation-123, which never says how many people are
  going (the gold label says 2); the parser asks instead of guessing.

These numbers are **optimistic**. The revision turns are templated, and the rule patterns were
developed on the dev dialogues. The initial-request patterns were developed looking at all 60
queries, eval included. The `rules` number is a check that the pipeline works, not a research
result.

The LLM methods have unit tests with scripted replies (retry on hallucinated source spans, fallback,
full-history binding of earlier exclusions) but have **not yet been run against a real model**.
That is the next step: set `llm:` in `configs/a_incremental.yaml` / `a_full_history.yaml` (e.g.
`LLM_MODEL=qwen3:8b`, see the repo README), run both on dev, freeze `PROMPT_VERSION`, then run eval
in the formal window.

## Known limitations / to do

* The revision texts are template paraphrases. Before freezing the eval set, a teammate should
  cross-check the labels, and we should add hand-written paraphrases (proposal A §4.1).
* The itineraries in the dialogue set are synthetic, so A's reference resolution is tested on slot
  values, not on entity names. In live use, `incremental` shows entity names from `db` when
  available.
* Optional ablation from the proposal (keep schema checks, drop the semantic checks) is not
  implemented yet. It would be a `params` flag on the update layer.
