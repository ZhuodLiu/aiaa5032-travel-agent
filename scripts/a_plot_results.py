"""Generate reproducible vector SVG figures and Markdown/LaTeX tables from
archived Module A eval summaries (results/20261130-a_*.json).

Zero external plotting dependencies (pure Python standard library), so any
teammate or CI run can regenerate the exact same figures.

Usage:
    python scripts/a_plot_results.py
"""

from __future__ import annotations

import json
from html import escape
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
FIGURES = RESULTS / "figures"

DATE_PREFIX = "20261130"


def _load(name: str) -> dict[str, Any]:
    return json.loads((RESULTS / f"{DATE_PREFIX}-{name}.json").read_text(encoding="utf-8"))


def _svg_header(w: int, h: int, title: str) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        f"  <title>{escape(title)}</title>",
        "  <style>",
        "    .bg { fill: #ffffff; }",
        "    .title { font: 700 17px 'Segoe UI', Arial, sans-serif; fill: #1a202c; }",
        "    .subtitle { font: 400 12px 'Segoe UI', Arial, sans-serif; fill: #4a5568; }",
        "    .axis { stroke: #cbd5e0; stroke-width: 1; }",
        "    .grid { stroke: #edf2f7; stroke-width: 1; }",
        "    .tick { font: 400 11px 'Segoe UI', Arial, sans-serif; fill: #4a5568; }",
        "    .label { font: 600 11.5px 'Segoe UI', Arial, sans-serif; fill: #2d3748; }",
        "    .val { font: 600 10.5px 'Segoe UI', Arial, sans-serif; fill: #1a202c; }",
        "    .legend { font: 500 11.5px 'Segoe UI', Arial, sans-serif; fill: #2d3748; }",
        "    .note { font: 400 10.5px 'Segoe UI', Arial, sans-serif; fill: #718096; }",
        "  </style>",
        f'  <rect class="bg" width="{w}" height="{h}" rx="6"/>',
    ]


def plot_fig1_main_metrics(runs: dict[str, dict[str, Any]], cmp: dict[str, Any]) -> Path:
    w, h = 860, 440
    left, right, top, bottom = 70, 30, 95, 95
    pw, ph = w - left - right, h - top - bottom

    methods = [
        ("Incremental\n(Rollout)", runs["inc"]),
        ("Incremental\n(Teacher-Forced)", runs["tf"]),
        ("Full-History\n(Rollout)", runs["fh"]),
        ("Incremental\nw/o Sem. Checks", runs["nosem"]),
        ("Rules\n(No-LLM Ref.)", runs["rules"]),
    ]
    metrics = [
        ("Exact State Acc.", "#2563eb", lambda d: d["exact_state_accuracy"]),
        ("Dialogues All OK", "#0d9488", lambda d: d["dialogues_all_correct"]),
        ("Clarification Recall", "#f59e0b", lambda d: d["clarification"]["recall"]),
    ]

    lines = _svg_header(w, h, "Module A Main Evaluation Metrics (Held-out Eval)")
    lines.append(f'  <text x="{left}" y="32" class="title">Module A: Held-out Eval Performance (40 Dialogues / 120 Turns)</text>')
    ci_fh = cmp["incremental_vs_full_history"]["exact"]
    ci_ns = cmp["incremental_vs_nosem"]["exact"]
    sub = (f"Model: {runs['inc']['llm_model']} (T=0.0, prompt {runs['inc']['prompt_version']}) | "
           f"Inc vs Full-History: +{ci_fh['diff']*100:.2f} pp (CI [{ci_fh['ci95'][0]*100:.1f}, {ci_fh['ci95'][1]*100:.1f}]) | "
           f"Inc vs w/o Sem.: +{ci_ns['diff']*100:.2f} pp (CI [{ci_ns['ci95'][0]*100:.1f}, {ci_ns['ci95'][1]*100:.1f}])")
    lines.append(f'  <text x="{left}" y="52" class="subtitle">{escape(sub)}</text>')

    # Legend
    lx = left
    for name, color, _ in metrics:
        lines.append(f'  <rect x="{lx}" y="66" width="12" height="12" rx="2" fill="{color}"/>')
        lines.append(f'  <text x="{lx + 18}" y="76" class="legend">{escape(name)}</text>')
        lx += 165

    # Y gridlines (0.4 to 1.0)
    y_min, y_max = 0.4, 1.0
    for tick in [0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]:
        y = top + ph * (1.0 - (tick - y_min) / (y_max - y_min))
        lines.append(f'  <line x1="{left}" y1="{y:.1f}" x2="{w - right}" y2="{y:.1f}" class="grid"/>')
        lines.append(f'  <text x="{left - 10}" y="{y + 4:.1f}" text-anchor="end" class="tick">{int(round(tick * 100))}%</text>')
    lines.append(f'  <line x1="{left}" y1="{top + ph}" x2="{w - right}" y2="{top + ph}" class="axis"/>')
    lines.append(f'  <line x1="{left}" y1="{top}" x2="{left}" y2="{top + ph}" class="axis"/>')

    group_w = pw / len(methods)
    bar_w = 34
    gap = 6
    total_bars_w = len(metrics) * bar_w + (len(metrics) - 1) * gap

    for gi, (mlabel, data) in enumerate(methods):
        gx = left + gi * group_w + (group_w - total_bars_w) / 2
        for mi, (_, color, getter) in enumerate(metrics):
            val = float(getter(data))
            clamped = max(y_min, min(y_max, val))
            bh = ph * (clamped - y_min) / (y_max - y_min)
            bx = gx + mi * (bar_w + gap)
            by = top + ph - bh
            lines.append(f'  <rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w}" height="{bh:.1f}" rx="3" fill="{color}"/>')
            lines.append(f'  <text x="{bx + bar_w / 2:.1f}" y="{by - 5:.1f}" text-anchor="middle" class="val">{val * 100:.1f}%</text>')
        cx = left + (gi + 0.5) * group_w
        for li, part in enumerate(mlabel.split("\n")):
            lines.append(f'  <text x="{cx:.1f}" y="{top + ph + 20 + li * 15}" text-anchor="middle" class="label">{escape(part)}</text>')

    lines.append(f'  <text x="{left}" y="{h - 16}" class="note">Y-axis starts at 40% for readability. Paired bootstrap resamples 40 base dialogues (2,000 iterations).</text>')
    lines.append("</svg>")
    out = FIGURES / "fig1_main_metrics.svg"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def plot_fig2_categories(runs: dict[str, dict[str, Any]]) -> Path:
    cats = [
        ("conflict", "Conflict (n=4)"),
        ("unsupported", "Unsupported (n=3)"),
        ("unlock", "Unlock (n=4)"),
        ("withdraw", "Withdraw (n=6)"),
        ("compound_budget_lock", "Budget + Lock (n=8)"),
        ("lock", "Lock (n=13)"),
        ("initial", "Initial Turn 0 (n=40)"),
        ("ambiguous", "Ambiguous (n=7)"),
        ("exclude", "Exclude Entity (n=13)"),
        ("budget_scale", "Budget Scale (n=7)"),
    ]
    series = [
        ("Incremental (Rollout)", "#2563eb", runs["inc"]),
        ("Full-History (Rollout)", "#7c3aed", runs["fh"]),
        ("Incremental w/o Sem. Checks", "#dc2626", runs["nosem"]),
    ]

    w, h = 840, 480
    left, right, top, bottom = 175, 55, 88, 45
    pw, ph = w - left - right, h - top - bottom
    row_h = ph / len(cats)
    bar_h = 9

    lines = _svg_header(w, h, "Exact State Accuracy by Turn Category")
    lines.append('  <text x="24" y="32" class="title">Exact State Accuracy by Turn Category (Held-out Eval)</text>')
    lines.append('  <text x="24" y="52" class="subtitle">Semantic update checks are critical for lock conflicts (100% vs 0%) and unsupported requests (100% vs 0%).</text>')

    lx = 24
    for name, color, _ in series:
        lines.append(f'  <rect x="{lx}" y="64" width="12" height="12" rx="2" fill="{color}"/>')
        lines.append(f'  <text x="{lx + 18}" y="74" class="legend">{escape(name)}</text>')
        lx += 215

    for tick in [0.0, 0.25, 0.5, 0.75, 1.0]:
        x = left + pw * tick
        lines.append(f'  <line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top + ph}" class="grid"/>')
        lines.append(f'  <text x="{x:.1f}" y="{top + ph + 18}" text-anchor="middle" class="tick">{int(tick * 100)}%</text>')
    lines.append(f'  <line x1="{left}" y1="{top}" x2="{left}" y2="{top + ph}" class="axis"/>')
    lines.append(f'  <line x1="{left}" y1="{top + ph}" x2="{w - right}" y2="{top + ph}" class="axis"/>')

    for ci, (ckey, clabel) in enumerate(cats):
        ry = top + ci * row_h
        cy = ry + row_h / 2
        lines.append(f'  <text x="{left - 10}" y="{cy + 4:.1f}" text-anchor="end" class="label">{escape(clabel)}</text>')
        start_y = cy - (len(series) * bar_h + (len(series) - 1) * 2) / 2
        for si, (_, color, data) in enumerate(series):
            acc = float(data["exact_by_category"][ckey]["acc"])
            by = start_y + si * (bar_h + 2)
            bw = max(2.0, pw * acc)
            lines.append(f'  <rect x="{left}" y="{by:.1f}" width="{bw:.1f}" height="{bar_h}" rx="2" fill="{color}"/>')
            if acc < 1.0:
                lines.append(f'  <text x="{left + bw + 5:.1f}" y="{by + 8.5:.1f}" class="val">{acc * 100:.0f}%</text>')

    lines.append('  <text x="24" y="470" class="note">Categories not shown (add_constraint, budget_set, budget_adjust, noop) achieved 100% across all three configurations.</text>')
    lines.append("</svg>")
    out = FIGURES / "fig2_category_breakdown.svg"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def plot_fig3_efficiency(runs: dict[str, dict[str, Any]]) -> Path:
    inc, fh = runs["inc"], runs["fh"]
    w, h = 820, 340
    lines = _svg_header(w, h, "Efficiency vs Accuracy: Incremental vs Full-History")
    lines.append('  <text x="30" y="32" class="title">Execution Cost &amp; Accuracy Comparison (Held-out Eval, 120 Turns)</text>')
    tok_save = (1.0 - inc["cost"]["tokens_per_turn"] / fh["cost"]["tokens_per_turn"]) * 100
    speedup = fh["cost"]["latency_s_per_turn"] / inc["cost"]["latency_s_per_turn"]
    lines.append(f'  <text x="30" y="52" class="subtitle">Incremental uses {tok_save:.1f}% fewer tokens/turn, runs {speedup:.2f}x faster, requires 0 vs {fh["cost"]["retried_turns"]} retries, and gains +{(inc["exact_state_accuracy"]-fh["exact_state_accuracy"])*100:.2f} pp exact accuracy.</text>')

    panels = [
        ("Tokens per Turn (lower is better)", 30, 350,
         [("Incremental", inc["cost"]["tokens_per_turn"], "#2563eb", f"{inc['cost']['tokens_per_turn']:.0f}"),
          ("Full-History", fh["cost"]["tokens_per_turn"], "#7c3aed", f"{fh['cost']['tokens_per_turn']:.0f}")], 3500.0),
        ("Latency per Turn in Seconds (lower is better)", 430, 350,
         [("Incremental", inc["cost"]["latency_s_per_turn"], "#2563eb", f"{inc['cost']['latency_s_per_turn']:.2f} s"),
          ("Full-History", fh["cost"]["latency_s_per_turn"], "#7c3aed", f"{fh['cost']['latency_s_per_turn']:.2f} s")], 12.0),
    ]
    top, ph = 95, 180
    for ptitle, px, pw, bars, vmax in panels:
        lines.append(f'  <text x="{px + pw / 2:.1f}" y="82" text-anchor="middle" class="label">{escape(ptitle)}</text>')
        lines.append(f'  <line x1="{px}" y1="{top + ph}" x2="{px + pw}" y2="{top + ph}" class="axis"/>')
        bw = 90
        for i, (blabel, val, color, vstr) in enumerate(bars):
            bx = px + 55 + i * 150
            bh = ph * (val / vmax)
            by = top + ph - bh
            lines.append(f'  <rect x="{bx}" y="{by:.1f}" width="{bw}" height="{bh:.1f}" rx="4" fill="{color}"/>')
            lines.append(f'  <text x="{bx + bw / 2:.1f}" y="{by - 8:.1f}" text-anchor="middle" class="val">{escape(vstr)}</text>')
            lines.append(f'  <text x="{bx + bw / 2:.1f}" y="{top + ph + 20}" text-anchor="middle" class="label">{escape(blabel)}</text>')

    lines.append('  <text x="30" y="324" class="note">Both methods use identical deepseek-flash (T=0.0), shared update validation layer, and max_retries=1 (zero cached calls during cold eval).</text>')
    lines.append("</svg>")
    out = FIGURES / "fig3_efficiency_tradeoff.svg"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def write_tables(runs: dict[str, dict[str, Any]], cmp: dict[str, Any]) -> Path:
    rows = [
        ("Incremental (Rollout)", runs["inc"]),
        ("Incremental (Teacher-Forced)", runs["tf"]),
        ("Full-History (Rollout)", runs["fh"]),
        ("Incremental w/o Sem. Checks", runs["nosem"]),
        ("Rules (No-LLM Ref.)", runs["rules"]),
    ]
    md = [
        "# Module A Formal Evaluation Tables (Held-out Eval, 40 Dialogues / 120 Turns)",
        "",
        f"- **Model:** `{runs['inc']['llm_model']}` (`temperature=0.0`)",
        f"- **Frozen Prompt Version:** `{runs['inc']['prompt_version']}`",
        "",
        "## Table 1: Main Metrics",
        "",
        "| Method | Run ID | Config Hash | Exact Acc | Dialogues All OK | Field F1 | Rev. F1 | Omission | Lock Ret. | Clarify P / R | Tok/turn | Latency/turn | Retries |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for label, d in rows:
        c = d["cost"]
        tok = f"{c['tokens_per_turn']:.1f}" if c["llm_calls_cached"] == 0 else f"{c['tokens_per_turn']:.1f}*"
        lat = f"{c['latency_s_per_turn']:.2f}s" if c["llm_calls_cached"] == 0 else f"{c['latency_s_per_turn']:.2f}s*"
        md.append(
            f"| {label} | `{d['run_id']}` | `{d['config_hash']}` | "
            f"{d['exact_state_accuracy']:.4f} | {d['dialogues_all_correct']:.4f} | "
            f"{d['field']['f1']:.4f} | {d['field_revisions']['f1']:.4f} | "
            f"{d['omission_rate']:.4f} | {d['lock_retention']:.4f} | "
            f"{d['clarification']['precision']:.3f} / {d['clarification']['recall']:.3f} | "
            f"{tok} | {lat} | {c['retried_turns']} |"
        )
    md += [
        "",
        "> `*` denotes runs that reused cached cold-run LLM replies (`teacher_forced`: 99/120 cached; `a_incremental_nosem`: 117/120 cached).",
        "",
        "## Table 2: Paired Bootstrap Comparisons (40 Base Dialogues, 2,000 Resamples)",
        "",
        "| Comparison | Exact Acc Diff | 95% CI | Disagreed Turns (A only / B only) | State Match Diff | 95% CI |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for label, key in [
        ("Incremental vs Full-History", "incremental_vs_full_history"),
        ("Incremental vs w/o Semantic Checks", "incremental_vs_nosem"),
        ("Incremental Rollout vs Teacher-Forced", "rollout_vs_teacher_forced"),
    ]:
        e, s = cmp[key]["exact"], cmp[key]["state_match"]
        md.append(
            f"| {label} | {e['diff']:+.4f} | [{e['ci95'][0]:+.4f}, {e['ci95'][1]:+.4f}] | "
            f"{e['a_only_correct']} / {e['b_only_correct']} | "
            f"{s['diff']:+.4f} | [{s['ci95'][0]:+.4f}, {s['ci95'][1]:+.4f}] |"
        )
    md += [
        "",
        "## LaTeX Snippet (Table 1)",
        "",
        "```latex",
        r"\begin{table}[t]",
        r"\centering",
        r"\small",
        r"\caption{Held-out evaluation of Module A on 40 three-day dialogues (120 turns, \texttt{deepseek-flash}, $T=0$).}",
        r"\begin{tabular}{lccccccc}",
        r"\toprule",
        r"Method & Exact Acc & All-OK & Field F1 & Rev. F1 & Omission & Clarify R & Tok / Lat \\",
        r"\midrule",
    ]
    for label, d in rows:
        c = d["cost"]
        cost_str = f"{c['tokens_per_turn']:.0f} / {c['latency_s_per_turn']:.2f}s" if c["llm_calls_cached"] == 0 else "cached"
        md.append(
            f"{label} & {d['exact_state_accuracy']:.4f} & {d['dialogues_all_correct']:.4f} & "
            f"{d['field']['f1']:.4f} & {d['field_revisions']['f1']:.4f} & {d['omission_rate']:.4f} & "
            f"{d['clarification']['recall']:.2f} & {cost_str} \\\\"
        )
    md += [r"\bottomrule", r"\end{tabular}", r"\end{table}", "```", ""]
    out = RESULTS / f"{DATE_PREFIX}-a_tables.md"
    out.write_text("\n".join(md), encoding="utf-8")
    return out


def main() -> None:
    FIGURES.mkdir(parents=True, exist_ok=True)
    runs = {
        "inc": _load("a_incremental-eval-rollout"),
        "tf": _load("a_incremental-eval-teacher_forced"),
        "fh": _load("a_full_history-eval-rollout"),
        "nosem": _load("a_incremental_nosem-eval-rollout"),
        "rules": _load("a_rules-eval-rollout"),
    }
    cmp = _load("a_comparisons-eval")
    outs = [
        plot_fig1_main_metrics(runs, cmp),
        plot_fig2_categories(runs),
        plot_fig3_efficiency(runs),
        write_tables(runs, cmp),
    ]
    for p in outs:
        print("wrote", p)


if __name__ == "__main__":
    main()
