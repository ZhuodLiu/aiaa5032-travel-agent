# AIAA5032 系统测评

[12 月 4 日九组完整报告](system-report.zh.md)涵盖 A→B→C→D 端到端表现、D 的离线自进化、验证器故障测试和无解诊断。[12 月 5 日 D 复测](../../D_EVALUATION.zh.md)说明了减少误问后，有多少次实际交付了合格行程，以及对新措辞仍有哪些局限。

| 实验 | 每个版本的规模 | 结果 |
| --- | --- | --- |
| 初始九组系统对照 | 40 个行程 × 3 次重复 × 3 轮，共 9 组 | [3,240 行逐轮评分](system-matrix.csv) |
| 验证器维护后复测 | 同一规模，含规则策略、混合策略和读取标注约束的 oracle 对照 | [1,080 行逐轮评分](validator-followup.csv) |
| 修改前核对，早期与修订版 | 第一批含关闭和初版两组，修订版另跑一组 | [初版 720 行](clarification-initial.csv) · [修订版 360 行](clarification-revised.csv) · [三组汇总](../20261205-d_revision_guard.json) |
| 减少误问的新旧同批对照 | 两组分别用自己的历史和上轮展示的行程 | [720 行逐轮评分](fewer-questions.csv) · [计数、置信区间及盲评](../20261205-d_fewer_questions.json) |
| 独立新措辞盲测 | 16 条中英文后续请求 × 两个版本 | [原话、预期动作、实际动作与完整正确性](new-wording.csv) |

正式矩阵每行由配置、行程编号、重复号和轮次唯一标识。第 0 轮是首次规划。后两轮的 `expected` 表示应澄清或给出方案，`outcome` 是系统动作，`score_status` 和 `correct` 来自独立评分。评分为 1 表示该轮通过。模型与非模型对照的输入差异、历史批次中 CPU 与 GPU 的使用范围见完整报告。

[来源索引](source-index.json)记录每组运行的代码提交、配置指纹及原始结果文件的 SHA-256。所列批次包含重复使用的行程，不能把行数当作独立样本量。

### 核查原始记录

[下载脱敏原始测评记录（ZIP）](https://github.com/ZhuodLiu/aiaa5032-travel-agent/releases/download/aiaa5032-final-2026/AIAA5032-raw-evaluation-records.zip)。包内收录 6,011 份来源文件。可用对话检查点、模块事件和逐轮输出来复核上表的 6,120 条正式评分，也可查看独立新措辞盲测中两版系统各自的 16 条输出。另有 570 份历史开发、冒烟和辅助记录放在 `supplement/` 中，单独归档。

解压后先读 `README.zh.md`。`file-map.json` 记录每份来源文件和脱敏副本的 SHA-256，`verify_measures.py` 可将包内记录与本目录的评分表逐条核对。
