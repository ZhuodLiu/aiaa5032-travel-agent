# D 的工作方式与评测复现

D 接收 A 更新后的用户要求，让 B 根据要求找候选，交给 C 排行程。C 给出方案时，D 重新读取数据库核对；C 报冲突时，D 根据可编辑的行程位置、候选覆盖和剩余预算选择下一步。每次选择都留有可回放的记录。

例如用户说“预算减少四分之一，酒店保留”。如果当前候选排不出解，D 可以要求 B 补查冲突对应的候选池，也可以让 C 扩大本次可调整的范围。后者仍然必须保留用户锁定的酒店。系统可以从同一决策点分别试这两条路径，比较独立得分、改动和费用。

## 实现

| 用途 | 代码入口 | 可以观察的内容 |
|---|---|---|
| 执行一轮 | `modules/d_harness/harness.py` 中的 `Session.handle_turn` | A/B/C 的实际调用、验证、追问、返回以及当前分支的调用开销 |
| 修改前核对 | `modules/d_harness/revision_guard.py` 和图节点 `revision_guard` | 用用户原话与上轮状态核对 A 的提案；保留原状态并追问，或放行给 B/C |
| 选择动作 | `modules/d_harness/policy.py` | 规则、模型提议、带守卫的混合策略，共用动作与预算 |
| 离线自改进 | `scripts/d_evolve_policy.py` | 保存决策状态、两条分叉、模型提出的提示改动、是否采用及理由 |
| 独立评分 | `modules/d_harness/dynamic_scoring.py` | 正常业务输入与评分标注隔离。锁定和排除绑定到用户实际看到的上一份行程 |
| 完整对照 | `scripts/run_d_suite.py`、`scripts/summarize_d_suite.py` | 每段完整对话保存一次，比较同一行程和同一重复，按行程抽样计算区间 |
| 失败检查 | `scripts/d_error_audit.py` | 固定抽样的真实行程、对应库记录及运行轨迹。证据标签可以重叠 |
| 验证器挑战 | `scripts/fault_injection.py`、`scripts/d_external_eval.py` | 原有 13 类变换及单独设计的有证据故障与正例，对比三种评判器 |
| 无解诊断 | `scripts/run_unsat_diagnosis.py`、`scripts/d_unsat_controls.py` | 全候选参照、可行行程证人、费用下界、范围内失败与全局无解证明 |

轨迹设计参考 SWE-agent 对逐步决策的记录，实际分叉用 LangGraph 的检查点接口。独立评分借鉴 Inspect 的 solver/scorer 分工；模型读开发轨迹、提出一个提示候选，再由另一组任务选择，借鉴 DSPy GEPA 的反思机制。本实现每个条件只提出一个候选，模型权重始终冻结。[SWE-agent trajectories](https://swe-agent.com/latest/usage/trajectories/) · [LangGraph time travel](https://docs.langchain.com/oss/python/langgraph/use-time-travel) · [Inspect scorers](https://inspect.aisi.org.uk/scorers.html) · [DSPy GEPA](https://github.com/stanfordnlp/dspy/blob/main/dspy/teleprompt/gepa/gepa.py)

## 运行

### D 在哪一步决定追问

A 每轮输出一份候选约束状态。D 的可选检查位于 A 之后、B 检索之前，只读取当前请求、已确认的约束、已展示行程和对话历史。它检查具体的风险，例如用户只说“把预算再降一点”，A 却给出了具体金额；或者用户只改预算，A 的提案却撤掉了上轮已经锁定的酒店。命中时，D 保留原条件和上一份行程，把问题写入对话历史，等用户补充。它使用确定性规则，未额外调用模型。

原始 A 提案记录在 `parse` 事件中。D 的 `revision_guard` 事件记录判断理由、拟提交和实际提交的约束版本，以及向用户展示的问题。若 A 已经提出问题，D 沿用 A 的问题，轨迹注明 `a_requested_clarification`。修改前检查只在后续轮次执行。对于含糊请求，目前覆盖部分中英文表达，具体触发范围见规则与测试。

在同一版本上比较开关，可以运行以下命令。两个配置均使用真实增量 A、相同的 B、Z3、验证器与规则策略。独立标注只供评分使用。

```sh
PYTHONPATH=. python scripts/run_d_suite.py --out runs/d-revision-check --variants rules guarded --repeats 3 --workers 2 --repeat-workers 3 --resume
PYTHONPATH=. python scripts/summarize_d_suite.py --suite runs/d-revision-check --out runs/d-revision-paired --variants rules guarded --samples 5000 --seed 42
```

### 12 月 5 日的 D 开关实验

40 个三日行程，每个重复 3 次。三组各有 120 段对话。关闭组与初版同批运行，最终版稍后在同一 GPU 上运行，并与同一个关闭组配对。A、B、C、验证器和标注评分都保持一致。三组合计 1,080 轮，逐轮本地重算全部一致。[结构化实验结果](results/20261205-d_revision_guard.json)

| 指标 | 关闭检查 | 初版 | 最终版 |
|---|---:|---:|---:|
| 修改正确（240 次） | 156 | 166 | 186 |
| 整段三轮全对（120 段） | 57 | 72 | 84 |
| 该追问时追问（42 次） | 6 | 39 | 42 |
| 该给行程时给出合格方案（198 次） | 150 | 127 | 144 |
| 该给行程时误问（198 次） | 15 | 38 | 21 |

最终版的修改正确率从 65.0% 升到 77.5%，差值为 +12.5 个百分点，按基础行程重采样的 95% 配对区间为 +3.75 至 +21.25。另取 16 条独立编写并封存的新措辞，让两种策略看同一份真实 A 提案，只比较追问或执行。8 条应追问的请求中，两组均只识别 1 条。8 条应执行的请求中，关闭组放行 7 条，最终版放行 6 条。这项检查在课程任务上的收益尚未推广到这批新措辞。私有工作台中的「开启 D 修改前核对」默认关闭，适合在两个新会话中分别试验。

### 原九组对照与离线自进化

安装项目和 `eval` 依赖，照仓库 README 准备 TravelPlanner 官方源码、数据库、validation.jsonl。正式实验的上游版本为 `e52c87f4ac348a3410c46dc3553c519db5ec5e23`。在环境中设置 `LLM_BASE_URL`、`LLM_API_KEY` 和 `LLM_MODEL=qwen3-8b`，服务应提供兼容 OpenAI 的 Qwen3-8B 接口并支持关闭思考。实测数据、软件、模型文件的指纹另见结果包的 environment 目录。

以下命令从仓库根目录运行。两条策略比较共用同一验证器、菜单、预算和模型。开发使用 5 个行程生成候选、另 5 个行程做选择，正式主矩阵固定使用 `k=10`。可另设 `--k 3` 和独立输出目录完成开发压力对照。

```bash
export PYTHONPATH=.
export LLM_EXTRA_BODY='{"chat_template_kwargs":{"enable_thinking":false}}'
python scripts/d_evolve_policy.py --out runs/d-evolution --config full_e2e \
  --dev-count 5 --selection-count 5 --seed 42 --k 10 --cache-dir .cache/d-evolution
python -c 'import json; print(json.load(open("runs/d-evolution/candidate.json"))["suffix"])' > runs/d-evolution/frozen-suffix.txt
python scripts/run_d_suite.py --out runs/d-matrix --repeats 3 \
  --variants direct feedback b2 fixed global rules llm hybrid candidate \
  --suffix-file runs/d-evolution/frozen-suffix.txt --workers 3 --repeat-workers 3 --resume
python scripts/summarize_d_suite.py --suite runs/d-matrix --out runs/d-paired --samples 5000 --seed 42
python scripts/d_error_audit.py --matrix runs/d-matrix --out runs/d-paired/natural-audit.json
python scripts/d_external_eval.py --out runs/d-blind --workers 6
python scripts/d_unsat_controls.py --oracle-control --out runs/d-infeasible-pairs.json
```

正式九组对照的提交为 `f88b9b0`，独立挑战集的提交为 `19c1497`。开发样例揭示旧验证器在实体种类错填时会发生执行异常。修复后的 `ff99d5b` 单独重跑 `rules`、`hybrid` 两组完整端到端评测。比较修复对**同一批原始行程**的影响时，使用 `scripts/d_revalidate_outputs.py --matrix runs/d-matrix --external runs/d-blind --out runs/recheck.json`。此命令只对已经交给用户的行程重新验证，保留原来的评分与会话轨迹。它同时重验冻结的故障例，单列“执行异常变为准确报错”的数量。

## 如何读结果

- 每种系统配置每次重复含 40 个三日行程的首轮与 80 次修改。原方案的 20 个动态行程是同一测试集的子集，单独列分，不把它们再加进总数。
- 首轮使用原始问题上的 TravelPlanner 官方规则。修改轮由独立评分器重放标注，核对新旧要求、库实体与路线、航班日期、费用、锁定及排除。应当追问的请求以发出追问动作且有非空问题计分。此项没有为问题的针对性打分。
- 整段成功要求三轮全部正确。跨三次重复的一致成功要求同一行程或修改轮三次都通过。置信区间按基础行程整组抽样，保留同一行程内的重复与修改轮。
- 发布时通过 D 的本地验证仍可能不满足用户本意，例如 A 漏掉了条件。独立评分专门衡量这个差距。无行程、应该澄清却发布、因上一份行程缺失无法绑定、证据不足，在原始结果里各有标签。
- 记录真实模型调用、token、工具次数、修复与扩展次数、共享服务负载下的墙钟时间。自托管模型没有设置按 token 单价；美元字段不表示电费或 GPU 账单。
- 各比较使用项目既有三日划分。早期团队工作接触过其中部分材料，不据此推断在全新目的地或五日、七日任务上的泛化效果。
