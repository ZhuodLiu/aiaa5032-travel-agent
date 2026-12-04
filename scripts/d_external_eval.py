"""Freeze independently eligible external challenge cases, then score every judge on that same set."""

from __future__ import annotations

import argparse
import hashlib
import json
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from common.config import load_config
from common.db import TravelDB
from common.llm import LLMClient
from common.official import official_check
from contracts.interfaces import TaskContext
from contracts.registry import build
from contracts.schemas import Plan, RepairScope, RequestSpec, TurnResult
from modules.d_harness.dynamic_scoring import SCORER_VERSION, DialogueScorer
from modules.d_harness.external_cases import external_cases
from modules.d_harness.official_format import spec_to_query, to_official
from scripts.run_experiment import ROOT, _atomic, _exclusive_writer, load_rows

JUDGES = ("reference", "official", "llm_judge")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(path: Path, data: object) -> None:
    _atomic(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def jsonl(rows: Iterable[dict]) -> str:
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)


def prepare(tasks, rows, db, evaluate=official_check) -> dict:
    cfg = load_config("full")
    names = cfg["modules"]
    if (names["constraint_manager"], names["retriever"], names["planner"]) != ("oracle", "retrieval_mvp", "z3"):
        raise ValueError("External seed generation requires oracle, retrieval_mvp and z3")
    retriever = build("retriever", names["retriever"], db=db, **cfg["params"]["retriever"])
    planner = build("planner", names["planner"], db=db, **cfg["params"].get("planner", {}))
    manager = build("constraint_manager", names["constraint_manager"], db=db)
    seeds, cases = [], []
    for task in tasks:
        tid = task["task_id"]
        row = rows[task["index"]]
        spec = manager.update(row["query"], None, TaskContext(task_id=tid, turn=0, meta={"task": row})).spec
        candidates = retriever.retrieve(spec, cfg["params"]["retriever"]["k"])
        solved = planner.solve(spec, candidates, None, RepairScope(level=0), cfg["budget"]["solver_time_limit_s"])
        seed = {"task_id": tid, "solver_status": solved.status, "solver_message": solved.message, "included": False}
        seeds.append(seed)
        if solved.status != "feasible" or solved.plan is None:
            continue
        plan = solved.plan
        res = TurnResult(task_id=tid, turn=0, outcome="success", spec=spec, plan=plan, message="Seed plan")
        independent = DialogueScorer(tid, row, db, evaluate)
        static = independent.score(res, row["query"], None)
        unchanged = independent.score(res.model_copy(update={"turn": 1}), "Keep the original plan.", [])
        seed.update(static_official=static.get("official_pass"), unchanged_gold_status=unchanged["status"],
                    failed_checks=unchanged["failed_checks"], unverifiable=unchanged["unverifiable"])
        if not static.get("official_pass") or unchanged["status"] != "valid_plan":
            continue
        eligible = list(external_cases(spec, plan, db))
        if not eligible:
            continue
        seed.update(included=True, eligible_families=[c["name"] for c in eligible])
        for c in eligible:
            cases.append({"case_id": f"{tid}--{c['name']}", "task_id": tid, "level": row["level"],
                          **c, "spec": c["spec"].model_dump(mode="json"), "plan": c["plan"].model_dump(mode="json")})
    ids = [c["case_id"] for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate frozen case identifiers")
    return {"scorer_version": SCORER_VERSION, "seed_config": cfg["config_hash"], "seeds": seeds, "cases": cases}


def score_case(case: dict, judge: str, db: TravelDB, validator=None, llm=None, evaluate=official_check) -> dict:
    spec = RequestSpec.model_validate(case["spec"])
    plan = Plan.model_validate(case["plan"])
    result = {"case_id": case["case_id"], "task_id": case["task_id"], "family": case["name"], "judge": judge,
              "expected": case["expected"], "witness": case["witness"], "slots": None if judge == "official" else [],
              "tokens": 0, "llm_calls": 0, "error": None}
    start = time.perf_counter()
    try:
        if judge == "official":
            off = evaluate(spec_to_query(spec, case["level"]), to_official(plan, db))
            result["raw"] = off
            if off.get("error"):
                result.update(verdict="error", error=off["error"])
            else:
                result["verdict"] = "pass" if off["pass"] else "violation"
        else:
            if judge == "llm_judge":
                with llm.measure_usage() as used:
                    try:
                        vr = validator.validate(spec, plan)
                    finally:
                        result.update(tokens=used.prompt_tokens + used.completion_tokens, llm_calls=used.calls)
            else:
                vr = validator.validate(spec, plan)
            result.update(verdict=vr.verdict, raw=vr.model_dump(mode="json"),
                          slots=sorted({c.slot for c in vr.checks if c.slot and c.status == "fail"}))
    except Exception as exc:
        # Keep errors distinct from an explicit negative verdict. Do not serialize service credentials.
        result.update(verdict="error", error=f"{type(exc).__module__}.{type(exc).__name__}")
    result["elapsed_s"] = round(time.perf_counter() - start, 6)
    return result


def metrics(rows: list[dict]) -> dict:
    faulty = [r for r in rows if r["expected"] == "violation"]
    clean = [r for r in rows if r["expected"] == "pass"]
    local = [r for r in faulty if r["witness"].get("slot") and r["slots"] is not None]
    def fraction(n, d):
        return {"count": n, "total": d, "rate": n / d if d else None}
    def count(data, statuses):
        return fraction(sum(r["verdict"] in statuses for r in data), len(data))
    return {"n": len(rows), "verdict_counts": dict(Counter(r["verdict"] for r in rows)),
            "explicit_fault_detection": count(faulty, {"violation"}),
            "fault_block_including_insufficient_info": count(faulty, {"violation", "insufficient_info"}),
            "fault_false_acceptance": count(faulty, {"pass"}),
            "clean_explicit_false_alarm": count(clean, {"violation"}),
            "clean_block_including_insufficient_info": count(clean, {"violation", "insufficient_info"}),
            "clean_acceptance": count(clean, {"pass"}),
            "execution_errors": count(rows, {"error"}),
            "exact_slot_hit": fraction(sum(r["verdict"] == "violation" and r["witness"]["slot"] in r["slots"]
                                           for r in local), len(local)),
            "tokens_total": sum(r["tokens"] for r in rows), "llm_calls": sum(r["llm_calls"] for r in rows),
            "latency_s_mean": sum(r["elapsed_s"] for r in rows) / len(rows) if rows else None}


def summarize(frozen: dict, records: list[dict]) -> dict:
    by_judge = defaultdict(list)
    for r in records:
        by_judge[r["judge"]].append(r)
    out = {}
    for name, rows in by_judge.items():
        families = defaultdict(list)
        for r in rows:
            families[r["family"]].append(r)
        out[name] = {"overall": metrics(rows), "by_family": {k: metrics(v) for k, v in sorted(families.items())}}
    return {"base_trips_planned": len(frozen["seeds"]), "base_trips_eligible": sum(s["included"] for s in frozen["seeds"]),
            "common_cases": len(frozen["cases"]), "records": len(records), "judges": out,
            "complete_three_judge_matrix": len(records) == len(frozen["cases"]) * len(JUDGES) and bool(frozen["cases"]),
            "scope": "Labels are constructively witnessed, blind AI-authored transformations. Positive controls "
                     "condition on successful seed generation and independent official plus v2 verification. "
                     "Violation recall counts an explicit rejection even if another failure triggered it. "
                     "Slot hit requires a violation and an exact witness slot among the reported failures. "
                     "The official evaluator exposes category verdicts only. Insufficient information and "
                     "execution errors are separate outcomes; errors do not count as explicit or conservative detections."}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=4, help="Concurrent independent LLM judge cases")
    ap.add_argument("--judges", nargs="+", choices=JUDGES, default=list(JUDGES))
    ap.add_argument("--prepare-only", action="store_true", help="Create the immutable common case file and stop")
    args = ap.parse_args()
    if args.workers < 1 or len(set(args.judges)) != len(args.judges):
        ap.error("workers must be positive and judges must be unique")
    db = TravelDB()
    split = ROOT / "data/splits/three_day_eval.json"
    tasks = json.loads(split.read_text())
    if len(tasks) != 40 or len({t["task_id"] for t in tasks}) != 40:
        raise ValueError("External evaluation requires the fixed 40 distinct eval trips")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    frozen_path, manifest_path = out / "frozen_cases.json", out / "manifest.json"
    with _exclusive_writer(out):
        modules = [p for folder in ("modules", "common", "contracts", "mocks") for p in (ROOT / folder).rglob("*.py")]
        sources = sorted([*modules, Path(__file__).resolve(), ROOT / "scripts/run_experiment.py"])
        fingerprint = digest("".join(f"{p.relative_to(ROOT)} {file_digest(p)}\n" for p in sources).encode())
        settings = {"source_sha256": fingerprint, "external_cases_sha256": file_digest(ROOT / "modules/d_harness/external_cases.py"),
                    "eval_split_sha256": file_digest(split), "task_rows_sha256": file_digest(ROOT / "data/travelplanner/validation.jsonl"),
                    "seed_config_sha256": file_digest(ROOT / "configs/full.yaml"), "db_sha256": file_digest(db.path),
                    "scorer": SCORER_VERSION, "model": "qwen3-8b", "temperature": 0, "thinking": False}
        model_config = dict(model="qwen3-8b", temperature=0, cache_dir=None, max_retries=0,
                            extra_body={"chat_template_kwargs": {"enable_thinking": False}})
        settings["endpoint_sha256"] = digest(LLMClient(**model_config).base_url.encode())
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text())
            if manifest["settings"] != settings or file_digest(frozen_path) != manifest["cases_sha256"]:
                raise ValueError("The frozen case file, code, data or model configuration changed; use another --out")
            frozen = json.loads(frozen_path.read_text())
        else:
            if (out / "checkpoints").exists():
                raise ValueError("Existing judge results have no matching manifest")
            frozen = prepare(tasks, load_rows(), db)
            if not frozen["cases"]:
                raise ValueError("No independently eligible cases")
            save(frozen_path, frozen)
            save(manifest_path, {"settings": settings, "cases_sha256": file_digest(frozen_path)})
        print(f"Frozen {len(frozen['cases'])} cases from {sum(s['included'] for s in frozen['seeds'])}/40 seeds.", flush=True)
        if args.prepare_only:
            return
        local = threading.local()
        def evaluate_pair(case, judge):
            checkpoint = out / "checkpoints" / judge / (case["case_id"] + ".json")
            if checkpoint.exists():
                record = json.loads(checkpoint.read_text())
                if (record["case_id"], record["judge"]) != (case["case_id"], judge):
                    raise ValueError(f"Invalid checkpoint: {checkpoint}")
                return
            if not hasattr(local, "llm"):
                local.llm = LLMClient(**model_config)
            if judge != "official" and not hasattr(local, judge):
                setattr(local, judge, build("validator", judge, db=db, llm=local.llm, thinking=False))
            record = score_case(case, judge, db, getattr(local, judge, None), local.llm)
            save(checkpoint, record)
        for judge in args.judges:
            (out / "checkpoints" / judge).mkdir(parents=True, exist_ok=True)
            # The upstream official loader temporarily changes CWD and owns module globals.
            if judge == "llm_judge":
                with ThreadPoolExecutor(max_workers=args.workers) as pool:
                    list(pool.map(lambda c: evaluate_pair(c, "llm_judge"), frozen["cases"]))
            else:
                for case in frozen["cases"]:
                    evaluate_pair(case, judge)
            print(f"{judge}: {len(frozen['cases'])} case records available.", flush=True)
        records = []
        for case in frozen["cases"]:
            for judge in JUDGES:
                ck = out / "checkpoints" / judge / (case["case_id"] + ".json")
                if ck.exists():
                    records.append(json.loads(ck.read_text()))
        _atomic(out / "records.jsonl", jsonl(records))
        summary = summarize(frozen, records)
        save(out / "summary.json", summary)
        print(f"{len(records)} judge records. Complete matrix: {summary['complete_three_judge_matrix']}.", flush=True)


if __name__ == "__main__":
    main()
