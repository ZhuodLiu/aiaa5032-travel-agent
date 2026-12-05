# Verifiable Travel Planning Agent under Dynamic Constraints

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="ui/model_demo/media/triptrace-case-still.png">
  <img src="ui/model_demo/media/triptrace-case.gif" alt="三轮旅行规划的内部流程。A 从原话更新约束，B 过滤候选，C 比较可行行程，D 查库重算。更换第二天早餐时，A 排除 Nagai 并保留酒店锁，B 保留 9 家餐厅，C 选中 First Eat，D 核实费用为 583 美元。">
</picture>

*Qwen3-8B 真实案例回放，用户请求以中文节选展示。* [查看「换早餐」的四步静态详图](ui/model_demo/media/triptrace-case-still.png)

AIAA5032 (HKUST-GZ, Fall 2026) group project. One agent plans 3-day trips on the
[TravelPlanner](https://github.com/OSU-NLP-Group/TravelPlanner) sandbox and repairs
the plan when the user revises their requirements, keeping as much of the accepted
itinerary as possible. When it cannot finish, it says why and how far that
conclusion reaches.

## 在线试玩 · TripTrace

[**启动或恢复我的旅行规划工作台**](https://codespaces.new/ZhuodLiu/aiaa5032-travel-agent/tree/main?quickstart=1)

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/ZhuodLiu/aiaa5032-travel-agent/tree/main?quickstart=1)

用有本仓库访问权限的 GitHub 账号打开上方入口，确认创建或恢复自己的私有 Codespace。首次启动会安装依赖并准备三条示例路线。工作台会自动打开；如未弹出，在 **Ports** 面板打开 **8765 · TripTrace travel planner**。

试着逐句输入：

1. 我想从华盛顿去默特尔比奇，2022年3月13日到3月15日，1人，预算1400美元。
2. 预算减少25%，保留酒店。
3. 换掉第2天的早餐。

右侧会显示 A 提取要求、B 查候选、C 用 Z3 排行程、D 验证或补查的实际步骤。云端试玩默认使用规则解析和自编课程示例库；「真实行程回放」另有已保存的 Qwen3-8B 运行。Codespace 使用创建者可用的 GitHub 配额，体验完可从 GitHub 的 Codespaces 页面停止它。

查看[完整系统测评与逐轮评分](results/d-evaluation/README.md)，或直接阅读 [D 的实现、误问修复与复现说明](D_EVALUATION.zh.md)。在新会话勾选「开启 D 修改前核对」即可体验这一版修改流程。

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
