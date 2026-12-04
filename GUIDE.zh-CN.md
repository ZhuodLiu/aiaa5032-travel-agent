# 团队开发指南

写给 A、B、C、D 四位模块负责人。英文版的参考规则在 [CONTRIBUTING.md](CONTRIBUTING.md)，本文是中文的操作步骤。

**一句话原则：边界冻结，内部自由。** 自己目录里随便改；模块之间只通过 `contracts/` 里定好的格式交换数据。所有改进都以"新增一个实现 + 一个配置文件"的方式出现，用实验数据说明好不好。

---

## 1. 第一次上手（约 30 分钟，大部分时间在下载）

```bash
# 1) 接受 GitHub 邀请邮件后克隆
git clone https://github.com/ZhuodLiu/aiaa5032-travel-agent.git
cd aiaa5032-travel-agent

# 2) 设置你在这个仓库的提交身份（用你 GitHub 账号绑定的邮箱，否则提交不显示你的头像）
git config user.name "你的GitHub用户名"
git config user.email "你的邮箱"

# 3) Python 环境（先装 uv：pip install uv）
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -e ".[dev,ui,eval]"

# 4) 第三方代码和数据（数据库约 600 MB，不进仓库）
bash scripts/setup_third_party.sh
.venv/bin/python scripts/download_db.py
.venv/bin/python scripts/build_db.py

# 5) 验证：下面三条都能跑通就说明环境没问题
.venv/bin/pytest                                   # 应全部通过
.venv/bin/python scripts/run_experiment.py --config full --split dev --limit 3
.venv/bin/streamlit run ui/app.py                  # 浏览器里点 Start 看演示
```

要从一句自然语言开始，运行 `.venv/bin/python ui/model_demo/serve.py`，打开本机 8765 端口的[旅行规划工作台](http://127.0.0.1:8765/)。页面可继续修改同一行程、查看实时 A–D 流程和回看逐步记录。运行模式见[工作台说明](ui/model_demo/README.md)。

**Windows：** 用 Git Bash 执行上面的命令，并把路径里的 `.venv/bin/` 换成 `.venv/Scripts/`。

**国内网络：** 见第 8 节常见问题。

---

## 2. 日常开发流程

**不要直接往 `main` 推送。** 私有仓库用的是免费版，GitHub 不会拦截，只能靠大家自觉。

```bash
git switch main && git pull                 # 每次开工先同步最新代码
git switch -c c/local-repair                # 新建分支，命名：<模块字母>/<主题>

# ……写代码……

.venv/bin/ruff check . --fix                # 代码检查，会自动修格式
.venv/bin/pytest -m "not db"                # 和 CI 跑的测试一样
git add -A
git commit -m "c: local-first repair with scope widening"
git push -u origin c/local-repair
```

然后在 GitHub 网页上点 **Compare & pull request** 开 PR（装了 `gh` 也可以用 `gh pr create --fill`）。

* PR 里按模板勾选"接口影响"。如果是实验相关的改动，贴上 `run_experiment.py` 的结果摘要。
* 等 CI 变绿：
  * 只改了自己目录的 PR，自己点 **Squash and merge**；
  * 动了 `contracts/`、`common/`、`modules/d_harness/` 的 PR，等 D 审核后再合并。
* 合并之后：`git switch main && git pull && git branch -d c/local-repair`
* 分支开了好几天、`main` 有了更新：`git fetch origin && git merge origin/main`，有冲突就解决后提交。
* 提交信息格式：`<模块字母>: <做了什么>`，例如 `b: diversity-aware ranking`、`d: add LLM judge baseline`。

---

## 3. 怎么做改进（最重要的一节）

| 你想做的事 | 正确做法 |
|---|---|
| 换算法、加新方法 | **新建文件 + 新的注册名 + 新的配置文件**。旧实现保留，基线和消融实验要能复现 |
| 调参数 | 写进配置文件的 `params:`，不要写死在代码里 |
| 想多返回一些信息 | 先放进输出的 `extras` 字典，并在你模块的 README 里写明 key 的含义；稳定后再提 PR 升级成正式字段 |
| 需要别的模块配合（比如 C 希望 B 多给一种信息） | 开 Issue，@ 对方和 D 讨论。**不要直接改别人的目录** |
| 想让 harness 根据你的能力调整行为 | 在 `Capabilities` 里声明，例如 C 的 Z3 求解器声明 `exact=True` 后，D 才会把"无解"报告成"已证明" |
| 要改 `contracts/` | 见第 6 节 |

**禁止事项：**

* 在自己模块里直接调用别的模块（例如 C 自己去调 B 补查候选）。应该在返回结果里说明需要什么，由 D 决定下一步。
* 修改 `mocks/` 来迁就自己的实现。mocks 是 D 开发时用的替身，你的真实实现写好后，在配置里替换掉它。
* 在 harness 或别人的代码里写 `if 某个配置名 == ...` 这样的特殊判断。
* 把数据库、`third_party/`、`runs/`、`.env`、API key 提交进仓库。
* 在 eval 集上调参。

### 示例：C 接入 Z3 规划器

```python
# modules/c_planner/z3_planner.py
from contracts.registry import register
from contracts.schemas import Capabilities, SolveResult

@register("planner", "z3")
class Z3Planner:
    capabilities = Capabilities(name="z3", exact=True, supports_locks=True,
                                supports_min_change=True, supports_repair_scope=True)

    def __init__(self, db, timeout_s: float = 15, **_):
        self.db, self.timeout_s = db, timeout_s

    def solve(self, spec, candidates, prev_plan, scope, time_limit_s) -> SolveResult:
        ...  # 无解时返回 status="infeasible" 和 conflict，不要抛异常
```

1. 在 `contracts/registry.py` 的 `_PACKAGES` 里加一行 `"modules.c_planner"`，并新建 `modules/c_planner/__init__.py`，在里面 `from modules.c_planner import z3_planner`。
2. 复制 `configs/full.yaml` 为 `configs/c_z3.yaml`，把 `planner: greedy` 改成 `planner: z3`；参数写在 `params: {planner: {timeout_s: 15}}`。
3. 写测试 `tests/test_c_planner.py`，用迷你世界的 fixture（见第 4 节）。
4. 和现有版本对比：

   ```bash
   .venv/bin/python scripts/run_experiment.py --config c_z3 --split dev --official
   .venv/bin/python scripts/run_experiment.py --config full --split dev --official
   ```

5. 以后要再改进，就注册成 `z3_v2` 并配一个新配置文件，而不是覆盖 `z3`。已经报告过结果的实现不要再改。

A 和 B 的做法相同，接口说明在 `modules/a_constraints/README.md` 和 `modules/b_retrieval/README.md`。

---

## 4. 测试规范

* 每个实现至少写 3 类测试：
  * **成功**：正常输入，返回合理结果；
  * **失败**：例如 C 无解时返回 `infeasible`，A 遇到歧义时把问题写进 `ambiguities`，**不能抛异常**；
  * **边界**：锁定项、被排除的实体、缺字段等。
* 用 `tests/conftest.py` 里的迷你世界：两个城市、几家餐厅和酒店，fixture 有 `mini_db`、`spec`、`plan`、`task`。测试不到一秒，而且不需要真实数据库。
* 需要真实数据库的测试加 `@pytest.mark.db`。CI 会跳过这些测试，本地会跑。
* 契约测试会自动检查：每个配置文件都能组装起来，每个实现都满足接口。改过 schema 之后运行 `scripts/export_examples.py` 重新生成示例。

---

## 5. 实验与结果规范（关系到期末报告）

1. **所有实验都通过配置文件运行**：`run_experiment.py --config <名字>`。结果在 `runs/<run_id>/summary.json`，里面记录了配置哈希。
2. **数据划分**：dev 集（`three_day_dev.json`，20 个任务）随便用；eval 集（40 个任务）只在 11 月 23 日之后的正式实验里跑，跑之前冻结配置。
3. **LLM**：统一使用 `common/llm.py`，它带缓存，会统计 token 和成本。固定模型版本（例如 `qwen3:8b`），`temperature=0`；改了 prompt 也要在配置或代码里留下记录。
4. **可追溯**：报告里的每个数字都要附上"配置名 + run_id + commit hash"。
5. **失败案例**：在 UI 的回放模式里看 trace，截图写进报告。
6. **正式结果**：`runs/` 不进仓库；把正式实验的 `summary.json` 复制到 `results/<日期>-<配置名>.json` 再提交。

---

## 6. 修改接口（`contracts/`）

* **新增**可选字段，或者新增 `extras` 的 key：直接开 PR。
* **删除、改名或改变字段含义**：先在群里说一声。同一个 PR 里要升级 `SCHEMA_VERSION`、更新 `contracts/CHANGELOG.md`、运行 `scripts/export_examples.py` 重新生成示例，并改掉 `mocks/` 和所有调用方。
* `contracts/`、`common/`、`modules/d_harness/` 的改动都由 D 审核。

---

## 7. 任务管理与每周节奏

* **任务用 GitHub Issues 记录。** 开 Issue 时选模板，打上模块标签（`A-constraints`、`B-retrieval`、`C-planner`、`D-harness`，以及 `contracts`、`experiment`），再挂到对应的里程碑上。
* **每周日晚集成检查：** 合并各自的分支 → `pytest` → 10 个 dev 任务冒烟测试 → 在群里同步一句结果。
* **里程碑（对应小组提案第 7 节）：**

| 截止 | 里程碑 |
|---|---|
| 11/08 | 各模块的最小可运行版本 |
| 11/15 | 三日任务端到端打通，B0、B2 能跑 |
| 11/22 | 定向补查、局部修复、Global-Stable 完成，动态修改数据集完成，冻结评测配置 |
| 11/29 | 正式实验和消融实验跑完 |
| 12/06 | 演示、报告初稿、答辩排练 |
| 12/13 | 提交终稿（12/07 答辩） |

---

## 8. 常见问题

* **pip/uv 装包卡住：** 换清华镜像并绕过代理：
  `NO_PROXY=pypi.tuna.tsinghua.edu.cn uv pip install --python .venv/bin/python --index-url https://pypi.tuna.tsinghua.edu.cn/simple -e ".[dev,ui,eval]"`
* **HuggingFace 连不上：** 运行 `download_db.py` 前加上 `HF_ENDPOINT=https://hf-mirror.com`。
* **Google Drive 下不了数据库：** 找 D 要 `travelplanner_database.zip`（59 MB），放到 `data/download/` 下，再运行 `download_db.py`，脚本会跳过下载这一步。
* **CI 变红：** 在 PR 页面点进去，看是 `ruff` 还是 `pytest` 失败；本地运行同样的两条命令修好后，再 push 一次即可。
* **不小心在本地 `main` 上提交了，还没 push：** 先 `git branch 我的新分支` 把提交保存到新分支，再 `git reset --hard origin/main` 把 `main` 恢复，然后 `git switch 我的新分支` 继续工作。
* **已经 push 到了 `main`：** 不要 force push，找 D 处理（一般用 `git revert`）。
* **团队模型：** GPU 服务器上的 Qwen3-8B（vLLM）。复制 `.env.example` 为 `.env`，向 D 要密钥，运行 `bash scripts/llm_tunnel.sh --keep-alive`，详见 README 的 "LLM endpoint" 一节。
