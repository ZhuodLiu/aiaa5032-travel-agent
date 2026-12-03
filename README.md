# Verifiable Travel Planning Agent under Dynamic Constraints

AIAA5032 (HKUST-GZ, Fall 2026) group project. One agent plans 3-day trips on the
[TravelPlanner](https://github.com/OSU-NLP-Group/TravelPlanner) sandbox and repairs
the plan when the user revises their requirements, keeping as much of the accepted
itinerary as possible. When it cannot finish, it says why and how far that
conclusion reaches.

| Module | Owner | Package | Status |
|---|---|---|---|
| A Dynamic constraint management | A | `modules/a_constraints/` | `incremental` (LLM ops + validated update), `full_history` (baseline), `rules`; dialogue set + eval in `scripts/a_*` |
| B Candidate retrieval & expansion | B | `modules/b_retrieval/` | `retrieval_mvp`, `retrieval_diverse`, versioned cache; dev/eval/unsat scripts & figures |
| C Formal planning & repair (Z3) | C | `modules/c_planner/` | `z3`; greedy mock retained |
| D Validation & orchestration harness | D | `modules/d_harness/` | validator, policy, LangGraph harness, fault injection |

## How it fits together

```
user turn ─▶ parse (A) ─▶ retrieve (B) ─▶ solve / repair (C) ─▶ validate (D) ─▶ decide (D) ─▶ reply
                                ▲                 ▲                                 │
                                └── expand (B) ◀──┴──── widen scope / repair ◀──────┘
```

* Modules exchange the Pydantic models in [`contracts/schemas.py`](contracts/schemas.py)
  and implement one interface each ([`contracts/interfaces.py`](contracts/interfaces.py)).
  Concrete payloads: [`contracts/examples/`](contracts/examples/).
* The harness ([`modules/d_harness/harness.py`](modules/d_harness/harness.py)) is a
  LangGraph state graph. Only D's code imports LangGraph; modules are plain Python.
* A config file picks one implementation per module plus budgets and feature flags.
  Baselines and ablations are configs: [`configs/`](configs/) has `full`, `b2`,
  `global_stable` and `fixed_workflow`.
* Every step is appended to a hash-chained trace (`runs/traces/`), which the UI replays.

## Setup

```bash
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -e ".[dev,ui,eval]"
# In mainland China the default proxy can stall PyPI; the Tsinghua mirror is fast directly:
#   NO_PROXY=pypi.tuna.tsinghua.edu.cn uv pip install ... --index-url https://pypi.tuna.tsinghua.edu.cn/simple

bash scripts/setup_third_party.sh          # upstream repos at pinned commits (git-ignored)
.venv/bin/python scripts/download_db.py    # TravelPlanner CSVs (Google Drive) + query splits (HuggingFace)
.venv/bin/python scripts/build_db.py       # -> data/travelplanner.sqlite (~600 MB, 20 s)
```

`data/splits/` is committed: 20 dev / 40 eval three-day validation tasks, 12 seed
infeasible queries, and a revision smoke fixture.

## Everyday commands

```bash
.venv/bin/pytest -m "not db"        # fast tests, no database needed (what CI runs)
.venv/bin/pytest                    # + real-database and official-evaluator checks
.venv/bin/ruff check .

# one config over a split; --official also scores plans with TravelPlanner's evaluator
.venv/bin/python scripts/run_experiment.py --config full --split dev --official \
    --scenarios data/splits/revisions_smoke.json
.venv/bin/python scripts/fault_injection.py --split dev   # validator vs. official evaluator
.venv/bin/streamlit run ui/app.py                          # demo UI (live + trace replay)
```

## LLM endpoint

[`common/llm.py`](common/llm.py) speaks the OpenAI-compatible API and reads a git-ignored `.env`
(copy [`.env.example`](.env.example)). The team model is **Qwen3-8B served by vLLM 0.31** on the GPU
server (GPU 1 only, bound to the server's localhost, API key required). Reach it through an SSH tunnel:

```bash
cp .env.example .env            # fill in the key and your SSH details (ask D)
bash scripts/llm_tunnel.sh --keep-alive    # reconnects when the gateway drops the connection
.venv/bin/python -c "from common.llm import LLMClient; print(LLMClient().chat([{'role':'user','content':'hi'}]).text)"
```

`LLM_EXTRA_BODY` turns Qwen3's thinking off by default; components that want reasoning (for example
`validator:llm_judge_thinking`) switch it on per call. Responses are cached in `.cache/llm/` and every
call is counted (tokens, cost) in the turn budget. Freeze the model tag before formal experiments
(proposal §6.4). Server-side start/stop commands: `README.txt` next to `start_vllm.sh` on the server.

## Working in this repo

New here? Start with the Chinese step-by-step guide [GUIDE.zh-CN.md](GUIDE.zh-CN.md)
(setup, daily git workflow, how to add an improvement without breaking others,
experiment rules, FAQ). [CONTRIBUTING.md](CONTRIBUTING.md) is the concise English
reference for the same rules.
