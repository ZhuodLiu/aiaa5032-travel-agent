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


def _load(name: str, prefix: str = DATE_PREFIX) -> dict[str, Any]:
    return json.loads((RESULTS / f"{prefix}-{name}.json").read_text(encoding="utf-8"))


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


def plot_fig4_qwen3_8b(qruns: dict[str, dict[str, Any]], qcmp: dict[str, Any]) -> Path:
    w, h = 860, 420
    lines = _svg_header(w, h, "Module A on Team Model Qwen3-8B (Held-out Eval)")
    inc, tf, fh, ns = qruns["inc"], qruns["tf"], qruns["fh"], qruns["nosem"]
    e_fh = qcmp["incremental_vs_full_history"]["exact"]
    e_tf = qcmp["rollout_vs_teacher_forced"]["exact"]
    lines.append('  <text x="30" y="32" class="title">Module A on Team Model Qwen3-8B (Held-out Eval, 40 Dialogues / 120 Turns)</text>')
    sub = (f"Inc vs Full-History: +{e_fh['diff']*100:.2f} pp (22 vs 12 turns; All-OK 65.0% vs 42.5%) | "
           f"Error propagation (Rollout vs TF): {e_tf['diff']*100:.2f} pp (CI [{e_tf['ci95'][0]*100:.1f}, {e_tf['ci95'][1]*100:.1f}])")
    lines.append(f'  <text x="30" y="52" class="subtitle">{escape(sub)}</text>')

    # Left panel: Overall Exact Acc & All-OK
    lx, lw, top, ph = 55, 400, 105, 225
    lines.append(f'  <text x="{lx + lw / 2:.1f}" y="82" text-anchor="middle" class="label">Overall Accuracy (Exact Acc &amp; Dialogues All-OK)</text>')
    for tick in [0.0, 0.25, 0.5, 0.75, 1.0]:
        y = top + ph * (1.0 - tick)
        lines.append(f'  <line x1="{lx}" y1="{y:.1f}" x2="{lx + lw}" y2="{y:.1f}" class="grid"/>')
        lines.append(f'  <text x="{lx - 8}" y="{y + 4:.1f}" text-anchor="end" class="tick">{int(tick*100)}%</text>')
    lines.append(f'  <line x1="{lx}" y1="{top + ph}" x2="{lx + lw}" y2="{top + ph}" class="axis"/>')
    lines.append(f'  <line x1="{lx}" y1="{top}" x2="{lx}" y2="{top + ph}" class="axis"/>')
    items = [("Inc.\nRollout", inc), ("Inc.\nTF", tf), ("Full-Hist.\nRollout", fh), ("Inc. w/o\nSem.", ns)]
    gw = lw / len(items)
    for gi, (lbl, d) in enumerate(items):
        gx = lx + gi * gw + 18
        for mi, (col, val) in enumerate([("#2563eb", d["exact_state_accuracy"]), ("#0d9488", d["dialogues_all_correct"])]):
            bx = gx + mi * 32
            bh = ph * val
            by = top + ph - bh
            lines.append(f'  <rect x="{bx:.1f}" y="{by:.1f}" width="26" height="{bh:.1f}" rx="3" fill="{col}"/>')
            lines.append(f'  <text x="{bx + 13:.1f}" y="{by - 4:.1f}" text-anchor="middle" class="val">{val*100:.1f}%</text>')
        cx = lx + (gi + 0.5) * gw
        for li, part in enumerate(lbl.split("\n")):
            lines.append(f'  <text x="{cx:.1f}" y="{top + ph + 18 + li * 14}" text-anchor="middle" class="label">{escape(part)}</text>')

    # Right panel: Turn-by-turn degradation (Turn 0 -> Turn 1 -> Turn 2)
    rx, rw = 505, 325
    lines.append(f'  <text x="{rx + rw / 2:.1f}" y="82" text-anchor="middle" class="label">Per-Turn Exact Accuracy (Turn 0 &#8594; Turn 2)</text>')
    for tick in [0.4, 0.6, 0.8, 1.0]:
        y = top + ph * (1.0 - (tick - 0.4) / 0.6)
        lines.append(f'  <line x1="{rx}" y1="{y:.1f}" x2="{rx + rw}" y2="{y:.1f}" class="grid"/>')
        lines.append(f'  <text x="{rx - 8}" y="{y + 4:.1f}" text-anchor="end" class="tick">{int(tick*100)}%</text>')
    lines.append(f'  <line x1="{rx}" y1="{top + ph}" x2="{rx + rw}" y2="{top + ph}" class="axis"/>')
    lines.append(f'  <line x1="{rx}" y1="{top}" x2="{rx}" y2="{top + ph}" class="axis"/>')
    xs = [rx + 45, rx + rw / 2, rx + rw - 45]
    for t_i, x in enumerate(xs):
        lines.append(f'  <text x="{x:.1f}" y="{top + ph + 18}" text-anchor="middle" class="label">Turn {t_i}</text>')
    for label, col, d, dy in [
        ("Incremental (TF)", "#0d9488", tf, -10),
        ("Incremental (Rollout)", "#2563eb", inc, -10),
        ("Full-History (Rollout)", "#7c3aed", fh, 14),
    ]:
        pts = []
        for t_i, x in enumerate(xs):
            v = float(d["exact_by_turn"][str(t_i)])
            y = top + ph * (1.0 - (v - 0.4) / 0.6)
            pts.append((x, y, v))
        d_str = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y, _) in enumerate(pts))
        lines.append(f'  <path d="{d_str}" fill="none" stroke="{col}" stroke-width="2.5"/>')
        for i, (x, y, v) in enumerate(pts):
            lines.append(f'  <circle cx="{x:.1f}" cy="{y:.1f}" r="4.5" fill="{col}"/>')
            if i == 2 or (i == 1 and label != "Incremental (TF)"):
                lines.append(f'  <text x="{x:.1f}" y="{y + dy:.1f}" text-anchor="middle" class="val">{v*100:.1f}%</text>')

    # Compact legend at bottom
    leg = [("#2563eb", "Exact State Acc / Inc. Rollout"), ("#0d9488", "Dialogues All-OK / Inc. TF"), ("#7c3aed", "Full-History Rollout")]
    lx0 = 55
    for col, txt in leg:
        lines.append(f'  <rect x="{lx0}" y="{h - 46}" width="11" height="11" rx="2" fill="{col}"/>')
        lines.append(f'  <text x="{lx0 + 16}" y="{h - 36}" class="legend">{escape(txt)}</text>')
        lx0 += 255
    lines.append(f'  <text x="55" y="{h - 14}" class="note">Qwen/Qwen3-8B (enable_thinking=False, T=0.0, frozen prompt a-2026-11-30). Full-History drops to 55.0% by Turn 2 (+17.5 pp gap).</text>')
    lines.append("</svg>")
    out = FIGURES / "fig4_qwen3_8b_main.svg"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def plot_fig5_cross_model(druns: dict[str, dict[str, Any]], qruns: dict[str, dict[str, Any]]) -> Path:
    w, h = 840, 360
    lines = _svg_header(w, h, "Cross-Model Robustness: Qwen3-8B vs DeepSeek-Flash")
    lines.append('  <text x="30" y="32" class="title">Cross-Model Evaluation: Qwen3-8B (Team Model) vs DeepSeek-Flash</text>')
    lines.append('  <text x="30" y="52" class="subtitle">Incremental updates outperform Full-History on both models, with a much larger gain on the 8B local model (+8.33 pp vs +4.17 pp).</text>')

    panels = [
        ("Exact State Accuracy (120 Turns)", 45, 340, 1.0, True, [
            ("Qwen3-8B", qruns["inc"]["exact_state_accuracy"], qruns["fh"]["exact_state_accuracy"]),
            ("DeepSeek-Flash", druns["inc"]["exact_state_accuracy"], druns["fh"]["exact_state_accuracy"]),
        ]),
        ("Dialogues All-Correct (40 Dialogues)", 455, 340, 1.0, True, [
            ("Qwen3-8B", qruns["inc"]["dialogues_all_correct"], qruns["fh"]["dialogues_all_correct"]),
            ("DeepSeek-Flash", druns["inc"]["dialogues_all_correct"], druns["fh"]["dialogues_all_correct"]),
        ]),
    ]
    top, ph = 98, 185
    for ptitle, px, pw, vmax, is_pct, groups in panels:
        lines.append(f'  <text x="{px + pw / 2:.1f}" y="82" text-anchor="middle" class="label">{escape(ptitle)}</text>')
        for tick in [0.0, 0.25, 0.5, 0.75, 1.0]:
            y = top + ph * (1.0 - tick / vmax)
            lines.append(f'  <line x1="{px}" y1="{y:.1f}" x2="{px + pw}" y2="{y:.1f}" class="grid"/>')
            lines.append(f'  <text x="{px - 8}" y="{y + 4:.1f}" text-anchor="end" class="tick">{int(tick*100)}%</text>')
        lines.append(f'  <line x1="{px}" y1="{top + ph}" x2="{px + pw}" y2="{top + ph}" class="axis"/>')
        lines.append(f'  <line x1="{px}" y1="{top}" x2="{px}" y2="{top + ph}" class="axis"/>')
        gw = pw / len(groups)
        for gi, (glabel, v_inc, v_fh) in enumerate(groups):
            gx = px + gi * gw + 32
            for mi, (col, v) in enumerate([("#2563eb", v_inc), ("#7c3aed", v_fh)]):
                bx = gx + mi * 56
                bh = ph * (v / vmax)
                by = top + ph - bh
                lines.append(f'  <rect x="{bx:.1f}" y="{by:.1f}" width="46" height="{bh:.1f}" rx="4" fill="{col}"/>')
                txt = f"{v*100:.1f}%" if is_pct else f"{v:.0f}"
                lines.append(f'  <text x="{bx + 23:.1f}" y="{by - 5:.1f}" text-anchor="middle" class="val">{txt}</text>')
            cx = px + (gi + 0.5) * gw
            lines.append(f'  <text x="{cx:.1f}" y="{top + ph + 20}" text-anchor="middle" class="label">{escape(glabel)}</text>')

    lines.append(f'  <rect x="45" y="{h - 40}" width="12" height="12" rx="2" fill="#2563eb"/>')
    lines.append(f'  <text x="63" y="{h - 30}" class="legend">Incremental (Proposed)</text>')
    lines.append(f'  <rect x="235" y="{h - 40}" width="12" height="12" rx="2" fill="#7c3aed"/>')
    lines.append(f'  <text x="253" y="{h - 30}" class="legend">Full-History (Baseline)</text>')
    lines.append(f'  <text x="455" y="{h - 30}" class="note">Unsupported lock additions on Qwen3-8B: 2 (Inc.) vs 20 (Full-History).</text>')
    lines.append("</svg>")
    out = FIGURES / "fig5_cross_model.svg"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def write_qwen3_tables(qruns: dict[str, dict[str, Any]], qcmp: dict[str, Any], druns: dict[str, dict[str, Any]]) -> Path:
    rows = [
        ("Incremental (Rollout)", qruns["inc"]),
        ("Incremental (Teacher-Forced)", qruns["tf"]),
        ("Full-History (Rollout)", qruns["fh"]),
        ("Incremental w/o Sem. Checks", qruns["nosem"]),
        ("Rules (No-LLM Ref.)", druns["rules"]),
    ]
    md = [
        "# Module A Formal Evaluation Tables — Team Model `Qwen3-8B` (Held-out Eval, 40 Dialogues / 120 Turns)",
        "",
        "- **Model:** `Qwen/Qwen3-8B` (`enable_thinking=False`, `temperature=0.0`, HPC2 GPU)",
        f"- **Frozen Prompt Version:** `{qruns['inc']['prompt_version']}`",
        "- **Cold Latency (dev, 0% cached, A800):** Incremental `4.45 s/turn` vs Full-History `9.94 s/turn` (`2.24x` faster).",
        "",
        "## Table 1: Main Metrics on `qwen3-8b`",
        "",
        "| Method | Run ID | Exact Acc | T0 / T1 / T2 | All-OK | Field F1 | Rev. F1 | Omission | Lock Ret. | Unsup. Lock Add | Retries |",
        "|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for label, d in rows:
        t = d["exact_by_turn"]
        t_str = f"{t['0']:.3f} / {t['1']:.3f} / {t['2']:.3f}"
        md.append(
            f"| {label} | `{d['run_id']}` | **{d['exact_state_accuracy']:.4f}** | {t_str} | "
            f"{d['dialogues_all_correct']:.4f} | {d['field']['f1']:.4f} | {d['field_revisions']['f1']:.4f} | "
            f"{d['omission_rate']:.4f} | {d['lock_retention']:.4f} | "
            f"{d['unsupported_lock_additions']} | {d['cost']['retried_turns']} |"
        )
    md += [
        "",
        "## Table 2: Paired Bootstrap Comparisons on `qwen3-8b` (40 Base Dialogues, 2,000 Resamples)",
        "",
        "| Comparison | Exact Acc Diff | 95% CI | Disagreed Turns (A only / B only) | State Match Diff | 95% CI |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for label, key in [
        ("Incremental vs Full-History", "incremental_vs_full_history"),
        ("Incremental vs w/o Semantic Checks", "incremental_vs_nosem"),
        ("Incremental Rollout vs Teacher-Forced", "rollout_vs_teacher_forced"),
    ]:
        e, s = qcmp[key]["exact"], qcmp[key]["state_match"]
        md.append(
            f"| {label} | {e['diff']:+.4f} | [{e['ci95'][0]:+.4f}, {e['ci95'][1]:+.4f}] | "
            f"{e['a_only_correct']} / {e['b_only_correct']} | "
            f"{s['diff']:+.4f} | [{s['ci95'][0]:+.4f}, {s['ci95'][1]:+.4f}] |"
        )
    md += [
        "",
        "## Table 3: Cross-Model Summary (`qwen3-8b` vs `deepseek-flash`)",
        "",
        "| Model | Method | Exact Acc | T2 Acc | All-OK | Rev. F1 | Unsup. Lock Add | Retries |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
        f"| `qwen3-8b` (team 8B) | Incremental | **{qruns['inc']['exact_state_accuracy']:.4f}** | **{qruns['inc']['exact_by_turn']['2']:.4f}** | **{qruns['inc']['dialogues_all_correct']:.4f}** | **{qruns['inc']['field_revisions']['f1']:.4f}** | **{qruns['inc']['unsupported_lock_additions']}** | **{qruns['inc']['cost']['retried_turns']}** |",
        f"| `qwen3-8b` (team 8B) | Full-History | {qruns['fh']['exact_state_accuracy']:.4f} | {qruns['fh']['exact_by_turn']['2']:.4f} | {qruns['fh']['dialogues_all_correct']:.4f} | {qruns['fh']['field_revisions']['f1']:.4f} | {qruns['fh']['unsupported_lock_additions']} | {qruns['fh']['cost']['retried_turns']} |",
        f"| `deepseek-flash` (API) | Incremental | **{druns['inc']['exact_state_accuracy']:.4f}** | **{druns['inc']['exact_by_turn']['2']:.4f}** | **{druns['inc']['dialogues_all_correct']:.4f}** | **{druns['inc']['field_revisions']['f1']:.4f}** | **{druns['inc']['unsupported_lock_additions']}** | **{druns['inc']['cost']['retried_turns']}** |",
        f"| `deepseek-flash` (API) | Full-History | {druns['fh']['exact_state_accuracy']:.4f} | {druns['fh']['exact_by_turn']['2']:.4f} | {druns['fh']['dialogues_all_correct']:.4f} | {druns['fh']['field_revisions']['f1']:.4f} | {druns['fh']['unsupported_lock_additions']} | {druns['fh']['cost']['retried_turns']} |",
        "",
    ]
    out = RESULTS / "20261201-a_tables_qwen3_8b.md"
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
    if (RESULTS / "20261201-a_incremental-qwen3_8b-eval-rollout.json").exists():
        qruns = {
            "inc": _load("a_incremental-qwen3_8b-eval-rollout", "20261201"),
            "tf": _load("a_incremental-qwen3_8b-eval-teacher_forced", "20261201"),
            "fh": _load("a_full_history-qwen3_8b-eval-rollout", "20261201"),
            "nosem": _load("a_incremental_nosem-qwen3_8b-eval-rollout", "20261201"),
        }
        qcmp = _load("a_comparisons-qwen3_8b-eval", "20261201")
        outs += [
            plot_fig4_qwen3_8b(qruns, qcmp),
            plot_fig5_cross_model(runs, qruns),
            write_qwen3_tables(qruns, qcmp, runs),
        ]
    for p in outs:
        print("wrote", p)


if __name__ == "__main__":
    main()
