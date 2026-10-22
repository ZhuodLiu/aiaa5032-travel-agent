"""Demo UI. It renders harness results and traces and holds no logic of its own.

Live: run a dev task through the harness and apply scripted revisions.
Replay: step through any recorded trace (runs/traces/**/*.jsonl), so the
presentation does not depend on network or model availability.

    .venv/bin/streamlit run ui/app.py
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import streamlit as st

from common.config import CONFIG_DIR
from common.db import DEFAULT_DB, TravelDB
from common.trace import read_trace, verify_chain
from contracts.schemas import Plan, RequestSpec, TurnResult

ROOT = Path(__file__).resolve().parents[1]
TRACES = ROOT / "runs" / "traces"
REVISIONS: dict[str, list[dict[str, Any]]] = {
    "Cut the budget by 20%, keep the hotel": [{"op": "scale_budget", "factor": 0.8},
                                              {"op": "lock", "field": "accommodation"}],
    "Replace the lunch on day 2": [{"op": "exclude", "slot": "day2.lunch"}],
    "Cut the budget by 50%": [{"op": "scale_budget", "factor": 0.5}],
    "Make it a bit cheaper (ambiguous)": [{"op": "ambiguous", "question": "How much cheaper should the trip be?"}],
}
ICON = {"pass": "✅", "fail": "❌", "unknown": "❔"}

st.set_page_config(page_title="Travel Planning Harness", layout="wide")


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
    return row["name"] if row and "name" in row else entity_id


def plan_table(db: TravelDB, plan: Plan, changed: list[str]) -> list[dict[str, str]]:
    def mark(slot: str, text: str) -> str:
        return f"🟡 {text}" if slot in changed else text

    out = []
    for d in plan.days:
        t = d.transportation
        tr = "—" if t is None else f"{t.mode} {t.flight_id or ''}".strip()
        out.append({
            "day": str(d.day), "route": d.current_city,
            "transport": mark(f"day{d.day}.transportation", tr),
            "breakfast": mark(f"day{d.day}.breakfast", label(db, d.breakfast)),
            "lunch": mark(f"day{d.day}.lunch", label(db, d.lunch)),
            "dinner": mark(f"day{d.day}.dinner", label(db, d.dinner)),
            "attractions": mark(f"day{d.day}.attractions", ", ".join(label(db, a) for a in d.attractions) or "—"),
            "hotel": mark(f"day{d.day}.accommodation", label(db, d.accommodation)),
        })
    return out


def show_spec(spec: RequestSpec | None) -> None:
    if spec is None:
        return
    st.markdown(f"**Trip** {spec.trip.org} → {spec.trip.dest}, {spec.trip.days} days, "
                f"{spec.trip.people_number} people · constraint v{spec.constraint_version}")
    rows = [{"id": c.id, "type": ("🔒 " if c.type == "lock" else "") + c.type,
             "value": json.dumps(c.value, ensure_ascii=False) if not isinstance(c.value, str) else c.value,
             "status": c.status, "turn": c.turn} for c in spec.constraints]
    st.dataframe(rows, hide_index=True, width="stretch")


def show_result(db: TravelDB, res: TurnResult) -> None:
    v = res.validation
    if v is not None:
        st.markdown(f"**Validator: {v.verdict}** · recomputed cost ${v.recomputed_cost}")
        for c in v.checks:
            if c.status != "pass" or st.session_state.get("show_all_checks"):
                where = f" @ {c.slot}" if c.slot else ""
                detail = f" — actual {c.actual}, expected {c.expected}" if c.status == "fail" else f" {c.message}"
                st.markdown(f"{ICON[c.status]} `{c.check}`{where}{detail}")
        if not [c for c in v.checks if c.status != "pass"]:
            st.caption(f"all {len(v.checks)} checks passed")
    b = res.budget
    cols = st.columns(4)
    cols[0].metric("tool calls", b.tool_calls)
    cols[1].metric("repairs", b.repair_rounds)
    cols[2].metric("expansions", b.expansions)
    cols[3].metric("seconds", f"{b.elapsed_s:.2f}")


def show_trace_steps(path: str | None, turn: int) -> None:
    if not path or not Path(path).exists():
        return
    events = read_trace(path)
    starts = [i for i, e in enumerate(events) if e["kind"] == "parse"]
    if turn >= len(starts):
        return
    end = starts[turn + 1] if turn + 1 < len(starts) else len(events)
    steps = []
    for e in events[starts[turn]:end]:
        d = e["data"]
        info = {"solve": lambda d: f"level {d['scope']['level']} → {d['status']}",
                "validate": lambda d: d["verdict"],
                "decide": lambda d: d["action"]["action"],
                "expand": lambda d: ", ".join(f"{k}+{len(v)}" for k, v in d["added"].items()),
                "retrieve": lambda d: "reused" if d.get("reused") else "fresh",
                "finish": lambda d: d["outcome"]}.get(e["kind"], lambda d: "")(d)
        steps.append(f"`{e['kind']}` {info}")
    st.markdown(" → ".join(steps))
    st.caption(f"trace {Path(path).name} · hash chain {'intact' if verify_chain(path) else 'BROKEN'}")


# ---------------------------------------------------------------------------
mode = st.sidebar.radio("Mode", ["Live", "Replay"])
st.sidebar.checkbox("Show passing checks", key="show_all_checks")

if mode == "Live":
    if not DEFAULT_DB.exists():
        st.error("Database not built. Run scripts/download_db.py and scripts/build_db.py.")
        st.stop()
    db = get_db()
    tasks = dev_tasks()
    cfg = st.sidebar.selectbox("Config", sorted(p.stem for p in CONFIG_DIR.glob("*.yaml")),
                               index=sorted(p.stem for p in CONFIG_DIR.glob("*.yaml")).index("full"))
    choice = st.sidebar.selectbox("Task (dev split)", range(len(tasks)),
                                  format_func=lambda i: f"{tasks[i][0]} [{tasks[i][1]}] {tasks[i][2]['query'][:60]}…")
    if st.sidebar.button("Start", type="primary"):
        from modules.d_harness import Harness

        tid, _, row = tasks[choice]
        h = Harness(cfg, db=db, trace_dir=TRACES, run_id=f"ui-{time.strftime('%Y%m%d-%H%M%S')}")
        st.session_state.session = h.session(tid, meta={"task": row})
        st.session_state.results = [st.session_state.session.handle_turn(row["query"])]

    sess = st.session_state.get("session")
    if sess is None:
        st.info("Pick a task and press Start.")
        st.stop()

    chat, plan_col, inner = st.columns([1, 1.6, 1.2])
    with chat:
        st.subheader("Dialogue")
        for m in sess.state().get("history", []):
            st.chat_message("user" if m["role"] == "user" else "assistant").write(m["text"])
        for text, ops in REVISIONS.items():
            if st.button(text, width="stretch"):
                st.session_state.results.append(sess.handle_turn(text, meta={"revision": ops}))
                st.rerun()

    res: TurnResult = st.session_state.results[-1]
    shown = sess.accepted_plan
    with plan_col:
        st.subheader("Current itinerary")
        if res.outcome == "failure":
            st.warning(res.message)
        if res.outcome == "clarify":
            st.info("Question for the user: " + " ".join(res.questions))
        if shown is not None:
            changed = res.changed_slots if res.outcome == "success" else []
            st.dataframe(plan_table(db, shown, changed), hide_index=True, width="stretch")
            if changed:
                st.caption(f"🟡 changed this turn: {', '.join(changed)}")
    with inner:
        st.subheader("Inside the harness")
        show_trace_steps(res.trace_path, res.turn)
        show_result(db, res)
        with st.expander("Constraints", expanded=True):
            show_spec(res.spec)

else:
    files = sorted(TRACES.glob("**/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        st.info("No traces yet. Run a task in Live mode or scripts/run_experiment.py.")
        st.stop()
    path = st.sidebar.selectbox("Trace", files, format_func=lambda p: str(p.relative_to(TRACES)))
    events = read_trace(path)
    st.caption(f"{len(events)} events · hash chain {'intact' if verify_chain(path) else 'BROKEN'}")
    i = st.slider("Step", 1, len(events), len(events)) - 1
    st.markdown(" → ".join(("**" if j == i else "") + e["kind"] + ("**" if j == i else "")
                           for j, e in enumerate(events)))
    ev = events[i]
    st.subheader(f"#{ev['seq']} {ev['kind']} (t={ev['t']}s)")
    st.json(ev["data"], expanded=2)
