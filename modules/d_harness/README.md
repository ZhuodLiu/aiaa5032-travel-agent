# Module D: validation and orchestration harness (owner: D)

| File | What |
|---|---|
| `harness.py` | LangGraph state graph for one turn, sessions, checkpointing, budgets, trace |
| `validator.py` | independent, id-based validator; every violation with slot and evidence; anti-vacuity |
| `policy.py` | rule-based next-action policy (proposal Table 5); feature flags give the baselines |
| `faults.py` | fault-injection operators with expected detections |
| `official_format.py` | id-based plan -> TravelPlanner strings; spec -> official query row |

Preliminary (dev split, 20 seed plans from the mock pipeline, `scripts/fault_injection.py`):
the validator flags all 13 fault types with no false alarms on clean plans. The official
evaluator misses wrong destinations (3-day), wrong flight dates, locked-item changes
except by side effect, and unsupported hard constraints. These operators were written
by the validator's author; held-out operators from another member are still needed.

Next: LLM and hybrid policies (`policy:llm`, `policy:hybrid`), counterfactual failure
attribution via LangGraph checkpoint forks, an LLM-judge validator baseline, and a user
simulator for clarification turns.
