"""Replay a revised reference validator on already released plans and an immutable blind challenge set."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from common.db import TravelDB
from contracts.schemas import Plan, RequestSpec
from modules.d_harness.validator import ReferenceValidator

ROOT = Path(__file__).resolve().parents[1]
VERDICTS = {"pass", "violation", "insufficient_info", "error"}


def read_jsonl(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def validate(validator, task_id, raw_spec, raw_plan, raw_previous, turn=None):
    try:
        spec = RequestSpec.model_validate(raw_spec)
        plan = Plan.model_validate(raw_plan)
        previous = Plan.model_validate(raw_previous) if raw_previous is not None else None
        if any(v.task_id != task_id for v in (spec, plan, previous) if v is not None):
            raise ValueError("archived task and payload task identifiers differ")
        if turn is not None and spec.turn != turn:
            raise ValueError("archived predicted constraint state is from another turn")
        report = validator.validate(spec, plan, previous)
        return {"verdict": report.verdict, "error": None, "cost": report.recomputed_cost,
                "failed_checks": sorted({c.check for c in report.failures()}),
                "slots": sorted({c.slot for c in report.failures() if c.slot}),
                "issues": [c.model_dump(mode="json") for c in report.checks if c.status != "pass"]}
    except Exception as exc:
        return {"verdict": "error", "error": f"{type(exc).__name__}: {exc}",
                "failed_checks": [], "slots": [], "issues": []}


def transitions(records):
    pairs = Counter((r["old_verdict"], r["new"]["verdict"]) for r in records)
    return {"n_compared": len(records),
            "old_verdicts": dict(Counter(r["old_verdict"] for r in records)),
            "new_verdicts": dict(Counter(r["new"]["verdict"] for r in records)),
            "paired_transitions": {f"{a}->{b}": n for (a, b), n in sorted(pairs.items())},
            "previously_pass_now_violation": pairs["pass", "violation"],
            "previously_pass_now_insufficient": pairs["pass", "insufficient_info"],
            "new_violations": sum(n for (a, b), n in pairs.items() if b == "violation" and a != b),
            "new_passes": sum(n for (a, b), n in pairs.items() if b == "pass" and a != b),
            "new_errors": sum(n for (a, b), n in pairs.items() if b == "error" and a != b),
            "new_failed_check_counts": dict(Counter(c for r in records for c in r["added_failed_checks"]))}


def natural_results(path, validator):
    dialogues = defaultdict(list)
    for r in read_jsonl(path):
        dialogues[(r["task_id"], r["repeat"])].append(r)
    released, all_outcomes = [], Counter()
    for (tid, repeat), block in sorted(dialogues.items()):
        shown = shown_turn = None
        for turn, r in enumerate(sorted(block, key=lambda x: x["turn"])):
            if r["turn"] != turn:
                raise ValueError(f"duplicate or missing input turn at {path}:{tid}/{repeat}/{turn}")
            all_outcomes[r["outcome"]] += 1
            if r["outcome"] != "success":
                continue
            old = r.get("verdict") or "unrecorded"
            if old not in VERDICTS | {"unrecorded"}:
                raise ValueError(f"unknown archived verdict {old}")
            if r.get("returned_plan") is None:
                raise ValueError(f"released plan missing from archive at {path}:{tid}/{repeat}/{turn}")
            if "previous_shown_turn" in (gold := r.get("gold") or {}) and gold["previous_shown_turn"] != shown_turn:
                raise ValueError(f"previous shown plan disagrees with archive for {tid}/{repeat}/{turn}")
            checked = validate(validator, tid, r.get("predicted_spec"), r["returned_plan"], shown, turn)
            original_checks = r.get("failed_checks") or []
            released.append({"variant": path.parent.name, "task_id": tid, "repeat": repeat, "turn": turn,
                             "previous_shown_turn": shown_turn, "original_trace": r.get("trace"),
                             "original_gold_status": gold.get("status"),
                             "old_verdict": old, "old_failed_checks": original_checks, "new": checked,
                             "added_failed_checks": sorted(set(checked["failed_checks"]) - set(original_checks)),
                             "removed_failed_checks": sorted(set(original_checks) - set(checked["failed_checks"]))})
            # Even a released plan deemed invalid becomes the referent for the next user turn.
            shown, shown_turn = r["returned_plan"], turn
    metadata = {}
    manifest = path.parent / "manifest.json"
    if manifest.is_file():
        data = json.loads(manifest.read_text())
        metadata = {k: data.get(k) for k in ("code_commit", "config", "config_hash", "source_hash", "modules", "db_bytes", "db_mtime_ns")}
    return released, {"input_turns": sum(all_outcomes.values()), "outcomes": dict(all_outcomes),
                      "source_sha256": sha256(path), "source_manifest": metadata, **transitions(released)}


def error_class(expected, verdict):
    if verdict == "error":
        return "execution_error"
    if verdict == "insufficient_info":
        return "insufficient_on_" + ("fault" if expected == "violation" else "control")
    if expected == "violation":
        return "detected" if verdict == "violation" else "false_accept"
    return "clean_pass" if verdict == "pass" else "false_alarm"


def blind_results(directory, validator):
    cases_path, records_path = directory / "frozen_cases.json", directory / "records.jsonl"
    case_hash = sha256(cases_path)
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}
    if "cases_sha256" in manifest and manifest["cases_sha256"] != case_hash:
        raise ValueError("blind manifest does not match the frozen cases")
    cases = json.loads(cases_path.read_text())["cases"]
    originals = [r for r in read_jsonl(records_path) if r["judge"] == "reference"]
    old_by_id = {r["case_id"]: r for r in originals}
    ids = {c["case_id"] for c in cases}
    if not ids or len(ids) != len(cases) or len(old_by_id) != len(originals) or ids != old_by_id.keys():
        raise ValueError("each frozen case needs exactly one archived reference record")
    records = []
    for c in cases:
        old = old_by_id[c["case_id"]]
        if (old["family"], old["task_id"], old["expected"], old["witness"]) != (
                c["name"], c["task_id"], c["expected"], c["witness"]):
            raise ValueError(f"archived reference record does not match frozen case {c['case_id']}")
        ov = old["verdict"]
        if ov not in VERDICTS or c["expected"] not in ("violation", "pass"):
            raise ValueError("unrecognized archived blind label or verdict")
        new = validate(validator, c["task_id"], c["spec"], c["plan"], None)
        slot = c["witness"].get("slot") if c["expected"] == "violation" else None
        old_slots = old["slots"] or []
        old_checks = sorted({item["check"] for item in (old.get("raw") or {}).get("checks", [])
                             if item["status"] == "fail"})
        records.append({"case_id": c["case_id"], "task_id": c["task_id"], "family": c["name"],
                        "expected": c["expected"], "witness": c["witness"], "witness_slot": slot,
                        "old_verdict": ov, "old_slots": old_slots, "old_error": old.get("error"),
                        "new": new, "old_failed_checks": old_checks,
                        "added_failed_checks": sorted(set(new["failed_checks"]) - set(old_checks)),
                        "old_error_class": error_class(c["expected"], ov),
                        "new_error_class": error_class(c["expected"], new["verdict"]),
                        "old_slot_hit": (ov == "violation" and slot in old_slots) if slot else None,
                        "new_slot_hit": (new["verdict"] == "violation" and slot in new["slots"]) if slot else None})
    def metrics(group):
        with_slot = [r for r in group if r["witness_slot"]]
        return {**transitions(group), "expected": dict(Counter(r["expected"] for r in group)),
                "old_error_classes": dict(Counter(r["old_error_class"] for r in group)),
                "new_error_classes": dict(Counter(r["new_error_class"] for r in group)),
                "error_class_transitions": dict(Counter(f"{r['old_error_class']}->{r['new_error_class']}" for r in group)),
                "witness_slot_faults": len(with_slot), "old_slot_hits": sum(r["old_slot_hit"] for r in with_slot),
                "new_slot_hits": sum(r["new_slot_hit"] for r in with_slot)}
    families = defaultdict(list)
    for r in records:
        families[r["family"]].append(r)
    return records, {"frozen_cases_sha256": case_hash, "source_records_sha256": sha256(records_path),
                     "source_manifest": manifest, "overall": metrics(records),
                     "by_family": {family: metrics(group) for family, group in families.items()}}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--matrix", type=Path, required=True, help="root containing one <variant>/results.jsonl per group")
    ap.add_argument("--external", type=Path, required=True, help="original blind run directory")
    ap.add_argument("--out", type=Path, required=True, help="report JSON, or a directory for revalidation.json")
    args = ap.parse_args()
    out = args.out if args.out.suffix.lower() == ".json" else args.out / "revalidation.json"
    inputs = sorted(args.matrix.glob("*/results.jsonl"))
    if not inputs:
        raise ValueError("matrix has no variant results.jsonl files")
    sources = [p.parent / name for p in inputs for name in ("results.jsonl", "manifest.json", "summary.json")]
    sources.extend(args.external / name for name in ("frozen_cases.json", "records.jsonl", "manifest.json", "summary.json"))
    if out.resolve() in {p.resolve() for p in sources}:
        raise ValueError("report destination collides with a source artifact")
    db = TravelDB()
    validator = ReferenceValidator(db)
    groups, released = {}, []
    for path in inputs:
        records, groups[path.parent.name] = natural_results(path, validator)
        released.extend(records)
    blind, blind_summary = blind_results(args.external, validator)
    db_hash = sha256(db.path)
    frozen_db = blind_summary["source_manifest"].get("settings", {}).get("db_sha256")
    if frozen_db and db_hash != frozen_db:
        raise ValueError("reference database differs from original blind-run manifest")
    git = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, check=True, text=True, capture_output=True)
    report = {"protocol": "fixed-output-reference-revalidation-v1", "replay_code_commit": git.stdout.strip(),
              "validator_sha256": sha256(ROOT / "modules/d_harness/validator.py"), "database_sha256": db_hash,
              "scope": "Paired offline validator decisions on the same archived releases and frozen cases. "
                       "Archived independent outcome scores remain the original observations. No replanning, "
                       "release-policy intervention, or modification of source labels occurs.",
              "natural": {"groups": groups, "n_groups": len(groups), "overall": transitions(released), "records": released},
              "blind": {**blind_summary, "records": blind}}
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary = out.with_suffix(out.suffix + ".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(out)
    print(f"{len(groups)} groups, {len(released)} released plans, {len(blind)} frozen cases -> {out}")


if __name__ == "__main__":
    main()
