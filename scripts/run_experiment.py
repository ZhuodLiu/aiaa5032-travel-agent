"""Run one harness configuration over a task split, optionally with scripted
revision turns, and summarise. Every task gets a hash-chained trace.

    python scripts/run_experiment.py --config full --split dev --official
    python scripts/run_experiment.py --config full --split dev --scenarios data/splits/revisions_smoke.json
    python scripts/run_experiment.py --config full_e2e --split eval --gold-score \
        --scenarios data/a_dialogues/eval_scenarios.json --out-dir runs/full-e2e-gold
    # Add --resume to continue an interrupted run at the next incomplete dialogue.

Outputs runs/<run_id>/results.jsonl (one line per turn and repeat) and
summary.json. A turn is *valid* when a plan was returned and D's validator
passed it; baselines without a release gate may return unvalidated plans,
so score those with --official (static tasks) or frozen dynamic rules.
With --repeats k, LLM answers are not shared across repeats (cache salt)
and pass^k = share of (task, turn) that are valid in all k repeats.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import subprocess
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from common.config import load_config
from common.db import TravelDB
from modules.d_harness import Harness
from modules.d_harness.dynamic_scoring import (
    SCORER_VERSION,
    DialogueScorer,
    official_record,
    summarize_gold,
    task_meta,
)
from modules.d_harness.official_format import to_official

ROOT = Path(__file__).resolve().parents[1]
SPLITS = {"dev": "three_day_dev.json", "eval": "three_day_eval.json"}


def load_rows() -> list[dict[str, Any]]:
    with (ROOT / "data" / "travelplanner" / "validation.jsonl").open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def turn_record(res: Any, turn_text: str, repeat: int) -> dict[str, Any]:
    v = res.validation
    return {
        "task_id": res.task_id, "turn": res.turn, "repeat": repeat, "text": turn_text, "outcome": res.outcome,
        "valid": res.outcome == "success" and v is not None and v.verdict == "pass",
        "released_unverified": bool(res.extras.get("released_unverified")),
        "verdict": v.verdict if v else None, "cost": v.recomputed_cost if v else None,
        "failed_checks": sorted({c.check for c in v.failures()}) if v else [],
        "changed_slots": res.changed_slots, "message": res.message, "failure_kind": res.extras.get("kind"),
        "policy": res.extras.get("policy", {}),
        "tool_calls": res.budget.tool_calls, "repair_rounds": res.budget.repair_rounds,
        "llm_calls": res.budget.llm_calls, "llm_cost_usd": res.budget.llm_cost_usd,
        "expansions": res.budget.expansions, "elapsed_s": res.budget.elapsed_s,
        "llm_tokens": res.budget.llm_tokens, "trace": res.trace_path,
    }


def run_dialogue(harness, task_id, row, revisions, repeat, db, official_check=None, gold_score=False):
    cfg = harness.cfg
    session = harness.session(task_id, meta=task_meta(cfg, row))
    scorer = DialogueScorer(task_id, row, db, official_check) if gold_score else None
    dialogue = []
    for turn, item in enumerate([{"text": row["query"]}, *revisions]):
        ops = item.get("ops") if turn else None
        if turn and not isinstance(ops, list):
            raise ValueError(f"{task_id} turn {turn}: missing annotated ops")
        meta = {"revision": ops} if ops is not None and cfg["modules"]["constraint_manager"] == "oracle" else {}
        res = session.handle_turn(item["text"], meta=meta)
        rec = turn_record(res, item["text"], repeat)
        if not turn:
            rec["level"] = row["level"]
        if scorer:
            rec["gold"] = scorer.score(res, item["text"], ops)
            rec["returned_plan"] = res.plan.model_dump(mode="json") if res.plan else None
            rec["predicted_spec"] = res.spec.model_dump(mode="json") if res.spec else None
            rec["questions"] = res.questions
            if not turn:
                rec.update({k: rec["gold"][k] for k in ("official_pass", "official_failed")})
        elif not turn and official_check:
            rec.update(official_record(official_check(row, to_official(res.plan, db) if res.plan else [])))
        dialogue.append(rec)
    return dialogue


def _atomic(path: Path, content: str):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@contextmanager
def _exclusive_writer(path: Path):
    """OS file locks are released automatically if the process exits partway through a dialogue."""
    lock = (path / ".writer.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        lock.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="full")
    ap.add_argument("--split", default="dev", help="dev | eval | path to a split json")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--scenarios", type=Path, default=None, help="revision turns per task_id")
    ap.add_argument("--official", action="store_true", help="also score turn-0 plans with the official evaluator")
    ap.add_argument("--repeats", type=int, default=1, help="independent repeats per task (pass^k)")
    ap.add_argument("--repeat-workers", type=int, default=1, help="parallel repeat processes, each with its own solver and trace directory")
    ap.add_argument("--gold-score", action="store_true",
                    help="independent scoring with the official evaluator, gold revision ops and actual shown plans")
    ap.add_argument("--out-dir", type=Path, help="output directory for this run, including per-dialogue checkpoints")
    ap.add_argument("--resume", action="store_true", help="resume this exact --out-dir from completed dialogues")
    args = ap.parse_args()
    if args.resume and not args.out_dir:
        ap.error("--resume requires --out-dir")
    if min(args.repeats, args.repeat_workers) < 1 or (args.limit is not None and args.limit < 1):
        ap.error("--repeats and --limit must be positive")
    cfg = load_config(args.config)
    split_path = Path(args.split) if args.split not in SPLITS else ROOT / "data" / "splits" / SPLITS[args.split]
    split = json.loads(split_path.read_text())
    tasks = split[: args.limit]
    scenarios = json.loads(args.scenarios.read_text()) if args.scenarios else {}
    if args.gold_score and args.scenarios and (not scenarios or set(scenarios) - {t["task_id"] for t in split}):
        ap.error("gold scoring requires scenarios from the selected split")
    rows = load_rows()
    db = TravelDB()
    path = args.out_dir or ROOT / "runs" / f"{datetime.now():%Y%m%d-%H%M%S-%f}-{cfg['name']}"
    if args.resume and not (path / "manifest.json").is_file():
        ap.error("missing manifest.json for --resume")
    path.mkdir(parents=True, exist_ok=args.resume)
    with _exclusive_writer(path):
        _run(args, cfg, tasks, scenarios, rows, db, path, split_path)


def _run(args, cfg, tasks, scenarios, rows, db, path, split_path):
    run_id = path.resolve().name
    harness = Harness(cfg, db=db, trace_dir=ROOT / "runs" / "traces", run_id=run_id)
    official_check = None
    if args.official or args.gold_score:
        from common.official import official_check

    git = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    # Bind resumptions to the actual Python files too, even when the worktree has uncommitted changes.
    sources = [Path(__file__), *(p for folder in ("common", "contracts", "mocks", "modules")
                                for p in sorted((ROOT / folder).rglob("*.py")))]
    source_hash = _hash([(str(p.resolve().relative_to(ROOT)), hashlib.sha256(p.read_bytes()).hexdigest())
                         for p in sources])
    manifest = {
        "config": cfg["name"], "config_hash": cfg["config_hash"], "code_commit": git.stdout.strip() or None,
        "source_hash": source_hash, "modules": cfg["modules"], "model": harness.llm.model,
        "temperature": harness.llm.temperature, "endpoint_fingerprint": _hash(harness.llm.base_url),
        "db_bytes": db.path.stat().st_size, "db_mtime_ns": db.path.stat().st_mtime_ns,
        "split": split_path.name, "selected_tasks": [t["task_id"] for t in tasks],
        "task_data_hash": _hash([(t, rows[t["index"]]) for t in tasks]),
        "scenarios": args.scenarios.name if args.scenarios else None, "scenarios_hash": _hash(scenarios),
        "repeats": args.repeats, "official": official_check is not None, "gold_score": args.gold_score,
        "scorer_version": SCORER_VERSION if args.gold_score else None,
    }
    if args.resume and manifest != json.loads((path / "manifest.json").read_text()):
        old = json.loads((path / "manifest.json").read_text())
        changed = sorted(k for k in manifest.keys() | old.keys() if manifest.get(k) != old.get(k))
        raise ValueError(f"resume manifest differs in {changed}")
    _atomic(path / "manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
    checkpoints = path / "checkpoints"
    checkpoints.mkdir(exist_ok=True)
    records = []
    if args.repeat_workers == 1 or args.repeats == 1:
        for r in range(args.repeats):
            records.extend(_run_repeat(harness, tasks, scenarios, rows, r, checkpoints, args, official_check))
    else:
        with ProcessPoolExecutor(max_workers=min(args.repeat_workers, args.repeats)) as pool:
            futures = [pool.submit(_repeat_process, cfg, tasks, scenarios, rows, r, checkpoints, args, run_id)
                       for r in range(args.repeats)]
            for future in futures:
                records.extend(future.result())

    out_dir = path
    _atomic(out_dir / "results.jsonl", "".join(json.dumps(rec, ensure_ascii=False) + "\n" for rec in records))
    summary = summarize(records)
    if args.gold_score:
        summary["gold"] = summarize_gold(records, args.repeats)
    summary.update({**manifest, "n_tasks": len(tasks), "run_id": run_id})
    _atomic(out_dir / "summary.json", json.dumps(summary, indent=2, ensure_ascii=False))
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"results: {out_dir}")


def _repeat_process(cfg, tasks, scenarios, rows, repeat, checkpoints, args, run_id):
    try:
        from common.official import official_check

        harness = Harness(cfg, trace_dir=ROOT / "runs" / "traces" / run_id, run_id=f"repeat-{repeat}")
        return _run_repeat(harness, tasks, scenarios, rows, repeat, checkpoints, args,
                           official_check if args.official or args.gold_score else None)
    except Exception as exc:
        # SDK errors may carry private request details and unpicklable constructors.
        name = f"{type(exc).__module__}.{type(exc).__qualname__}"
        raise RuntimeError(f"repeat {repeat} failed: {name}") from None


def _run_repeat(harness, tasks, scenarios, rows, repeat, checkpoints, args, official_check):
    harness.llm.cache_salt = f"repeat-{repeat}" if repeat else ""
    records = []
    for i, task in enumerate(tasks, 1):
        task_id = task["task_id"]
        turns = scenarios.get(task_id, [])
        checkpoint = checkpoints / f"r{repeat}-task{i:04d}.json"
        if args.resume and checkpoint.is_file():
            block = json.loads(checkpoint.read_text())
            if [(x["task_id"], x["repeat"], x["turn"]) for x in block] != [
                (task_id, repeat, turn) for turn in range(len(turns) + 1)
            ]:
                raise ValueError(f"incomplete or mismatched dialogue checkpoint {checkpoint}")
        else:
            block = run_dialogue(harness, task_id, rows[task["index"]], turns, repeat,
                                 harness.db, official_check, args.gold_score)
            _atomic(checkpoint, json.dumps(block, ensure_ascii=False))
            print(f"[r{repeat} {i}/{len(tasks)}] {task_id} {block[0]['outcome']}", flush=True)
        records.extend(block)
    return records


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    def rate(xs: list[bool]) -> float | None:
        return round(sum(xs) / len(xs), 3) if xs else None

    def mean(xs: list[float]) -> float | None:
        return round(statistics.mean(xs), 3) if xs else None

    first = [r for r in records if r["turn"] == 0]
    later = [r for r in records if r["turn"] > 0]
    s: dict[str, Any] = {
        "turn0_returned": rate([r["outcome"] == "success" for r in first]),
        "turn0_valid": rate([r["valid"] for r in first]),
        "turn0_failure_kinds": dict(Counter(r["failure_kind"] for r in first if r["outcome"] == "failure")),
        "released_unverified": sum(r["released_unverified"] for r in records),
        "revision_turns": len(later),
        "revision_valid": rate([r["valid"] for r in later]),
        "revision_changed_slots_mean": mean([len(r["changed_slots"]) for r in later if r["valid"]]),
        "tool_calls_mean": mean([r["tool_calls"] for r in records]),
        "elapsed_s_mean": mean([r["elapsed_s"] for r in records]),
        "llm_tokens_total": sum(r["llm_tokens"] for r in records),
        "policy": {k: sum(r["policy"].get(k, 0) for r in records)
                   for k in ("decisions", "llm", "illegal", "vetoed", "guarded")},
    }
    repeats = {r["repeat"] for r in records}
    if len(repeats) > 1:
        groups: dict[tuple[str, int], list[bool]] = {}
        for r in records:
            groups.setdefault((r["task_id"], r["turn"]), []).append(r["valid"])
        s["repeats"] = len(repeats)
        s["pass^k_turn0"] = rate([all(v) for (_, turn), v in groups.items() if turn == 0])
        s["pass^k_revisions"] = rate([all(v) for (_, turn), v in groups.items() if turn > 0])
    scored = [r for r in first if "official_pass" in r]
    if scored:
        ours = [r["valid"] for r in scored]
        off = [r["official_pass"] for r in scored]
        s["official_pass_rate"] = rate(off)
        s["agreement"] = rate([a == b for a, b in zip(ours, off, strict=True)])
        s["confusion"] = {
            "both_pass": sum(a and b for a, b in zip(ours, off, strict=True)),
            "validator_pass_official_fail": sum(a and not b for a, b in zip(ours, off, strict=True)),
            "validator_fail_official_pass": sum(b and not a for a, b in zip(ours, off, strict=True)),
            "both_fail": sum(not a and not b for a, b in zip(ours, off, strict=True)),
        }
        s["official_failed_checks"] = dict(Counter(k for r in scored for k in r.get("official_failed", [])))
    return s


if __name__ == "__main__":
    main()
