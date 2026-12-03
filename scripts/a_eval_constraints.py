"""Evaluate a module-A implementation on the dialogue set (proposal A §4.2-4.3).

    # rollout: each method continues from its own predicted state (main evaluation)
    python scripts/a_eval_constraints.py --cm incremental --split dev
    python scripts/a_eval_constraints.py --cm full_history --split dev
    python scripts/a_eval_constraints.py --cm rules --split dev
    # diagnostic: feed the gold previous state, isolating current-turn errors
    python scripts/a_eval_constraints.py --cm incremental --split dev --mode teacher_forced
    # paired comparison of two runs (bootstrap over dialogues)
    python scripts/a_eval_constraints.py --compare runs/a_eval/<run A> runs/a_eval/<run B>

LLM settings come from the ``llm:`` block of ``--config`` (default
configs/a_incremental.yaml), so both LLM methods share model, temperature and
cache. Manager settings: ``params.constraint_manager`` of that config,
overridable with ``--params '{"max_retries": 1}'``.

Writes runs/a_eval/<run_id>/results.jsonl (one line per turn) and summary.json.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from common.config import load_config
from common.llm import LLMClient
from contracts.interfaces import TaskContext
from contracts.registry import build
from contracts.schemas import Plan, RequestSpec
from mocks.oracle_constraints import OracleConstraintManager
from modules.a_constraints.evaluation import compact, paired_bootstrap, summarize, turn_metrics
from modules.a_constraints.prompts import PROMPT_VERSION

ROOT = Path(__file__).resolve().parents[1]
DIALOGUES = ROOT / "data" / "a_dialogues"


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


def gold_specs(d: dict[str, Any]) -> list[RequestSpec]:
    """Gold RequestSpec after every turn, replayed through the oracle (for
    teacher forcing); checked against the compact gold stored in the file."""
    oracle = OracleConstraintManager()
    out: list[RequestSpec] = []
    spec: RequestSpec | None = None
    for t, turn in enumerate(d["turns"]):
        if t == 0:
            new = oracle.update(turn["text"], None, TaskContext(task_id=d["task_id"], turn=0, meta={"task": d["task"]})).spec
        else:
            ctx = TaskContext(task_id=d["task_id"], turn=t, plan=Plan.model_validate(turn["plan"]),
                              meta={"revision": turn["ops"]})
            new = oracle.update(turn["text"], spec, ctx).spec
        if compact(new) != turn["gold"]:
            raise SystemExit(f"{d['task_id']} turn {t}: stored gold differs from the oracle replay; regenerate the "
                             "dialogues (scripts/a_make_dialogues.py)")
        out.append(new)
        spec = new.model_copy(update={"ambiguities": []}) if new.ambiguities else new
    return out


def assistant_reply(spec: RequestSpec) -> str:
    if spec.ambiguities:
        return " ".join(spec.ambiguities)
    return "Here is the updated itinerary."


def run_dialogue(cm: Any, d: dict[str, Any], mode: str) -> list[dict[str, Any]]:
    golds = gold_specs(d)
    history: list[dict[str, str]] = []
    prev: RequestSpec | None = None
    records = []
    for t, turn in enumerate(d["turns"]):
        plan = Plan.model_validate(turn["plan"]) if turn.get("plan") else None
        ctx = TaskContext(task_id=d["task_id"], turn=t, history=list(history), plan=plan, meta={"task": d["task"]})
        if mode == "teacher_forced" and t > 0:
            g = golds[t - 1]
            prev = g.model_copy(update={"ambiguities": []})
        upd = cm.update(turn["text"], prev, ctx)
        pred = compact(upd.spec)
        m = turn_metrics(pred, turn["gold"], d["turns"][t - 1]["gold"] if t > 0 else None)
        ex = upd.extras
        records.append({"task_id": d["task_id"], "turn": t, "category": turn["category"], "text": turn["text"],
                        **m, "status": ex.get("status"), "fallback": bool(ex.get("errors")) and
                        ex.get("status") == "clarify", "attempts": ex.get("attempts"), "cost": ex.get("cost"),
                        "errors": ex.get("errors", []), "questions": upd.spec.ambiguities,
                        "ops": ex.get("ops", [])})
        reply_spec = golds[t] if mode == "teacher_forced" else upd.spec
        history += [{"role": "user", "text": turn["text"]}, {"role": "assistant", "text": assistant_reply(reply_spec)}]
        prev = upd.spec
    return records


def compare(a_dir: Path, b_dir: Path) -> None:
    def load(p: Path) -> list[dict[str, Any]]:
        return [json.loads(x) for x in (p / "results.jsonl").read_text(encoding="utf-8").splitlines() if x]

    a, b = load(a_dir), load(b_dir)
    out = {"a": a_dir.name, "b": b_dir.name}
    for key in ("exact", "state_match"):
        out[key] = paired_bootstrap(a, b, key)
    out["a_summary"], out["b_summary"] = summarize(a), summarize(b)
    out = {k: out[k] for k in ("a", "b", "exact", "state_match")} | {
        "omission_rate": [out["a_summary"]["omission_rate"], out["b_summary"]["omission_rate"]],
        "field_f1": [out["a_summary"]["field"]["f1"], out["b_summary"]["field"]["f1"]],
        "tokens_per_turn": [out["a_summary"]["cost"]["tokens_per_turn"], out["b_summary"]["cost"]["tokens_per_turn"]],
    }
    print(json.dumps(out, indent=2))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cm", default="incremental", help="constraint_manager registry name")
    ap.add_argument("--config", default="a_incremental", help="config supplying llm settings and params")
    ap.add_argument("--params", default="{}", help="JSON overrides for the manager's __init__")
    ap.add_argument("--split", default="dev", help="dev | eval | path to a dialogue file")
    ap.add_argument("--mode", default="rollout", choices=["rollout", "teacher_forced"])
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--repeat", type=int, default=0, help="repeat index (salts the LLM cache)")
    ap.add_argument("--compare", nargs=2, type=Path, default=None, metavar=("RUN_A", "RUN_B"))
    args = ap.parse_args()
    if args.compare:
        compare(*args.compare)
        return

    _load_dotenv(ROOT / ".env")
    cfg = load_config(args.config)
    params = {**cfg.get("params", {}).get("constraint_manager", {}), **json.loads(args.params)}
    llm = LLMClient.from_config(cfg.get("llm"))
    llm.cache_salt = f"repeat-{args.repeat}" if args.repeat else ""
    cm = build("constraint_manager", args.cm, llm=llm, db=None, **params)
    path = Path(args.split) if args.split not in ("dev", "eval") else DIALOGUES / f"{args.split}.json"
    if args.split == "eval":
        print("note: eval split; per the team rules run it only with a frozen config (formal experiments)",
              file=sys.stderr)
    dialogues = json.loads(path.read_text(encoding="utf-8"))[: args.limit]

    run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{args.cm}-{path.stem}-{args.mode}"
    out_dir = ROOT / "runs" / "a_eval" / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    for i, d in enumerate(dialogues, 1):
        recs = run_dialogue(cm, d, args.mode)
        records += recs
        print(f"[{i}/{len(dialogues)}] {d['task_id']} " + " ".join("ok" if r["exact"] else "XX" for r in recs))
    with (out_dir / "results.jsonl").open("w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    summary = summarize(records) | {
        "cm": args.cm, "mode": args.mode, "split": path.name, "config": cfg["name"], "config_hash": cfg["config_hash"],
        "params": params, "llm_model": llm.model if cm.capabilities.uses_llm else None,
        "prompt_version": PROMPT_VERSION if cm.capabilities.uses_llm else None,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"results: {out_dir}")


if __name__ == "__main__":
    main()
