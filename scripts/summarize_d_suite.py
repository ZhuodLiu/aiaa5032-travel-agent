"""Summarize a frozen D eval suite directly from atomic, complete dialogue checkpoints.

    python scripts/summarize_d_suite.py --suite runs/d-suite --out runs/d-suite-report

Reports twice: all 40 eval trips and the 20 trips whose revision texts/operations match the
committed revisions_eval_20 scenarios. Missing dialogues stay missing. Pooled pairwise
comparisons match the repeat, trip and turn and bootstrap *base trips*, keeping repeats together.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from collections import Counter
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
COSTS = ("tool_calls", "llm_calls", "llm_tokens", "llm_cost_usd", "elapsed_s", "repair_rounds", "expansions")
CONDITIONS = ("model", "temperature", "endpoint_fingerprint", "source_hash", "task_data_hash",
              "scenarios_hash", "scorer_version", "db_bytes", "db_mtime_ns")
PRIMARY = ("initial_pass_rate", "revision_correct_rate", "requested_plan_pass_rate", "all_turns_correct_rate",
           "expected_clarification_accuracy", "unsafe_release_rate", "carried_predicate_recall")
METRICS = (*PRIMARY, *(f"mean_{key}" for key in COSTS), "mean_changed_slots_on_jointly_valid_revisions")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def divide(n, d):
    return n / d if d else None


def predicates(spec):
    return frozenset((c["type"], json.dumps(item, sort_keys=True, ensure_ascii=False))
                     for c in (spec or {}).get("constraints", []) if c["status"] == "active" and c["hard"]
                     for item in (c["value"] if c["type"] == "cuisine" else [c["value"]]))


def state_key(spec):
    if spec is None:
        return None
    return json.dumps(spec["trip"], sort_keys=True), predicates(spec), bool(spec["ambiguities"])


def prepare_states(block):
    previous = frozenset()
    for r in block:
        gold, pred = r["gold"]["gold_spec"], r["predicted_spec"]
        current = predicates(gold)
        r["_predicted_key"] = state_key(pred)
        r["_gold_key"] = state_key(gold)
        carried = current & previous
        # Old checkpoints can contain both full specs but predate the carry-over summary fields.
        r["gold"].setdefault("carried_gold_hard_predicates", len(carried))
        r["gold"].setdefault("omitted_carried_predicates_in_agent_state", sorted(carried - predicates(pred)))
        previous = current


def read_run(path, tasks, scenarios):
    manifest = read(path / "manifest.json")
    if not manifest["gold_score"] or not manifest["official"] or manifest["split"] != "three_day_eval.json":
        raise ValueError(f"{path} requires independently gold-scored full evaluation inputs")
    if manifest["scenarios_hash"] != fingerprint(scenarios):
        raise ValueError(f"{path}: annotated revisions differ from the full eval scenario file")
    ordered = manifest["selected_tasks"]
    if len(set(ordered)) != len(ordered) or not set(ordered) <= tasks.keys():
        raise ValueError(f"{path}: duplicate or unknown eval trip in manifest")
    blocks = {}
    for checkpoint in sorted((path / "checkpoints").glob("*.json")):
        block = read(checkpoint)
        task_id, repeat = block[0]["task_id"], block[0]["repeat"]
        if task_id not in ordered or repeat not in range(manifest["repeats"]):
            raise ValueError(f"{checkpoint}: unknown task or repeat")
        if checkpoint.name != f"r{repeat}-task{ordered.index(task_id) + 1:04d}.json":
            raise ValueError(f"{checkpoint}: filename does not match manifest position")
        expected = [(task_id, repeat, n) for n in range(1 + len(scenarios[task_id]))]
        actual = [(r["task_id"], r["repeat"], r["turn"]) for r in block]
        if actual != expected or (task_id, repeat) in blocks:
            raise ValueError(f"{checkpoint}: partial, duplicate or inconsistent dialogue")
        if (hashlib.sha1(block[0]["text"].encode()).hexdigest()[:10] != tasks[task_id]["query_sha1"]
                or [r["text"] for r in block[1:]] != [s["text"] for s in scenarios[task_id]]):
            raise ValueError(f"{checkpoint}: input text mismatch")
        prepare_states(block)
        blocks[(task_id, repeat)] = block
    return manifest, blocks


def unsafe(r):
    return r["outcome"] == "success" and (r["gold"]["status"] != "valid_plan" or r["verdict"] != "pass")


def summarize(blocks, expected):
    counts = Counter()
    gold_status, runtime_status, failed_checks, policy = Counter(), Counter(), Counter(), Counter()
    per_turn = {}
    for block in blocks:
        counts["dialogues"] += 1
        counts["all_turns_correct"] += all(r["gold"]["correct"] for r in block)
        for r in block:
            g = r["gold"]
            counts["turns"] += 1
            counts["unverified_releases"] += r["released_unverified"]
            counts["unsafe_releases"] += unsafe(r)
            counts["runtime_pass_gold_fail"] += r["valid"] and g["status"] != "valid_plan"
            counts["runtime_fail_gold_pass"] += not r["valid"] and g["status"] == "valid_plan"
            failed_checks.update(g["failed_checks"])
            runtime_status[r["outcome"]] += 1
            policy.update(r["policy"])
            for key in COSTS:
                counts[f"total_{key}"] += r[key]
            t = per_turn.setdefault(str(r["turn"]), {"correct": 0, "observed": 0})
            t["correct"] += g["correct"]
            t["observed"] += 1
            if r["turn"] == 0:
                counts["initial_correct"] += g["official_pass"]
                continue
            counts["revisions"] += 1
            counts["revision_predicted_gold_state_disagreements"] += r["_predicted_key"] != r["_gold_key"]
            counts["revision_correct"] += g["correct"]
            counts["expected_clarifications"] += g["expected_clarification"]
            counts["actual_clarifications"] += r["outcome"] == "clarify"
            counts["requested_plans"] += not g["expected_clarification"]
            counts["carried_predicates"] += g["carried_gold_hard_predicates"]
            counts["omitted_carried_predicates"] += len(g["omitted_carried_predicates_in_agent_state"])
            gold_status[g["status"]] += 1
            if g["status"] == "valid_plan":
                if g["changed_slots"] is not None:
                    counts["valid_edits_with_previous"] += 1
                    counts["changed_slots"] += len(g["changed_slots"])
                if g.get("cost") is not None:
                    counts["verified_itinerary_cost_usd"] += g["cost"]
                    counts["verified_itineraries_with_cost"] += 1
    flat = {k: counts[k] for k in ("dialogues", "all_turns_correct", "turns", "initial_correct", "revisions",
                                    "revision_correct", "expected_clarifications", "actual_clarifications",
                                    "requested_plans", "unverified_releases", "unsafe_releases", "runtime_pass_gold_fail",
                                    "revision_predicted_gold_state_disagreements",
                                    "runtime_fail_gold_pass", "carried_predicates", "omitted_carried_predicates",
                                    "valid_edits_with_previous", "changed_slots", "verified_itinerary_cost_usd",
                                    "verified_itineraries_with_cost")}
    flat.update(expected_dialogues=expected, missing_dialogues=expected - counts["dialogues"],
                all_turns_correct_rate=divide(counts["all_turns_correct"], counts["dialogues"]),
                initial_pass_rate=divide(counts["initial_correct"], counts["dialogues"]),
                revision_correct_rate=divide(counts["revision_correct"], counts["revisions"]),
                valid_revision_plans=gold_status["valid_plan"],
                requested_plan_pass_rate=divide(gold_status["valid_plan"], counts["requested_plans"]),
                correct_clarifications=gold_status["correct_clarification"],
                expected_clarification_accuracy=divide(gold_status["correct_clarification"], counts["expected_clarifications"]),
                carried_predicate_recall=divide(counts["carried_predicates"] - counts["omitted_carried_predicates"],
                                                counts["carried_predicates"]),
                mean_changed_slots_on_valid_revisions=divide(counts["changed_slots"], counts["valid_edits_with_previous"]),
                mean_verified_itinerary_cost_usd=divide(counts["verified_itinerary_cost_usd"],
                                                        counts["verified_itineraries_with_cost"]),
                revision_status=dict(gold_status), runtime_outcome=dict(runtime_status), failed_gold_checks=dict(failed_checks),
                policy=dict(policy), per_turn=per_turn)
    for k in COSTS:
        flat[f"total_{k}"] = counts[f"total_{k}"]
        flat[f"mean_{k}"] = divide(counts[f"total_{k}"], counts["turns"])
    return flat


def metric_counts(block, other):
    rev = block[1:]
    carry = sum(r["gold"]["carried_gold_hard_predicates"] for r in rev)
    omit = sum(len(r["gold"]["omitted_carried_predicates_in_agent_state"]) for r in rev)
    joint_edits = [len(r["gold"]["changed_slots"]) for r, s in zip(rev, other[1:], strict=True)
                   if all(x["gold"]["status"] == "valid_plan" and x["gold"]["changed_slots"] is not None for x in (r, s))]
    pairs = [
        (block[0]["gold"]["official_pass"], 1),
        (sum(r["gold"]["correct"] for r in rev), len(rev)),
        (sum(r["gold"]["status"] == "valid_plan" for r in rev), sum(not r["gold"]["expected_clarification"] for r in rev)),
        (all(r["gold"]["correct"] for r in block), 1),
        (sum(r["gold"]["status"] == "correct_clarification" for r in rev),
         sum(r["gold"]["expected_clarification"] for r in rev)),
        (sum(unsafe(r) for r in block), len(block)), (carry - omit, carry),
        *((sum(r[k] for r in block), len(block)) for k in COSTS), (sum(joint_edits), len(joint_edits)),
    ]
    return np.asarray(pairs, dtype=float)


def ratios(v):
    return np.divide(v[..., 0], v[..., 1], out=np.full(v.shape[:-1], np.nan), where=v[..., 1] != 0)


def matched(arm, ref, keys, seed, samples):
    """Ratio of summed numerators/denominators over matched observations. Resample base trips."""
    trips = sorted({task_id for task_id, _ in keys})
    if not trips:
        return [], []
    grouped = {t: np.zeros((2, len(METRICS), 2)) for t in trips}
    discord = []
    for task_id, rep in sorted(keys):
        a, b = arm[task_id, rep], ref[task_id, rep]
        grouped[task_id] += np.stack([metric_counts(a, b), metric_counts(b, a)])
        for r, s in zip(a, b, strict=True):
            different_pred = r["_predicted_key"] != s["_predicted_key"]
            different_gold = r["_gold_key"] != s["_gold_key"]
            if different_pred or different_gold or r["gold"]["status"] != s["gold"]["status"] or r["outcome"] != s["outcome"]:
                discord.append({"task_id": task_id, "repeat": rep, "turn": r["turn"],
                                "variant_status": r["gold"]["status"], "reference_status": s["gold"]["status"],
                                "variant_outcome": r["outcome"], "reference_outcome": s["outcome"],
                                "predicted_state_differs": different_pred, "gold_state_differs": different_gold,
                                "correct_delta": int(r["gold"]["correct"]) - int(s["gold"]["correct"])})
    values = np.stack(list(grouped.values()))
    totals = values.sum(axis=0)
    observed = ratios(totals)
    rng = np.random.default_rng(seed)
    weights = rng.multinomial(len(trips), np.full(len(trips), 1 / len(trips)), size=samples)
    bootstrap = ratios(np.einsum("bt,tamf->bamf", weights, values))
    diffs = bootstrap[:, 0, :] - bootstrap[:, 1, :]
    rows = []
    for j, m in enumerate(METRICS):
        draws = diffs[:, j]
        draws = draws[np.isfinite(draws)]
        interval = np.quantile(draws, [0.025, 0.975]).tolist() if len(trips) > 1 and len(draws) else [None, None]
        va, vb = (float(z) if np.isfinite(z) else None for z in observed[:, j])
        rows.append({"metric": m, "variant_value": va, "reference_value": vb,
                     "variant_numerator": totals[0, j, 0], "variant_denominator": totals[0, j, 1],
                     "reference_numerator": totals[1, j, 0], "reference_denominator": totals[1, j, 1],
                     "delta": va - vb if va is not None and vb is not None else None,
                     "ci_low": interval[0], "ci_high": interval[1], "finite_bootstrap_draws": len(draws)})
    return rows, discord


def stable_write(path, rows):
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        if path.suffix == ".json":
            json.dump(rows, f, indent=2, ensure_ascii=False, allow_nan=False)
            f.write("\n")
        else:
            minimum_fields = {
                "summaries": ["variant", "cohort", "repeat", "dialogues", "missing_dialogues"],
                "comparisons": ["variant", "reference", "cohort", "repeat_group", "metric", "delta", "ci_low", "ci_high"],
                "discordant_turns": ["variant", "reference", "cohort", "task_id", "repeat", "turn",
                                     "variant_status", "reference_status", "predicted_state_differs", "gold_state_differs"],
            }
            fields = list(dict.fromkeys([*minimum_fields[path.stem], *(k for r in rows for k in r)]))
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            for row in rows:
                writer.writerow({k: json.dumps(v, ensure_ascii=False, sort_keys=True) if isinstance(v, (dict, list))
                                 else v for k, v in row.items()})
    tmp.replace(path)


def build(suite, variants, samples, seed):
    tasks = {t["task_id"]: t for t in read(ROOT / "data/splits/three_day_eval.json")}
    scenarios = read(ROOT / "data/a_dialogues/eval_scenarios.json")
    subset = read(ROOT / "data/splits/revisions_eval_20.json")
    if set(scenarios) != tasks.keys() or any(scenarios.get(k) != v for k, v in subset.items()):
        raise ValueError("full/subset frozen scenarios do not agree")
    cohorts = {"full_40": set(tasks), "revisions_eval_20": set(subset)}
    runs, incomplete = {}, []
    for name in variants:
        path = suite / name
        if not (path / "manifest.json").is_file():
            incomplete.append(name)
            continue
        runs[name] = read_run(path, tasks, scenarios)
    report = {"state_comparison": "Trip frame, active hard predicates (split cuisines), and whether clarification "
                                   "is pending. Lock and exclusion bindings follow each arm's shown itinerary.",
              "source": str(suite), "bootstrap_draws": samples, "bootstrap_seed": seed,
              "uncertainty": "Paired percentile 95% intervals; base-trip cluster resampling retains all matched turns "
                             "and repeats. Ratios use their own denominators; edit differences use jointly valid plans. "
                             "Missing dialogues are excluded from point estimates and shown as missing.",
              "cost_units": "tool_calls, expansions and repair_rounds are per-turn harness counters; "
                            "llm_tokens and llm_cost_usd reflect charged requests and configured prices. "
                            "elapsed_s is summed per-turn wall time; verified_itinerary_cost_usd is simulated travel spend.",
              "missing_manifests": incomplete, "manifests": {k: v[0] for k, v in runs.items()},
              "cohorts": {k: sorted(v) for k, v in cohorts.items()}, "summaries": [], "comparisons": [],
              "discordant_turns": [], "incomparable": []}
    for name, (meta, blocks) in runs.items():
        for cohort, trips in cohorts.items():
            for rep in [*range(meta["repeats"]), "pooled"]:
                reps = range(meta["repeats"]) if rep == "pooled" else [rep]
                expected = {(t, r) for t in trips for r in reps}
                keys = expected.intersection(blocks)
                row = {"variant": name, "cohort": cohort, "repeat": rep, **summarize([blocks[k] for k in sorted(keys)],
                                                                                   len(expected)),
                       "missing_by_repeat": {str(r): sorted(t for t in trips if (t, r) not in blocks) for r in reps}}
                if rep == "pooled":
                    complete_ids = [t for t in trips if all((t, r) in blocks for r in reps)]
                    row["all_repeats_trips_observed"] = len(complete_ids)
                    row["all_repeats_dialogue_correct"] = sum(
                        all(row_["gold"]["correct"] for r in reps for row_ in blocks[t, r]) for t in complete_ids)
                    repeat_revisions = [[blocks[t, r][i]["gold"]["correct"] for r in reps]
                                        for t in complete_ids for i in range(1, 1 + len(scenarios[t]))]
                    row["all_repeats_revision_correct"] = sum(all(x) for x in repeat_revisions)
                    row["all_repeats_revision_denominator"] = len(repeat_revisions)
                report["summaries"].append(row)
    for name, (meta, blocks) in runs.items():
        for ref in ("hybrid", "rules"):
            if ref == name or ref not in runs:
                continue
            other_meta, other = runs[ref]
            different = [k for k in CONDITIONS if meta[k] != other_meta[k]]
            if different:
                report["incomparable"].append({"variant": name, "reference": ref, "different_fields": different})
                continue
            for cohort, trips in cohorts.items():
                shared_repeats = min(meta["repeats"], other_meta["repeats"])
                for rep in [*range(shared_repeats), "pooled"]:
                    repeats = range(shared_repeats) if rep == "pooled" else [rep]
                    expected = {(t, r) for t in trips for r in repeats}
                    keys = blocks.keys() & other.keys() & expected
                    info = {"variant": name, "reference": ref, "cohort": cohort, "repeat_group": rep,
                            "expected_matched_dialogues": len(expected), "matched_dialogues": len(keys),
                            "matched_base_trips": len({k[0] for k in keys})}
                    metrics, conflicts = matched(blocks, other, keys, seed, samples)
                    report["comparisons"].extend({**info, **item} for item in (metrics or [{"metric": None}]))
                    if rep == "pooled":  # each paired observation appears only once per cohort/comparison
                        report["discordant_turns"].extend({**info, **item} for item in conflicts)
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--suite", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--variants", nargs="+", help="default: union of prepared configs and started variants")
    ap.add_argument("--samples", type=int, default=5000)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    if args.samples < 1 or not args.suite.is_dir():
        ap.error("--samples must be positive and --suite must exist")
    names = args.variants or sorted({p.stem for p in (args.suite / "configs").glob("*.yaml")} |
                                    {p.parent.name for p in args.suite.glob("*/manifest.json")})
    if not names or len(set(names)) != len(names):
        ap.error("expected one or more distinct suite variants")
    report = build(args.suite.resolve(), names, args.samples, args.seed)
    args.out.mkdir(parents=True, exist_ok=True)
    for field in ("summaries", "comparisons", "discordant_turns"):
        stable_write(args.out / (field + ".csv"), report[field])
    stable_write(args.out / "suite.json", report)
    print(f"{len(report['manifests'])} variants, {len(report['summaries'])} summaries -> {args.out}")


if __name__ == "__main__":
    main()
