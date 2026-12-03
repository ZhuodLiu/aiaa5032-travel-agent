"""Generate publication-ready SVG figures for Module B from archived results/*.json."""

from __future__ import annotations

import json
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
FIGURES = RESULTS / "figures"

FONT = "Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"
COLORS = {
    "targeted": "#1d4ed8",  # royal blue
    "broad": "#d97706",     # amber
    "fixed": "#64748b",     # slate gray
    "baseline": "#2563eb",  # blue
    "diverse": "#059669",   # emerald
    "cold": "#dc2626",      # red
    "warm": "#0d9488",      # teal
    "grid": "#e2e8f0",
    "axis": "#334155",
    "text": "#0f172a",
    "muted": "#475569",
    "card": "#f8fafc",
}


def svg_wrap(width: int, height: int, body: list[str]) -> str:
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="{FONT}">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        *body,
        "</svg>",
        "",
    ])


def text(
    x: float,
    y: float,
    content: str,
    *,
    size: int = 12,
    weight: str = "400",
    fill: str = COLORS["text"],
    anchor: str = "start",
) -> str:
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" font-weight="{weight}" '
        f'fill="{fill}" text-anchor="{anchor}">{escape(content)}</text>'
    )


def plot_fig1_budget_curves() -> Path:
    greedy = json.loads((RESULTS / "20261203-b_eval_comparison_greedy_k3.json").read_text())
    z3 = json.loads((RESULTS / "20261203-b_eval_comparison_z3_k3.json").read_text())
    w, h = 980, 430
    body: list[str] = [
        text(w / 2, 32, "Equal Cumulative Added-Record Budget Curves on Held-Out Eval (k = 3)",
             size=16, weight="700", anchor="middle"),
        text(w / 2, 52, "40 static tasks + 20 two-turn revision scenarios; verified success carried forward at each cap",
             size=11, fill=COLORS["muted"], anchor="middle"),
    ]

    # Shared legend
    leg_y = 74
    legend_items = [
        ("R-Targeted (conflict-guided, price-first)", COLORS["targeted"], "", "circle"),
        ("R-Broad (round-robin, rank order)", COLORS["broad"], "6,4", "square"),
        ("R-Fixed (no expansion)", COLORS["fixed"], "2,3", "triangle"),
    ]
    lx = 105
    for label, color, dash, marker in legend_items:
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        body.append(f'<line x1="{lx}" y1="{leg_y}" x2="{lx + 26}" y2="{leg_y}" '
                    f'stroke="{color}" stroke-width="2.6"{dash_attr}/>')
        if marker == "circle":
            body.append(f'<circle cx="{lx + 13}" cy="{leg_y}" r="4" fill="{color}"/>')
        elif marker == "square":
            body.append(f'<rect x="{lx + 9.5}" y="{leg_y - 3.5}" width="7" height="7" fill="{color}"/>')
        else:
            body.append(f'<polygon points="{lx + 13},{leg_y - 4.5} {lx + 17.5},{leg_y + 4} '
                        f'{lx + 8.5},{leg_y + 4}" fill="{color}"/>')
        body.append(text(lx + 33, leg_y + 4, label, size=11, weight="600", fill=COLORS["text"]))
        lx += 295 if "Targeted" in label else 255

    g_turns = greedy["strategies"]["targeted"]["n_tasks"] + greedy["strategies"]["targeted"]["revision_turns"]
    z_turns = z3["strategies"]["targeted"]["n_tasks"] + z3["strategies"]["targeted"]["revision_turns"]
    panels = [
        (f"A. Greedy Planner ({g_turns} shared turns)", greedy, 70, 445),
        (f"B. Integrated B + C Z3 Planner ({z_turns} shared turns)", z3, 555, 930),
    ]
    y_top, y_bot = 115, 355
    y_min, y_max = 55.0, 96.0

    def sx(cap: int, x0: float, x1: float) -> float:
        return x0 + (cap / 30.0) * (x1 - x0)

    def sy(pct: float) -> float:
        return y_bot - ((pct - y_min) / (y_max - y_min)) * (y_bot - y_top)

    for title, data, x0, x1 in panels:
        body.append(text((x0 + x1) / 2, 102, title, size=13, weight="700", anchor="middle"))
        # Grid & y ticks
        for tick in (55, 65, 75, 85, 95):
            yy = sy(tick)
            body.append(f'<line x1="{x0}" y1="{yy:.1f}" x2="{x1}" y2="{yy:.1f}" stroke="{COLORS["grid"]}" stroke-width="1"/>')
            body.append(text(x0 - 8, yy + 4, f"{tick}%", size=10, fill=COLORS["muted"], anchor="end"))
        # X ticks
        for cap in (0, 5, 10, 15, 20, 25, 30):
            xx = sx(cap, x0, x1)
            body.append(f'<line x1="{xx:.1f}" y1="{y_top}" x2="{xx:.1f}" y2="{y_bot}" stroke="{COLORS["grid"]}" stroke-width="1"/>')
            body.append(text(xx, y_bot + 18, str(cap), size=10, fill=COLORS["muted"], anchor="middle"))
        # Axes
        body.append(f'<line x1="{x0}" y1="{y_bot}" x2="{x1}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')
        body.append(f'<line x1="{x0}" y1="{y_top}" x2="{x0}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')
        body.append(text((x0 + x1) / 2, y_bot + 38, "Cumulative Added Records Cap per Turn",
                         size=11, weight="600", fill=COLORS["muted"], anchor="middle"))
        if x0 < 200:
            body.append(
                f'<text x="{x0 - 46}" y="{(y_top + y_bot) / 2:.1f}" font-size="11" font-weight="600" '
                f'fill="{COLORS["muted"]}" text-anchor="middle" '
                f'transform="rotate(-90 {x0 - 46} {(y_top + y_bot) / 2:.1f})">Verified Pass Rate (%)</text>',
            )

        # Highlight vertical band at cap=10
        x10 = sx(10, x0, x1)
        body.append(f'<line x1="{x10:.1f}" y1="{y_top}" x2="{x10:.1f}" y2="{y_bot}" '
                    f'stroke="#93c5fd" stroke-width="1.5" stroke-dasharray="4,3"/>')

        for strat, dash, marker in (("fixed", "2,3", "triangle"), ("broad", "6,4", "square"), ("targeted", "", "circle")):
            pts = data["budget_curves"][strat]["all_turns"]
            color = COLORS[strat]
            coords = [(sx(pt["max_new_records"], x0, x1), sy(pt["pass_rate"] * 100.0)) for pt in pts]
            poly = " ".join(f"{cx:.1f},{cy:.1f}" for cx, cy in coords)
            dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
            body.append(f'<polyline fill="none" stroke="{color}" stroke-width="2.6"{dash_attr} points="{poly}"/>')
            for cx, cy in coords:
                if marker == "circle":
                    body.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="4.2" fill="{color}" stroke="#fff" stroke-width="1.2"/>')
                elif marker == "square":
                    body.append(f'<rect x="{cx - 3.6:.1f}" y="{cy - 3.6:.1f}" width="7.2" height="7.2" fill="{color}" stroke="#fff" stroke-width="1.0"/>')
                else:
                    body.append(f'<polygon points="{cx:.1f},{cy - 4.5:.1f} {cx + 4.2:.1f},{cy + 3.8:.1f} '
                                f'{cx - 4.2:.1f},{cy + 3.8:.1f}" fill="{color}"/>')

        # Callout at cap=10
        t10 = next(pt for pt in data["budget_curves"]["targeted"]["all_turns"] if pt["max_new_records"] == 10)
        b10 = next(pt for pt in data["budget_curves"]["broad"]["all_turns"] if pt["max_new_records"] == 10)
        lead_pp = (t10["pass_rate"] - b10["pass_rate"]) * 100.0
        lead_turns = t10["passed"] - b10["passed"]
        bx, by = x1 - 242, y_bot - 47
        body.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="236" height="40" rx="6" '
                    f'fill="#eff6ff" stroke="#93c5fd" stroke-width="1"/>')
        body.append(text(bx + 8, by + 16, "At <= 10 added records:", size=10, weight="700", fill=COLORS["targeted"]))
        body.append(text(bx + 8, by + 31,
                         f"Targeted {t10['pass_rate']*100:.1f}% vs Broad {b10['pass_rate']*100:.1f}% (+{lead_pp:.1f} pp, +{lead_turns})",
                         size=9.5, weight="600", fill=COLORS["text"]))

    out = FIGURES / "fig1_b_budget_curves.svg"
    out.write_text(svg_wrap(w, h, body), encoding="utf-8")
    return out


def plot_fig2_strategy_cost_and_recovery() -> Path:
    greedy = json.loads((RESULTS / "20261203-b_eval_comparison_greedy_k3.json").read_text())
    z3 = json.loads((RESULTS / "20261203-b_eval_comparison_z3_k3.json").read_text())
    w, h = 980, 430
    body: list[str] = [
        text(w / 2, 32, "Held-Out Eval (k = 3): Verified Pass Rate vs. Expansion Cost",
             size=16, weight="700", anchor="middle"),
        text(w / 2, 52, "R-Targeted achieves highest pass rate while cutting logical pages and added records by 34%–39% (95% CI < 0)",
             size=11, fill=COLORS["muted"], anchor="middle"),
    ]

    # Left panel: Total Verified Pass Rate (%) for Greedy & Z3
    lx0, lx1, y_top, y_bot = 70, 445, 110, 345
    body.append(text((lx0 + lx1) / 2, 92, "A. Total Verified Pass Rate (%)", size=13, weight="700", anchor="middle"))
    for tick in (0, 20, 40, 60, 80, 100):
        yy = y_bot - (tick / 100.0) * (y_bot - y_top)
        body.append(f'<line x1="{lx0}" y1="{yy:.1f}" x2="{lx1}" y2="{yy:.1f}" stroke="{COLORS["grid"]}" stroke-width="1"/>')
        body.append(text(lx0 - 8, yy + 4, f"{tick}%", size=10, fill=COLORS["muted"], anchor="end"))
    body.append(f'<line x1="{lx0}" y1="{y_bot}" x2="{lx1}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')
    body.append(f'<line x1="{lx0}" y1="{y_top}" x2="{lx0}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')

    g_turns = greedy["strategies"]["targeted"]["n_tasks"] + greedy["strategies"]["targeted"]["revision_turns"]
    z_turns = z3["strategies"]["targeted"]["n_tasks"] + z3["strategies"]["targeted"]["revision_turns"]
    groups = [(f"Greedy ({g_turns} turns)", greedy, 155), (f"B+C Z3 ({z_turns} turns)", z3, 345)]
    bar_w = 38
    for glabel, data, gx in groups:
        body.append(text(gx, y_bot + 20, glabel, size=11, weight="600", anchor="middle"))
        for idx, strat in enumerate(("fixed", "targeted", "broad")):
            st = data["strategies"][strat]
            tot = st["n_tasks"] + st["revision_turns"]
            val = (st["valid_initial"] + st["valid_revisions"]) / tot * 100.0
            bx = gx + (idx - 1) * (bar_w + 8) - bar_w / 2
            bh = (val / 100.0) * (y_bot - y_top)
            by = y_bot - bh
            body.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w}" height="{bh:.1f}" rx="3" fill="{COLORS[strat]}"/>')
            body.append(text(bx + bar_w / 2, by - 5, f"{val:.1f}%", size=10, weight="700",
                             fill=COLORS[strat], anchor="middle"))

    # Legend under left panel
    for i, (label, key) in enumerate((("R-Fixed", "fixed"), ("R-Targeted", "targeted"), ("R-Broad", "broad"))):
        x = 120 + i * 105
        body.append(f'<rect x="{x}" y="382" width="12" height="12" rx="2" fill="{COLORS[key]}"/>')
        body.append(text(x + 17, 392, label, size=11, weight="600"))

    # Right panel: Expansion Cost (Query Pages & Added Records normalized / side by side)
    rx0, rx1 = 550, 930
    body.append(text((rx0 + rx1) / 2, 92, "B. Expansion Cost (R-Targeted vs. R-Broad)", size=13, weight="700", anchor="middle"))
    max_rec = 500.0
    for tick in (0, 100, 200, 300, 400, 500):
        yy = y_bot - (tick / max_rec) * (y_bot - y_top)
        body.append(f'<line x1="{rx0}" y1="{yy:.1f}" x2="{rx1}" y2="{yy:.1f}" stroke="{COLORS["grid"]}" stroke-width="1"/>')
        body.append(text(rx0 - 8, yy + 4, str(tick), size=10, fill=COLORS["muted"], anchor="end"))
    body.append(f'<line x1="{rx0}" y1="{y_bot}" x2="{rx1}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')
    body.append(f'<line x1="{rx0}" y1="{y_top}" x2="{rx0}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')
    body.append(
        f'<text x="{rx0 - 44}" y="{(y_top + y_bot) / 2:.1f}" font-size="11" font-weight="600" '
        f'fill="{COLORS["muted"]}" text-anchor="middle" '
        f'transform="rotate(-90 {rx0 - 44} {(y_top + y_bot) / 2:.1f})">Total Count (Pages / Records)</text>',
    )

    cost_groups = [
        ("Greedy\nPages", greedy["strategies"]["targeted"]["query_pages"], greedy["strategies"]["broad"]["query_pages"], 605),
        ("Greedy\nRecords", greedy["strategies"]["targeted"]["new_records"], greedy["strategies"]["broad"]["new_records"], 700),
        ("Z3\nPages", z3["strategies"]["targeted"]["query_pages"], z3["strategies"]["broad"]["query_pages"], 795),
        ("Z3\nRecords", z3["strategies"]["targeted"]["new_records"], z3["strategies"]["broad"]["new_records"], 890),
    ]
    cw = 28
    for label, vt, vb, cx in cost_groups:
        l1, l2 = label.split("\n")
        body.append(text(cx, y_bot + 16, l1, size=10, weight="700", anchor="middle"))
        body.append(text(cx, y_bot + 29, l2, size=10, fill=COLORS["muted"], anchor="middle"))
        for idx, (val, key) in enumerate(((vt, "targeted"), (vb, "broad"))):
            bx = cx - cw - 2 if idx == 0 else cx + 2
            bh = (val / max_rec) * (y_bot - y_top)
            by = y_bot - bh
            body.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{cw}" height="{bh:.1f}" rx="3" fill="{COLORS[key]}"/>')
            body.append(text(bx + cw / 2, by - 5, str(val), size=9.5, weight="700", fill=COLORS[key], anchor="middle"))
        pct = (vt - vb) / vb * 100.0
        top_y = y_bot - (max(vt, vb) / max_rec) * (y_bot - y_top) - 20
        body.append(text(cx, top_y, f"{pct:.1f}%", size=9.5, weight="700", fill="#059669", anchor="middle"))

    g_ci = greedy["paired_comparisons"]["targeted_vs_broad"]["new_records_joint_valid"]
    z_ci = z3["paired_comparisons"]["targeted_vs_broad"]["new_records_joint_valid"]
    body.append(text((rx0 + rx1) / 2, 394,
                     f"Jointly valid diff CI (Targeted - Broad): Greedy [{g_ci['ci95_low']:.2f}, {g_ci['ci95_high']:.2f}] "
                     f"| Z3 [{z_ci['ci95_low']:.2f}, {z_ci['ci95_high']:.2f}] recs",
                     size=10, weight="600", fill=COLORS["muted"], anchor="middle"))

    out = FIGURES / "fig2_b_strategy_cost_and_recovery.svg"
    out.write_text(svg_wrap(w, h, body), encoding="utf-8")
    return out


def plot_fig3_ranking_and_cache() -> Path:
    rank = json.loads((RESULTS / "20261203-b_eval_ranking_ablation.json").read_text())
    w, h = 980, 420
    body: list[str] = [
        text(w / 2, 32, "Initial Ranking Ablation & Versioned Cache Latency on Held-Out Eval (40 Tasks)",
             size=16, weight="700", anchor="middle"),
        text(w / 2, 52, "Diverse @ k=10 matches Baseline @ k=20 with 39.6% fewer candidates; warm cache cuts latency 6.7x (0 SQL)",
             size=11, fill=COLORS["muted"], anchor="middle"),
    ]

    # Left panel: Ranking ablation pass count & candidates
    lx0, lx1, y_top, y_bot = 70, 445, 110, 340
    body.append(text((lx0 + lx1) / 2, 92, "A. Verified Passes (/40) & Delivered Candidates",
                     size=13, weight="700", anchor="middle"))
    y_min, y_max = 35.0, 40.5
    for tick in (35, 36, 37, 38, 39, 40):
        yy = y_bot - ((tick - y_min) / (y_max - y_min)) * (y_bot - y_top)
        body.append(f'<line x1="{lx0}" y1="{yy:.1f}" x2="{lx1}" y2="{yy:.1f}" stroke="{COLORS["grid"]}" stroke-width="1"/>')
        body.append(text(lx0 - 8, yy + 4, f"{tick}/40", size=10, fill=COLORS["muted"], anchor="end"))
    body.append(f'<line x1="{lx0}" y1="{y_bot}" x2="{lx1}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')
    body.append(f'<line x1="{lx0}" y1="{y_top}" x2="{lx0}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')

    bw = 36
    for idx, k in enumerate((10, 20, 40)):
        cx = 135 + idx * 120
        base = rank["groups"][f"b_ranking_baseline_k{k}"]
        div = rank["groups"][f"b_ranking_diverse_k{k}"]
        body.append(text(cx, y_bot + 18, f"k = {k}", size=11, weight="700", anchor="middle"))
        body.append(text(cx, y_bot + 32, f"({base['candidates']:,} cands)", size=9.5, fill=COLORS["muted"], anchor="middle"))
        for j, (grp, key) in enumerate(((base, "baseline"), (div, "diverse"))):
            val = grp["official_passes"]
            bx = cx - bw - 3 if j == 0 else cx + 3
            bh = ((val - y_min) / (y_max - y_min)) * (y_bot - y_top)
            by = y_bot - bh
            body.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bw}" height="{bh:.1f}" rx="3" fill="{COLORS[key]}"/>')
            body.append(text(bx + bw / 2, by - 5, f"{val}", size=10.5, weight="700", fill=COLORS[key], anchor="middle"))

    for i, (label, key) in enumerate((("Baseline (retrieval_mvp)", "baseline"), ("Diverse (retrieval_diverse)", "diverse"))):
        x = 95 + i * 185
        body.append(f'<rect x="{x}" y="388" width="12" height="12" rx="2" fill="{COLORS[key]}"/>')
        body.append(text(x + 17, 398, label, size=10.5, weight="600"))

    # Right panel: Cold vs Warm Cache Latency (ms) at k=10
    rx0, rx1 = 555, 930
    body.append(text((rx0 + rx1) / 2, 92, "B. Retrieval Latency: Cold vs. Warm Cache (k = 10)",
                     size=13, weight="700", anchor="middle"))
    max_ms = 0.48
    for tick in (0.0, 0.1, 0.2, 0.3, 0.4):
        yy = y_bot - (tick / max_ms) * (y_bot - y_top)
        body.append(f'<line x1="{rx0}" y1="{yy:.1f}" x2="{rx1}" y2="{yy:.1f}" stroke="{COLORS["grid"]}" stroke-width="1"/>')
        body.append(text(rx0 - 8, yy + 4, f"{tick:.1f} ms", size=10, fill=COLORS["muted"], anchor="end"))
    body.append(f'<line x1="{rx0}" y1="{y_bot}" x2="{rx1}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')
    body.append(f'<line x1="{rx0}" y1="{y_top}" x2="{rx0}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')

    b10 = rank["groups"]["b_ranking_baseline_k10"]["latency_ms"]
    d10 = rank["groups"]["b_ranking_diverse_k10"]["latency_ms"]
    lat_groups = [
        ("Baseline\np50", b10["retrieve_cold"]["median_ms"], b10["retrieve_warm"]["median_ms"], 610),
        ("Baseline\np95", b10["retrieve_cold"]["p95_ms"], b10["retrieve_warm"]["p95_ms"], 705),
        ("Diverse\np50", d10["retrieve_cold"]["median_ms"], d10["retrieve_warm"]["median_ms"], 800),
        ("Diverse\np95", d10["retrieve_cold"]["p95_ms"], d10["retrieve_warm"]["p95_ms"], 890),
    ]
    lw = 26
    for label, v_cold, v_warm, cx in lat_groups:
        l1, l2 = label.split("\n")
        body.append(text(cx, y_bot + 16, l1, size=10, weight="700", anchor="middle"))
        body.append(text(cx, y_bot + 29, l2, size=10, fill=COLORS["muted"], anchor="middle"))
        for j, (val, key) in enumerate(((v_cold, "cold"), (v_warm, "warm"))):
            bx = cx - lw - 2 if j == 0 else cx + 2
            bh = (val / max_ms) * (y_bot - y_top)
            by = y_bot - bh
            body.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{lw}" height="{bh:.1f}" rx="3" fill="{COLORS[key]}"/>')
            body.append(text(bx + lw / 2, by - 5, f"{val:.3f}", size=9, weight="700", fill=COLORS[key], anchor="middle"))

    for i, (label, key) in enumerate((("Cold Cache (200 misses, 192 SQL)", "cold"), ("Warm Cache (200 hits, 0 SQL)", "warm"))):
        x = 560 + i * 205
        body.append(f'<rect x="{x}" y="388" width="12" height="12" rx="2" fill="{COLORS[key]}"/>')
        body.append(text(x + 17, 398, label, size=10.5, weight="600"))

    out = FIGURES / "fig3_b_ranking_and_cache.svg"
    out.write_text(svg_wrap(w, h, body), encoding="utf-8")
    return out


def plot_fig4_sys_controlled_ablation() -> Path:
    cfgs = [
        ("Fixed\nWorkflow", "20261203-sys_eval_fixed_workflow.json", "#64748b"),
        ("B2\n(No Min-Chg)", "20261203-sys_eval_b2.json", "#d97706"),
        ("Global-\nStable", "20261203-sys_eval_global_stable.json", "#0d9488"),
        ("Full\n(Local-First)", "20261203-sys_eval_full.json", "#1d4ed8"),
    ]
    loaded = [(label, json.loads((RESULTS / fname).read_text()), color) for label, fname, color in cfgs]
    w, h = 980, 420
    body: list[str] = [
        text(w / 2, 32, "Integrated B + C + D Controlled System Evaluation on Held-Out Eval (40 Tasks + 40 Revisions)",
             size=15, weight="700", anchor="middle"),
        text(w / 2, 52, "Full matches Global-Stable (100% initial, 77.5% revision) with -75.5% fewer changes than B2 and 26% lower latency",
             size=11, fill=COLORS["muted"], anchor="middle"),
    ]

    y_top, y_bot = 110, 340

    # Panel A: Initial & Revision Pass Rate (%)
    ax0, ax1 = 65, 360
    body.append(text((ax0 + ax1) / 2, 92, "A. Initial vs. Revision Pass (%)", size=12.5, weight="700", anchor="middle"))
    for tick in (0, 25, 50, 75, 100):
        yy = y_bot - (tick / 100.0) * (y_bot - y_top)
        body.append(f'<line x1="{ax0}" y1="{yy:.1f}" x2="{ax1}" y2="{yy:.1f}" stroke="{COLORS["grid"]}" stroke-width="1"/>')
        body.append(text(ax0 - 6, yy + 4, f"{tick}%", size=9.5, fill=COLORS["muted"], anchor="end"))
    body.append(f'<line x1="{ax0}" y1="{y_bot}" x2="{ax1}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')
    body.append(f'<line x1="{ax0}" y1="{y_top}" x2="{ax0}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')
    bw = 22
    for idx, (label, d, color) in enumerate(loaded):
        cx = 104 + idx * 72
        l1, l2 = label.split("\n")
        body.append(text(cx, y_bot + 16, l1, size=9.5, weight="700", anchor="middle"))
        body.append(text(cx, y_bot + 29, l2, size=8.5, fill=COLORS["muted"], anchor="middle"))
        for j, (val, alpha) in enumerate(((d["turn0_valid"] * 100.0, "0.45"), (d["revision_valid"] * 100.0, "1.0"))):
            bx = cx - bw - 1.5 if j == 0 else cx + 1.5
            bh = (val / 100.0) * (y_bot - y_top)
            by = y_bot - bh
            body.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bw}" height="{bh:.1f}" rx="2.5" '
                        f'fill="{color}" fill-opacity="{alpha}"/>')
            body.append(text(bx + bw / 2, by - 4, f"{val:.0f}" if val in (100.0,) else f"{val:.1f}",
                             size=8.5, weight="700", fill=color, anchor="middle"))
    body.append(text((ax0 + ax1) / 2, 394, "Light bar = Turn-0 Initial | Solid bar = Revision",
                     size=9.5, fill=COLORS["muted"], anchor="middle"))

    # Panel B: Mean Changed Slots on Revisions (lower is more stable)
    bx0, bx1 = 425, 650
    body.append(text((bx0 + bx1) / 2, 92, "B. Changed Slots / Rev (↓)", size=12.5, weight="700", anchor="middle"))
    max_s = 3.6
    for tick in (0.0, 1.0, 2.0, 3.0):
        yy = y_bot - (tick / max_s) * (y_bot - y_top)
        body.append(f'<line x1="{bx0}" y1="{yy:.1f}" x2="{bx1}" y2="{yy:.1f}" stroke="{COLORS["grid"]}" stroke-width="1"/>')
        body.append(text(bx0 - 6, yy + 4, f"{tick:.1f}", size=9.5, fill=COLORS["muted"], anchor="end"))
    body.append(f'<line x1="{bx0}" y1="{y_bot}" x2="{bx1}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')
    body.append(f'<line x1="{bx0}" y1="{y_top}" x2="{bx0}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')
    for idx, (label, d, color) in enumerate(loaded):
        cx = 456 + idx * 54
        l1, l2 = label.split("\n")
        body.append(text(cx, y_bot + 16, l1, size=9, weight="700", anchor="middle"))
        body.append(text(cx, y_bot + 29, l2, size=8, fill=COLORS["muted"], anchor="middle"))
        val = float(d["revision_changed_slots_mean"])
        bh = (val / max_s) * (y_bot - y_top)
        by = y_bot - bh
        body.append(f'<rect x="{cx - 16:.1f}" y="{by:.1f}" width="32" height="{bh:.1f}" rx="3" fill="{color}"/>')
        body.append(text(cx, by - 5, f"{val:.2f}", size=9.5, weight="700", fill=color, anchor="middle"))
    body.append(text((bx0 + bx1) / 2, 394, "-75.5% disruption vs. B2", size=9.5, weight="600",
                     fill="#059669", anchor="middle"))

    # Panel C: Mean Elapsed Time per Turn (s)
    cx0, cx1 = 715, 940
    body.append(text((cx0 + cx1) / 2, 92, "C. Mean Turn Latency (s, ↓)", size=12.5, weight="700", anchor="middle"))
    max_t = 0.65
    for tick in (0.0, 0.2, 0.4, 0.6):
        yy = y_bot - (tick / max_t) * (y_bot - y_top)
        body.append(f'<line x1="{cx0}" y1="{yy:.1f}" x2="{cx1}" y2="{yy:.1f}" stroke="{COLORS["grid"]}" stroke-width="1"/>')
        body.append(text(cx0 - 6, yy + 4, f"{tick:.1f}s", size=9.5, fill=COLORS["muted"], anchor="end"))
    body.append(f'<line x1="{cx0}" y1="{y_bot}" x2="{cx1}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')
    body.append(f'<line x1="{cx0}" y1="{y_top}" x2="{cx0}" y2="{y_bot}" stroke="{COLORS["axis"]}" stroke-width="1.4"/>')
    for idx, (label, d, color) in enumerate(loaded):
        cx = 746 + idx * 54
        l1, l2 = label.split("\n")
        body.append(text(cx, y_bot + 16, l1, size=9, weight="700", anchor="middle"))
        body.append(text(cx, y_bot + 29, l2, size=8, fill=COLORS["muted"], anchor="middle"))
        val = float(d["elapsed_s_mean"])
        bh = (val / max_t) * (y_bot - y_top)
        by = y_bot - bh
        body.append(f'<rect x="{cx - 16:.1f}" y="{by:.1f}" width="32" height="{bh:.1f}" rx="3" fill="{color}"/>')
        body.append(text(cx, by - 5, f"{val:.3f}s", size=9, weight="700", fill=color, anchor="middle"))
    body.append(text((cx0 + cx1) / 2, 394, "Full is 26.0% faster than Global-Stable", size=9.5, weight="600",
                     fill="#059669", anchor="middle"))

    out = FIGURES / "fig4_sys_controlled_ablation.svg"
    out.write_text(svg_wrap(w, h, body), encoding="utf-8")
    return out


def main() -> None:
    FIGURES.mkdir(parents=True, exist_ok=True)
    for fn in (
        plot_fig1_budget_curves,
        plot_fig2_strategy_cost_and_recovery,
        plot_fig3_ranking_and_cache,
        plot_fig4_sys_controlled_ablation,
    ):
        path = fn()
        print("Wrote", path)


if __name__ == "__main__":
    main()
