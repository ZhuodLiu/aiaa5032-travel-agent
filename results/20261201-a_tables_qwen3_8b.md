# Module A Formal Evaluation Tables — Team Model `Qwen3-8B` (Held-out Eval, 40 Dialogues / 120 Turns)

- **Model:** `Qwen/Qwen3-8B` (`enable_thinking=False`, `temperature=0.0`, HPC2 GPU)
- **Frozen Prompt Version:** `a-2026-11-30`
- **Cold Latency (dev, 0% cached, A800):** Incremental `4.45 s/turn` vs Full-History `9.94 s/turn` (`2.24x` faster).

## Table 1: Main Metrics on `qwen3-8b`

| Method | Run ID | Exact Acc | T0 / T1 / T2 | All-OK | Field F1 | Rev. F1 | Omission | Lock Ret. | Unsup. Lock Add | Retries |
|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| Incremental (Rollout) | `20261201-214601-incremental-eval-rollout` | **0.8167** | 0.975 / 0.750 / 0.725 | 0.6500 | 0.9689 | 0.9617 | 0.0486 | 0.6250 | 2 | 5 |
| Incremental (Teacher-Forced) | `20261201-215429-incremental-eval-teacher_forced` | **0.8833** | 0.975 / 0.775 / 0.900 | 0.6500 | 0.9847 | 0.9842 | 0.0198 | 0.6250 | 2 | 3 |
| Full-History (Rollout) | `20261201-223055-full_history-eval-rollout` | **0.7333** | 0.975 / 0.675 / 0.550 | 0.4250 | 0.9455 | 0.9290 | 0.0324 | 1.0000 | 20 | 9 |
| Incremental w/o Sem. Checks | `20261201-215515-incremental-eval-rollout` | **0.8417** | 1.000 / 0.775 / 0.750 | 0.6750 | 0.9836 | 0.9764 | 0.0216 | 0.6250 | 2 | 2 |
| Rules (No-LLM Ref.) | `20261130-181506-rules-eval-rollout` | **0.9583** | 0.975 / 0.950 / 0.950 | 0.9500 | 0.9906 | 0.9897 | 0.0162 | 1.0000 | 0 | 0 |

## Table 2: Paired Bootstrap Comparisons on `qwen3-8b` (40 Base Dialogues, 2,000 Resamples)

| Comparison | Exact Acc Diff | 95% CI | Disagreed Turns (A only / B only) | State Match Diff | 95% CI |
|---|---:|---:|---:|---:|---:|
| Incremental vs Full-History | +0.0833 | [-0.0333, +0.2083] | 22 / 12 | +0.0833 | [-0.0417, +0.2167] |
| Incremental vs w/o Semantic Checks | -0.0250 | [-0.0750, +0.0000] | 0 / 3 | -0.0250 | [-0.0750, +0.0000] |
| Incremental Rollout vs Teacher-Forced | -0.0667 | [-0.1167, -0.0250] | 0 / 8 | -0.0667 | [-0.1167, -0.0250] |

## Table 3: Cross-Model Summary (`qwen3-8b` vs `deepseek-flash`)

| Model | Method | Exact Acc | T2 Acc | All-OK | Rev. F1 | Unsup. Lock Add | Retries |
|---|---|---:|---:|---:|---:|---:|---:|
| `qwen3-8b` (team 8B) | Incremental | **0.8167** | **0.7250** | **0.6500** | **0.9617** | **2** | **5** |
| `qwen3-8b` (team 8B) | Full-History | 0.7333 | 0.5500 | 0.4250 | 0.9290 | 20 | 9 |
| `deepseek-flash` (API) | Incremental | **0.9750** | **1.0000** | **0.9500** | **0.9945** | **0** | **0** |
| `deepseek-flash` (API) | Full-History | 0.9333 | 0.9500 | 0.9000 | 0.9937 | 0 | 3 |
