"""Reproducible demonstration of Module A (proposal A §3.4 & §5).

Walks through all required demonstration paths in one continuous dialogue:
  Turn 0: Initial 3-day trip request (budget $1,000, private room, no self-driving)
  Turn 1: Budget revision + hotel lock ("Reduce the budget by 20% and keep this hotel.")
  Turn 2: Conflicting request against a user lock ("Can you find a different hotel?")
  Turn 3: Explicit unlock preserving all other requirements ("Remove the hotel lock; all other requirements stay.")
  Turn 4: Ambiguous request triggering clarification ("Make it a little cheaper.")
  Turn 5: Unsupported requirement triggering clarification ("Make sure the hotel has a swimming pool.")

Usage:
    python scripts/a_demo.py                          # live LLM (incremental, reads .env)
    python scripts/a_demo.py --cm rules               # offline zero-cost fallback
    python scripts/a_demo.py --export results/demo.md # save Markdown transcript
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from common.config import load_config
from common.llm import LLMClient
from contracts.interfaces import TaskContext
from contracts.registry import build
from contracts.schemas import DayPlan, Plan, RequestSpec, Transport

ROOT = Path(__file__).resolve().parents[1]

DEMO_TURNS: list[tuple[str, str]] = [
    ("Initial request",
     "Plan a 3-day trip from Boston to Orlando for 2 people from March 10th to March 12th, 2022. "
     "Our budget is $1,000, we prefer private rooms, and we do not want self-driving."),
    ("Budget revision + explicit lock",
     "Reduce the budget by 20% and keep this hotel."),
    ("Conflicting request against active lock",
     "Can you find a different hotel?"),
    ("Explicit unlock preserving prior requirements",
     "Remove the hotel lock; all other requirements stay."),
    ("Ambiguous request -> clarification",
     "Make it a little cheaper."),
    ("Unsupported requirement -> clarification",
     "Make sure the hotel has a swimming pool."),
]


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and v:
            os.environ.setdefault(k, v)


def demo_plan(task_id: str = "demo-001") -> Plan:
    """Accepted initial itinerary matching the proposal's running example (hotel accommodation_17)."""
    return Plan(
        task_id=task_id,
        plan_version=1,
        days=[
            DayPlan(
                day=1,
                current_city="from Boston to Orlando",
                transportation=Transport(mode="flight", origin="Boston", dest="Orlando", flight_id="F3819001"),
                dinner="restaurant_101",
                attractions=["attraction_201"],
                accommodation="accommodation_17",
            ),
            DayPlan(
                day=2,
                current_city="Orlando",
                breakfast="restaurant_102",
                lunch="restaurant_103",
                dinner="restaurant_104",
                attractions=["attraction_202", "attraction_203"],
                accommodation="accommodation_17",
            ),
            DayPlan(
                day=3,
                current_city="from Orlando to Boston",
                breakfast="restaurant_105",
                lunch="restaurant_106",
                transportation=Transport(mode="flight", origin="Orlando", dest="Boston", flight_id="F3819002"),
            ),
        ],
    )


def run_demo(cm: Any) -> list[dict[str, Any]]:
    plan = demo_plan()
    history: list[dict[str, str]] = []
    prev: RequestSpec | None = None
    steps: list[dict[str, Any]] = []

    for turn, (label, text) in enumerate(DEMO_TURNS):
        ctx = TaskContext(
            task_id="demo-001",
            turn=turn,
            history=list(history),
            plan=None if turn == 0 else plan,
        )
        upd = cm.update(text, prev, ctx)
        spec = upd.spec
        active = [{"id": c.id, "type": c.type, "value": c.value, "turn": c.turn, "source": c.source}
                  for c in spec.active()]
        audit = [{"id": c.id, "type": c.type, "value": c.value, "status": c.status, "turn": c.turn}
                 for c in spec.constraints if c.status != "active"]
        steps.append({
            "turn": turn,
            "label": label,
            "user": text,
            "status": upd.extras.get("status"),
            "constraint_version": spec.constraint_version,
            "ops": upd.extras.get("ops", []),
            "delta": upd.delta.model_dump(),
            "active_constraints": active,
            "audit_history": audit,
            "ambiguities": spec.ambiguities,
            "cost": upd.extras.get("cost", {}),
        })
        reply = " ".join(spec.ambiguities) if spec.ambiguities else "Updated constraints accepted."
        history += [{"role": "user", "text": text}, {"role": "assistant", "text": reply}]
        prev = spec
    return steps


def format_markdown(steps: list[dict[str, Any]], cm_name: str, model: str | None) -> str:
    lines = [
        "# Module A Reproducible Demonstration Transcript",
        "",
        f"- **Constraint Manager:** `{cm_name}`",
        f"- **Model:** `{model or 'none (rule-based)'}`",
        "- **Accepted Itinerary Hotel (Days 1–2):** `accommodation_17`",
        "",
    ]
    for s in steps:
        lines += [
            f"## Turn {s['turn']}: {s['label']}",
            "",
            f"> **User:** {s['user']}",
            "",
            f"- **Status:** `{s['status']}` | **Constraint Version:** `v{s['constraint_version']}`",
            f"- **Normalized Ops:** `{json.dumps(s['ops'], ensure_ascii=False)}`",
            f"- **Delta:** `{json.dumps(s['delta'], ensure_ascii=False)}`",
        ]
        if s["ambiguities"]:
            lines.append(f"- **Clarification Question:** {' '.join(s['ambiguities'])}")
        lines.append("- **Active Constraints:**")
        for c in s["active_constraints"]:
            lines.append(f"  - `{c['id']}` **{c['type']}** = `{json.dumps(c['value'], ensure_ascii=False)}` "
                         f"(turn {c['turn']}, source: *\"{c['source']}\"* )")
        if s["audit_history"]:
            hist = ", ".join(f"{c['id']}:{c['type']}={c['value']}({c['status']})" for c in s["audit_history"])
            lines.append(f"- **Audit History (non-active):** `{hist}`")
        cost = s.get("cost") or {}
        if cost.get("llm_calls"):
            lines.append(f"- **Cost:** {cost['llm_calls']} call(s), {cost['tokens']} tokens, {cost['latency_s']}s")
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cm", default="incremental", help="constraint_manager registry name")
    ap.add_argument("--config", default="a_incremental", help="config supplying llm/params")
    ap.add_argument("--export", type=Path, default=None, help="optional path to save Markdown transcript")
    args = ap.parse_args()

    _load_dotenv(ROOT / ".env")
    cfg = load_config(args.config)
    params = cfg.get("params", {}).get("constraint_manager", {})
    llm = LLMClient.from_config(cfg.get("llm"))
    cm = build("constraint_manager", args.cm, llm=llm, db=None, **params)
    steps = run_demo(cm)
    md = format_markdown(steps, args.cm, llm.model if cm.capabilities.uses_llm else None)
    print(md)
    if args.export:
        args.export.parent.mkdir(parents=True, exist_ok=True)
        args.export.write_text(md + "\n", encoding="utf-8")
        print(f"Saved transcript to {args.export}")


if __name__ == "__main__":
    main()
