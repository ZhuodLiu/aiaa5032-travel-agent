"""Interactive Demo & Trace Replay UI for the Verifiable Travel Planning Agent.

Presentation-only layer over the shared harness and hash-chained traces:
  - Live mode: run any dev task with real A/B/C/D modules, quick presets,
    structured revision buttons, or free natural-language input.
  - Replay mode: step through recorded traces (runs/traces/**/*.jsonl) with
    human-readable step cards and pool-coverage diagnostics.

    .venv/bin/streamlit run ui/app.py
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import streamlit as st

from common.config import CONFIG_DIR, load_config
from common.db import DEFAULT_DB, TravelDB
from common.trace import read_trace, verify_chain
from contracts.schemas import CandidateSet, Plan, RequestSpec, TurnResult

ROOT = Path(__file__).resolve().parents[1]
TRACES = ROOT / "runs" / "traces"

REVISIONS: dict[str, tuple[str, list[dict[str, Any]]]] = {
    "💰 Cut budget 20%, keep hotel": (
        "Please cut the budget by 20%, but keep the hotel.",
        [{"op": "scale_budget", "factor": 0.8}, {"op": "lock", "field": "accommodation"}],
    ),
    "🍽️ Replace Day 2 lunch": (
        "I don't like the lunch on day 2, please replace it.",
        [{"op": "exclude", "slot": "day2.lunch"}],
    ),
    "✂️ Cut budget 50% (stress test)": (
        "Cut the budget by 50%.",
        [{"op": "scale_budget", "factor": 0.5}],
    ),
    "❓ Ambiguous request (clarify)": (
        "Make it a bit cheaper.",
        [{"op": "ambiguous", "question": "How much cheaper should the trip be?"}],
    ),
}

DEMO_TRACE_LABELS: dict[str, str] = {
    "demo_module_b/01_atlanta_targeted_recovery.jsonl": "⭐ Demo 1a: Atlanta Lunch Replace — R-Targeted (2 pages recovered)",
    "demo_module_b/02_atlanta_broad_baseline.jsonl": "Demo 1b: Atlanta Lunch Replace — R-Broad Baseline (4 pages)",
    "demo_module_b/03_sandiego_z3_fixed_unproved.jsonl": "Demo 2a: San Diego Locked Hotel — R-Fixed + Z3 (Unexhausted)",
    "demo_module_b/04_sandiego_z3_targeted_proven_infeasible.jsonl": "⭐ Demo 2b: San Diego Locked Hotel — R-Targeted + Z3 (Proven Infeasible!)",
    "demo_module_b/05_unsat02_empty_pool_exhausted.jsonl": "Demo 3: Unsat-02 Empty Accommodation Pool (Exhausted, Zero Relaxation)",
}

ICON = {"pass": "✅", "fail": "❌", "unknown": "❔"}
STEP_LABELS = {
    "parse": "A · Parse",
    "retrieve": "B · Retrieve",
    "expand": "B · Expand",
    "solve": "C · Solve/Repair",
    "validate": "D · Validate",
    "decide": "D · Decide",
    "finish": "Finish",
}

st.set_page_config(
    page_title="Verifiable Travel Planning Agent",
    page_icon="✈️",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .block-container { padding-top: 1.4rem; padding-bottom: 1.6rem; }
    .hero-box {
        background: linear-gradient(135deg, #0f172a 0%, #1e3a8a 100%);
        color: #f8fafc;
        padding: 1.05rem 1.35rem;
        border-radius: 12px;
        margin-bottom: 0.9rem;
    }
    .hero-box h1 { margin: 0; font-size: 1.45rem; font-weight: 700; color: #ffffff; }
    .hero-box p { margin: 0.3rem 0 0 0; font-size: 0.9rem; color: #cbd5e1; }
    .mod-pill {
        background: #f8fafc;
        border: 1px solid #e2e8f0;
        border-left: 4px solid #1d4ed8;
        border-radius: 8px;
        padding: 0.45rem 0.7rem;
        font-size: 0.84rem;
    }
    .mod-pill .mod-title { font-weight: 700; color: #1e3a8a; font-size: 0.76rem; text-transform: uppercase; }
    .mod-pill .mod-val { color: #0f172a; font-weight: 600; font-family: ui-monospace, Menlo, monospace; }
    .step-chip {
        display: inline-block;
        background: #eff6ff;
        color: #1e40af;
        border: 1px solid #bfdbfe;
        border-radius: 999px;
        padding: 2px 9px;
        font-size: 0.78rem;
        font-weight: 600;
        margin: 2px 2px;
    }
    .step-chip-active {
        background: #1d4ed8;
        color: #ffffff;
        border-color: #1d4ed8;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


@st.cache_resource
def get_db() -> TravelDB:
    return TravelDB()


@st.cache_data
def dev_tasks() -> list[tuple[str, str, dict[str, Any]]]:
    rows = [json.loads(line) for line in (ROOT / "data" / "travelplanner" / "validation.jsonl").open()]
    dev = json.loads((ROOT / "data" / "splits" / "three_day_dev.json").read_text())
    return [(t["task_id"], t["level"], rows[t["index"]]) for t in dev]


def label(db: TravelDB, entity_id: str | None) -> str:
    if not entity_id:
        return "—"
    row = db.get(entity_id)
    if row and "name" in row:
        cost = row.get("avg_cost") if "avg_cost" in row else row.get("price")
        if cost is not None:
            return f"{row['name']} (${int(cost)})"
        return str(row["name"])
    return entity_id


def plan_table(db: TravelDB, plan: Plan, changed: list[str], locked_slots: set[str]) -> list[dict[str, str]]:
    def mark(slot: str, text: str) -> str:
        prefix = ""
        if slot in locked_slots:
            prefix += "🔒 "
        if slot in changed:
            prefix += "🟡 "
        return f"{prefix}{text}"

    out = []
    for d in plan.days:
        t = d.transportation
        tr = "—" if t is None else f"{t.mode} {t.flight_id or ''}".strip()
        out.append({
            "Day": f"Day {d.day}",
            "City / Route": d.current_city,
            "Transport": mark(f"day{d.day}.transportation", tr),
            "Breakfast": mark(f"day{d.day}.breakfast", label(db, d.breakfast)),
            "Lunch": mark(f"day{d.day}.lunch", label(db, d.lunch)),
            "Dinner": mark(f"day{d.day}.dinner", label(db, d.dinner)),
            "Attractions": mark(f"day{d.day}.attractions", ", ".join(label(db, a) for a in d.attractions) or "—"),
            "Accommodation": mark(f"day{d.day}.accommodation", label(db, d.accommodation)),
        })
    return out


def render_module_ribbon(cfg_name: str) -> dict[str, Any]:
    cfg = load_config(cfg_name)
    mods = cfg["modules"]
    k = cfg.get("params", {}).get("retriever", {}).get("k", 20)
    cols = st.columns(4)
    cards = [
        ("Module A · Constraints", mods["constraint_manager"]),
        ("Module B · Retrieval", f"{mods['retriever']} (k={k})"),
        ("Module C · Planner", mods["planner"]),
        ("Module D · Verify & Loop", f"{mods['validator']} / {mods['policy']}"),
    ]
    for col, (title, val) in zip(cols, cards, strict=True):
        col.markdown(
            f'<div class="mod-pill"><div class="mod-title">{title}</div>'
            f'<div class="mod-val">{val}</div></div>',
            unsafe_allow_html=True,
        )
    return cfg


def render_spec_table(spec: RequestSpec | None) -> None:
    if spec is None:
        st.caption("No constraints yet.")
        return
    st.markdown(
        f"**Trip:** {spec.trip.org} → {spec.trip.dest} · **{spec.trip.days} days** · "
        f"**{spec.trip.people_number} people** · `constraint v{spec.constraint_version}`"
    )
    rows = [
        {
            "ID": c.id,
            "Type": ("🔒 " if c.type == "lock" else "") + c.type,
            "Value": json.dumps(c.value, ensure_ascii=False) if not isinstance(c.value, str) else c.value,
            "Hard": "Yes" if c.hard else "Soft",
            "Status": c.status,
            "Turn": c.turn,
        }
        for c in spec.constraints
    ]
    st.dataframe(rows, hide_index=True, width="stretch")


def render_candidate_pools(candidates: CandidateSet | None) -> None:
    if candidates is None:
        st.caption("No candidate pools retrieved yet.")
        return
    total_deliv = sum(len(p.ids) for p in candidates.pools.values())
    total_elig = sum(p.total_matching for p in candidates.pools.values())
    st.caption(
        f"Candidate Set `v{candidates.candidate_version}` (constraint `v{candidates.constraint_version}`) · "
        f"**{total_deliv} / {total_elig}** eligible records delivered · **{len(candidates.expansions)}** expansion page(s)"
    )
    rows = []
    for key, pool in candidates.pools.items():
        pct = (len(pool.ids) / pool.total_matching * 100.0) if pool.total_matching else 100.0
        rows.append({
            "Pool": key,
            "Delivered": len(pool.ids),
            "Eligible Total": pool.total_matching,
            "Coverage": f"{pct:.0f}%",
            "Status": "✅ Exhausted" if pool.exhausted else "⏳ Open",
            "Hard Filters": ", ".join(pool.filters),
        })
    st.dataframe(rows, hide_index=True, width="stretch")
    if candidates.expansions:
        st.markdown("**Expansion Log (Targeted / Broad Pages):**")
        exp_rows = [
            {
                "Page #": i + 1,
                "Pool": rec.target.pool_key,
                "Order / Hint": json.dumps(rec.target.hint, ensure_ascii=False),
                "Added": len(rec.added_ids),
                "Exhausted After": "✅ Yes" if rec.exhausted else "No",
            }
            for i, rec in enumerate(candidates.expansions)
        ]
        st.dataframe(exp_rows, hide_index=True, width="stretch")


def render_trace_steps(path: str | None, turn: int) -> None:
    if not path or not Path(path).exists():
        return
    events = read_trace(path)
    starts = [i for i, e in enumerate(events) if e["kind"] == "parse"]
    if turn >= len(starts):
        return
    end = starts[turn + 1] if turn + 1 < len(starts) else len(events)
    chips = []
    for e in events[starts[turn] : end]:
        d = e["data"]
        detail = {
            "solve": lambda x: f"L{x['scope']['level']} → {x['status']}",
            "validate": lambda x: x["verdict"],
            "decide": lambda x: x["action"]["action"],
            "expand": lambda x: ", ".join(f"{k}+{len(v)}" for k, v in x["added"].items()) or "+0",
            "retrieve": lambda x: "reused" if x.get("reused") else "fresh",
            "finish": lambda x: x["outcome"],
        }.get(e["kind"], lambda _: "")(d)
        label_txt = STEP_LABELS.get(e["kind"], e["kind"])
        text = f"{label_txt}: {detail}" if detail else label_txt
        chips.append(f'<span class="step-chip">{text}</span>')
    st.markdown(" → ".join(chips), unsafe_allow_html=True)
    intact = verify_chain(path)
    st.caption(f"🔒 Trace `{Path(path).name}` · SHA-256 hash chain: **{'intact' if intact else 'BROKEN'}**")


def render_validation_panel(res: TurnResult) -> None:
    v = res.validation
    if v is not None:
        verdict_icon = ICON.get(v.verdict, "ℹ️")
        st.markdown(f"**Independent Validator (D):** {verdict_icon} `{v.verdict}` · Recomputed Cost **${v.recomputed_cost}**")
        fails = [c for c in v.checks if c.status != "pass"]
        shown_checks = v.checks if st.session_state.get("show_all_checks") else fails
        for c in shown_checks:
            where = f" @ `{c.slot}`" if c.slot else ""
            detail = f" — actual `{c.actual}`, expected `{c.expected}`" if c.status == "fail" else f" {c.message}"
            st.markdown(f"{ICON[c.status]} `{c.check}`{where}{detail}")
        if not fails:
            st.caption(f"✅ All {len(v.checks)} independent raw-DB checks passed.")
    b = res.budget
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Tool Calls", b.tool_calls)
    c2.metric("Repairs", b.repair_rounds)
    c3.metric("Expansions", b.expansions)
    c4.metric("Latency", f"{b.elapsed_s:.2f}s")


def start_live_session(cfg_name: str, task_idx: int, tasks: list[tuple[str, str, dict[str, Any]]], db: TravelDB) -> None:
    from modules.d_harness import Harness

    tid, _, row = tasks[task_idx]
    h = Harness(cfg_name, db=db, trace_dir=TRACES, run_id=f"ui-{time.strftime('%Y%m%d-%H%M%S')}")
    st.session_state.active_cfg = cfg_name
    st.session_state.session = h.session(tid, meta={"task": row})
    st.session_state.results = [st.session_state.session.handle_turn(row["query"])]


def render_replay_step_card(ev: dict[str, Any]) -> None:
    kind, d = ev["kind"], ev["data"]
    if kind == "parse":
        spec = d["spec"]
        trip = spec["trip"]
        st.info(
            f"**Turn {d['turn']} User Input:** {d['user_message']}\n\n"
            f"**Trip:** {trip['org']} → {trip['dest']} ({trip['days']} days, {trip['people_number']} people) · "
            f"`constraint v{spec['constraint_version']}`"
        )
        rows = [
            {"ID": c["id"], "Type": c["type"], "Value": str(c["value"]), "Status": c["status"], "Turn": c["turn"]}
            for c in spec["constraints"]
        ]
        st.dataframe(rows, hide_index=True, width="stretch")
    elif kind == "retrieve":
        cands = d.get("candidates")
        if cands:
            rows = [
                {
                    "Pool": k,
                    "Delivered": len(p["ids"]),
                    "Eligible Total": p["total_matching"],
                    "Exhausted": "✅ Yes" if p["exhausted"] else "⏳ Open",
                    "Filters": ", ".join(p["filters"]),
                }
                for k, p in cands["pools"].items()
            ]
            st.markdown(f"**Candidate Pool Snapshot** (`reused={d.get('reused')}`, `v{cands['candidate_version']}`)")
            st.dataframe(rows, hide_index=True, width="stretch")
        else:
            st.info(f"Reused existing candidate pools (`v{d.get('candidate_version')}`).")
    elif kind == "expand":
        added = d.get("added", {})
        mode_str = "Broad (round-robin)" if d.get("broad") else "Targeted (conflict-guided)"
        st.success(f"**Module B Expansion ({mode_str})** — added: " + ", ".join(f"`{k}` +{len(v)}" for k, v in added.items()))
        if "pages" in d:
            rows = [
                {
                    "Pool": p["target"]["pool_key"],
                    "Order / Hint": json.dumps(p["target"]["hint"], ensure_ascii=False),
                    "Requested k": p["target"]["k"],
                    "Added": len(p["added_ids"]),
                    "Exhausted": "✅ Yes" if p["exhausted"] else "⏳ Open",
                }
                for p in d["pages"]
            ]
            st.dataframe(rows, hide_index=True, width="stretch")
    elif kind == "solve":
        status = d["status"]
        msg = (
            f"**Module C Solver Result:** `{status}` · Scope Level `{d['scope']['level']}` · "
            f"Time `{d.get('solver_time_ms')} ms`"
        )
        if status == "feasible":
            st.success(f"{msg} · Total Cost **${d.get('total_cost')}** · Changed slots: `{d.get('changed_slots')}`")
        else:
            st.warning(f"{msg}\n\n{d.get('message', '')}")
            if d.get("conflict"):
                st.caption(f"Conflict pools sent to D → B: `{d['conflict'].get('pool_keys')}`")
    elif kind == "validate":
        verdict = d["verdict"]
        if verdict == "pass":
            st.success(f"**Module D Independent Validator:** ✅ `pass` · Recomputed Cost **${d.get('recomputed_cost')}**")
        else:
            st.error(f"**Module D Independent Validator:** ❌ `{verdict}` · Problems: `{d.get('problems')}`")
    elif kind == "decide":
        act = d["action"]
        st.info(f"**Module D Policy Decision:** `{act['action']}` — {act.get('reason', '')}")
    elif kind == "finish":
        outcome = d["outcome"]
        if outcome == "success" and d.get("extras", {}).get("released_unverified"):
            st.warning(d.get("message", "Plan released without passing verification."))
        elif outcome == "success":
            st.success(f"**Turn Finished (`success`):** {d.get('message', '')}")
        elif outcome == "clarify":
            st.info(f"**Turn Finished (`clarify`):** {d.get('message', '')}")
        else:
            st.error(f"**Turn Finished (`{outcome}`):** {d.get('message', '')}")


# ---------------------------------------------------------------------------
# Header
st.markdown(
    """
    <div class="hero-box">
      <h1>✈️ Verifiable Travel Planning Agent under Dynamic Constraints</h1>
      <p>AIAA5032 · 4-Module Closed Loop: <b>A</b> Dynamic Constraints → <b>B</b> Candidate Retrieval &amp; Expansion
      → <b>C</b> Exact Z3 Planning &amp; Local Repair → <b>D</b> Independent Verification &amp; Orchestration</p>
    </div>
    """,
    unsafe_allow_html=True,
)

mode = st.sidebar.radio(
    "Mode",
    ["Live", "Replay"],
    format_func=lambda m: "🟢 Live Interactive Demo" if m == "Live" else "📼 Replay Recorded Traces",
)
st.sidebar.checkbox("Show all passing validator checks", key="show_all_checks")

if mode == "Live":
    if not DEFAULT_DB.exists():
        st.error("Database not built. Run `scripts/download_db.py` and `scripts/build_db.py`.")
        st.stop()
    db = get_db()
    tasks = dev_tasks()
    cfg_names = sorted(p.stem for p in CONFIG_DIR.glob("*.yaml"))
    default_cfg_idx = cfg_names.index("full") if "full" in cfg_names else 0
    cfg_choice = st.sidebar.selectbox(
        "System Config",
        cfg_names,
        index=default_cfg_idx,
        help="full = offline oracle + B retrieval_mvp + C z3; full_rules = offline natural-language rules + B + C; full_e2e = LLM incremental + B + C",
    )
    task_choice = st.sidebar.selectbox(
        "Task (dev split, 20 tasks)",
        range(len(tasks)),
        format_func=lambda i: f"{tasks[i][0]} [{tasks[i][1]}] {tasks[i][2]['org']} → {tasks[i][2]['dest']} (${tasks[i][2]['budget']})",
    )
    if st.sidebar.button("▶️ Start Selected Task", type="primary", width="stretch"):
        start_live_session(cfg_choice, task_choice, tasks, db)
        st.rerun()

    st.sidebar.divider()
    st.sidebar.caption("⚡ One-Click Presentation Presets")
    if st.sidebar.button("🟢 Preset 1: Atlanta Local Repair (full)", width="stretch"):
        start_live_session("full", 0, tasks, db)
        st.rerun()
    if st.sidebar.button("🔵 Preset 2: San Diego Proven Infeasible (full)", width="stretch"):
        start_live_session("full", 1, tasks, db)
        st.rerun()
    if st.sidebar.button("🟣 Preset 3: Free-Text Chat Offline (full_rules)", width="stretch"):
        start_live_session("full_rules", 0, tasks, db)
        st.rerun()

    active_cfg_name = st.session_state.get("active_cfg", cfg_choice)
    active_cfg = render_module_ribbon(active_cfg_name)
    st.write("")

    sess = st.session_state.get("session")
    if sess is None:
        st.info(
            "### 👋 3-Step Quick Start\n"
            "1. **Start a trip:** Click any **⚡ One-Click Presentation Preset** in the left sidebar (or choose a Config + Task and click **Start**).\n"
            "2. **Revise constraints:** Click a revision button (e.g., *Cut budget 20%, keep hotel* or *Replace Day 2 lunch*), or select **Preset 3 (`full_rules`)** to type free English sentences directly.\n"
            "3. **Inspect verification:** Watch **Module B's Candidate Pools**, **Module C's Z3 Local Repair**, and **Module D's Independent Checks** update in real time — or switch to **📼 Replay Recorded Traces** to step through archived demo runs!"
        )
        st.stop()

    res: TurnResult = st.session_state.results[-1]
    shown = sess.accepted_plan
    cm_name = active_cfg["modules"]["constraint_manager"]
    supports_free_text = cm_name != "oracle"

    chat_col, plan_col, inner_col = st.columns([1.05, 1.55, 1.35])

    with chat_col:
        st.subheader("💬 Dialogue & Revisions")
        for m in sess.state().get("history", []):
            st.chat_message("user" if m["role"] == "user" else "assistant").write(m["text"])

        st.markdown("**Quick Revision Actions:**")
        for btn_label, (text, ops) in REVISIONS.items():
            if st.button(btn_label, width="stretch"):
                meta = {} if supports_free_text else {"revision": ops}
                st.session_state.results.append(sess.handle_turn(text, meta=meta))
                st.rerun()

        if supports_free_text:
            user_msg = st.chat_input("Type a revision in English (e.g., Cut the budget by 15% and keep the hotel)")
            if user_msg:
                st.session_state.results.append(sess.handle_turn(user_msg))
                st.rerun()
        else:
            st.caption(
                "ℹ️ Current config uses `oracle` (scripted buttons above). "
                "Switch to **Preset 3 (`full_rules`)** or `full_e2e` to type free natural-language revisions."
            )

    with plan_col:
        st.subheader("🗓️ 3-Day Itinerary")
        budget_usd = res.spec.budget() if res.spec else None
        if res.outcome == "success" and res.validation is not None and res.validation.verdict == "pass":
            cost_val = res.validation.recomputed_cost if res.validation else None
            budget_str = f" / ${budget_usd} budget" if budget_usd is not None else ""
            st.success(f"✅ **Verified Plan Ready** — Recomputed Total: **${cost_val}{budget_str}**")
        elif res.outcome == "success":
            st.warning(res.message)
        elif res.outcome == "clarify":
            st.info("❓ **Clarification Needed:** " + " ".join(res.questions))
        else:
            proved = bool(res.extras.get("proved"))
            prefix = "🛑 **Proven Infeasible in Database (Exact Z3 + Exhausted Pools):** " if proved else "⚠️ **Bounded Failure (No Plan Found):** "
            st.error(prefix + res.message)

        if shown is not None:
            changed = res.changed_slots if res.outcome == "success" else []
            locked_slots = set(res.spec.locks().keys()) if res.spec else set()
            st.dataframe(plan_table(db, shown, changed, locked_slots), hide_index=True, width="stretch")
            legend_parts = []
            if locked_slots:
                legend_parts.append(f"🔒 Locked ({len(locked_slots)}): `{', '.join(sorted(locked_slots))}`")
            if changed:
                legend_parts.append(f"🟡 Changed this turn ({len(changed)}): `{', '.join(changed)}`")
            if legend_parts:
                st.caption(" · ".join(legend_parts))
        else:
            st.caption("No accepted itinerary yet.")

    with inner_col:
        st.subheader("🔍 Inside the 4-Module Loop")
        tab_loop, tab_b, tab_a = st.tabs(["D · Loop & Checks", "B · Candidate Pools", "A · Constraints"])
        with tab_loop:
            render_trace_steps(res.trace_path, res.turn)
            st.divider()
            render_validation_panel(res)
        with tab_b:
            render_candidate_pools(sess.state().get("candidates"))
        with tab_a:
            render_spec_table(res.spec)

else:
    files = sorted(TRACES.glob("**/*.jsonl"), key=lambda p: (not str(p.relative_to(TRACES)).startswith("demo_module_b/"), str(p.relative_to(TRACES))))
    if not files:
        st.info("No traces yet. Run a task in Live mode or `scripts/run_experiment.py`.")
        st.stop()

    def fmt_trace(p: Path) -> str:
        rel = str(p.relative_to(TRACES))
        return DEMO_TRACE_LABELS.get(rel, rel)

    path = st.sidebar.selectbox("Recorded Trace", files, format_func=fmt_trace)
    events = read_trace(path)
    intact = verify_chain(path)
    st.caption(
        f"Trace: `{path.relative_to(TRACES)}` · **{len(events)} events** · "
        f"SHA-256 hash chain: **{'🔒 intact' if intact else '❌ BROKEN'}**"
    )

    step_key = f"replay_step_{path}"
    if step_key not in st.session_state:
        st.session_state[step_key] = len(events)

    c_prev, c_slide, c_next = st.columns([0.8, 5, 0.8])
    with c_prev:
        if st.button("◀ Prev", width="stretch", disabled=st.session_state[step_key] <= 1):
            st.session_state[step_key] -= 1
            st.rerun()
    with c_next:
        if st.button("Next ▶", width="stretch", disabled=st.session_state[step_key] >= len(events)):
            st.session_state[step_key] += 1
            st.rerun()
    with c_slide:
        selected = st.slider("Replay Step", 1, len(events), st.session_state[step_key], label_visibility="collapsed")
        if selected != st.session_state[step_key]:
            st.session_state[step_key] = selected

    idx = st.session_state[step_key] - 1
    chips = []
    for j, e in enumerate(events):
        cls = "step-chip step-chip-active" if j == idx else "step-chip"
        chips.append(f'<span class="{cls}">#{e["seq"]} {STEP_LABELS.get(e["kind"], e["kind"])}</span>')
    st.markdown(" → ".join(chips), unsafe_allow_html=True)
    st.write("")

    ev = events[idx]
    st.subheader(f"Step #{ev['seq']} · {STEP_LABELS.get(ev['kind'], ev['kind'])} (t = {ev['t']}s)")
    render_replay_step_card(ev)
    with st.expander("Inspect Raw Event JSON", expanded=False):
        st.json(ev["data"], expanded=2)
