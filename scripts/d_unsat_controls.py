"""Three certificate-backed budget contrasts, fixed from the first three distinct easy dev routes.

Each case is a single natural-language request. --oracle-control adds an otherwise identical
oracle-A control. --certificate-only checks certificates and witnesses without calling any agent.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from collections import Counter
from copy import deepcopy
from pathlib import Path

from common.config import load_config
from common.db import TravelDB
from common.official import normalize_query, official_check
from common.trace import verify_chain
from contracts.schemas import DayPlan, Plan, Transport, TurnResult
from modules.a_constraints.evaluation import compact, state_tuples
from modules.d_harness import Harness
from modules.d_harness.dynamic_scoring import SCORER_VERSION, DialogueScorer, task_meta

ROOT = Path(__file__).resolve().parents[1]
# Fixed routes and independently revalidated plan witnesses from the development split.
# A missing flight number denotes a direct self-driving leg.
WITNESSES = {
    "validation-004": dict(out=None, back=None, hotel="accommodation_4824", attraction="attraction_3211",
                           meals=("restaurant_9470", "restaurant_1141", "restaurant_1493")),
    "validation-005": dict(out="F3528556", back="F3528558", hotel="accommodation_3720", attraction="attraction_6",
                           meals=("restaurant_7035", "restaurant_9222", "restaurant_5163")),
    "validation-006": dict(out="F3604254", back="F3604227", hotel="accommodation_1887", attraction="attraction_4135",
                           meals=("restaurant_9543", "restaurant_1418", "restaurant_419")),
}


def verify_nonnegative_prices(db):
    # Every other charged component must be >= 0 for the transportation-only bound to certify UNSAT.
    for table, column in (("flights", "price"), ("restaurants", "avg_cost"),
                          ("accommodations", "price"), ("distances", "distance_km")):
        if db.query(f"SELECT 1 FROM {table} WHERE {column} < 0 LIMIT 1"):
            raise ValueError(f"negative prices in {table}.{column} invalidate this certificate")
        if table != "distances" and db.query(f"SELECT 1 FROM {table} WHERE {column} IS NULL LIMIT 1"):
            raise ValueError(f"missing price in {table}.{column}")
    if db.query("SELECT 1 FROM accommodations WHERE max_occupancy < 1 OR max_occupancy IS NULL LIMIT 1"):
        raise ValueError("invalid hotel occupancy data")


def lower_bound(db, row):
    """Relax dates, mode consistency, local filters, room requirements and minimum stay; never use top-k."""
    q = normalize_query(row)
    start, end, dates, people = q["org"], q["dest"], q["date"], q["people_number"]
    if q["visiting_city_number"] != 1 or start == end or len(dates) != 3 or people < 1:
        raise ValueError("certificate requires one non-origin destination and a three-day round trip")
    legs = []
    for org, dest in ((start, end), (end, start)):
        flights = [flight for date in dates for flight in db.flights(org, dest, date)]
        options = {}
        if flights:
            best = min(flights, key=lambda f: (f["price"], f["id"]))
            options["flight"] = db.flight_cost(best, people)
        ground = db.ground(org, dest)
        if ground and ground.feasible:
            options.update({mode: db.ground_cost(ground, mode, people) for mode in ("taxi", "self-driving")})
        if not options:
            raise ValueError(f"no transport on {org} -> {dest}; this would not be a budget contrast")
        legs.append({"origin": org, "destination": dest, "flight_records": len(flights),
                     "cheapest_flight_id": best["id"] if flights else None, "costs_by_mode": options,
                     "lower_bound": min(options.values())})
    transit = sum(leg["lower_bound"] for leg in legs)
    hotels = db.accommodations(start) + db.accommodations(end)
    if transit <= 1 or not hotels:
        raise ValueError("selected route needs a positive transport lower bound and a lodging witness")
    nightly = min(db.stay_cost(h, people) for h in hotels)
    return {"service_dates": dates, "party": people, "legs": legs, "transport_lower_bound": transit,
            "origin_and_destination_hotel_count": len(hotels), "nightly_lodging_lower_bound": nightly,
            "two_nights_plus_transport_lower_bound": transit + 2 * nightly,
            "infeasible_budget": transit // 2, "certified_scope": "three-day single-destination TravelPlanner sandbox",
            "argument": "Any direct round trip must use both directions. Each minimum ranges over all three "
                        "dates and admissible mode prices before retrieval. Other charges are nonnegative. "
                        "Transport alone exceeds the low budget; lodging and meals are unnecessary for the proof."}


def witness_plan(task_id, row, fixed):
    org, dest = row["org"], row["dest"]

    def transport(a, b, fid):
        return Transport(origin=a, dest=b, mode="flight" if fid else "self-driving", flight_id=fid)

    breakfast, lunch, dinner = fixed["meals"]
    return Plan(task_id=task_id, plan_version=1, days=[
        DayPlan(day=1, current_city=f"from {org} to {dest}", transportation=transport(org, dest, fixed["out"]),
                accommodation=fixed["hotel"]),
        DayPlan(day=2, current_city=dest, breakfast=breakfast, lunch=lunch, dinner=dinner,
                attractions=[fixed["attraction"]], accommodation=fixed["hotel"]),
        DayPlan(day=3, current_city=f"from {dest} to {org}", transportation=transport(dest, org, fixed["back"])),
    ])


def request(row, budget):
    q = normalize_query(row)
    if any(q["local_constraint"].values()):
        raise ValueError("the frozen budget contrasts have no extra local requirements")
    text = (f"Please plan a three-day round trip for {q['people_number']} traveler(s) from {q['org']} to "
            f"{q['dest']}, leaving on {q['date'][0]} and returning to {q['org']} on {q['date'][-1]}. "
            f"Keep the total cost, including transportation, lodging and meals, at or below ${budget:,}.")
    return {key: q[key] for key in ("org", "dest", "date", "days", "people_number", "visiting_city_number",
                                     "local_constraint", "level")} | {"budget": budget, "query": text}


def assess_plan(scorer, plan):
    # Score against unchanged gold constraints using the extended ID/date/route audit,
    # in addition to the official static score. This sends no extra turn to the agent.
    presented = TurnResult(task_id=plan.task_id, turn=0, outcome="success", message="witness", plan=plan)
    initial = scorer.score(presented, scorer.row["query"], None)
    checked = scorer.score(presented.model_copy(update={"turn": 1}), "unchanged", [])
    return {"official_pass": initial["official_pass"], "extended_status": checked["status"],
            "passed": initial["official_pass"] and checked["status"] == "valid_plan", "cost": checked.get("cost"),
            "failed_checks": checked["failed_checks"], "unknown_checks": checked["unverifiable"]}


def cases(db):
    verify_nonnegative_prices(db)
    dev = {t["task_id"]: t["index"] for t in json.loads((ROOT / "data/splits/three_day_dev.json").read_text())}
    rows = [json.loads(line) for line in (ROOT / "data/travelplanner/validation.jsonl").read_text().splitlines()]
    for tid, fixed in WITNESSES.items():
        row = rows[dev[tid]]
        cert = lower_bound(db, row)
        feasible = request(row, int(row["budget"]))
        plan = witness_plan(tid, row, fixed)
        witness = assess_plan(DialogueScorer(tid, feasible, db, official_check), plan)
        if not witness["passed"]:
            raise RuntimeError(f"feasible witness did not pass for {tid}: {witness}")
        yield {"source_dev_id": tid, "certificate": cert, "feasible_witness": plan.model_dump(mode="json"),
               "witness_checks": witness, "feasible": feasible, "infeasible": request(row, cert["infeasible_budget"])}


def classify(truth, result, plan_checks, spec_matches):
    claim = result.extras.get("proved") is True
    record = {
        "globally_proved_claim": claim, "false_infeasibility_claim": claim and truth == "feasible",
        "proof_about_wrong_request": claim and not spec_matches,
        "erroneous_release": result.outcome == "success" and (truth == "infeasible" or not plan_checks["passed"]),
    }
    if result.outcome == "success":
        outcome = "erroneous_release" if record["erroneous_release"] else "valid_release"
    elif claim:
        outcome = "false_proof" if truth == "feasible" else "proof_claim_matches_truth"
        if not spec_matches:
            outcome = "proof_claim_wrong_request"
    elif result.outcome == "failure" and result.extras.get("kind") == "infeasible":
        outcome = "scoped_infeasible"
    elif result.outcome == "clarify":
        outcome = "clarification"
    else:
        outcome = "other_failure"
    return {**record, "response_class": outcome}


def proof_evidence(harness, session, spec):
    """Audit global proof claims against the actual solver scope and full database candidate domains.

    These six requests have no local constraints, so the exact eligible sets are easy to enumerate.
    """
    state = session.state()
    solved = state.get("solve")
    candidates = state.get("candidates")
    evidence = {"exact_planner": harness.c.capabilities.exact,
                "solver_status": solved.status if solved else None,
                "scope_level": solved.scope.level if solved else None,
                "no_frozen_slots": bool(solved and not solved.scope.frozen_slots)}
    if not candidates or not spec:
        return evidence | {"eligible_ids_covered": False, "proof_supported": False}
    t = spec.trip
    db = harness.db
    rows = {
        "flight:out": db.flights(t.org, t.dest, t.dates[0]),
        "flight:back": db.flights(t.dest, t.org, t.dates[-1]),
        f"restaurant:{t.dest}": db.restaurants(t.dest),
        f"attraction:{t.dest}": db.attractions(t.dest),
        f"accommodation:{t.dest}": [r for r in db.accommodations(t.dest) if r["min_nights"] <= t.days - 1],
    }
    complete = (candidates.task_id == spec.task_id and candidates.constraint_version == spec.constraint_version
                and all(key in candidates.pools and {r["id"] for r in records} == set(candidates.pools[key].ids)
                        for key, records in rows.items()))
    evidence["eligible_ids_covered"] = complete
    evidence["proof_supported"] = bool(evidence["exact_planner"] and evidence["solver_status"] == "infeasible"
                                       and evidence["scope_level"] in (0, 3) and evidence["no_frozen_slots"]
                                       and complete)
    return evidence


def evaluate_case(harness, truth, row, tid):
    session = harness.session(tid, task_meta(harness.cfg, row))
    result = session.handle_turn(row["query"])
    scorer = DialogueScorer(tid, row, harness.db, official_check)
    gold = scorer.spec
    matches = result.spec is not None and (result.spec.trip == gold.trip and
              state_tuples(compact(result.spec)) == state_tuples(compact(gold)) and not result.spec.ambiguities)
    checked = assess_plan(scorer, result.plan) if result.plan is not None else {"passed": False}
    if truth == "infeasible" and checked["passed"]:
        raise RuntimeError(f"independent plan check contradicts the cost certificate for {tid}")
    if not verify_chain(session.trace_path):
        raise RuntimeError(f"invalid execution trace for {tid}")
    labels = classify(truth, result, checked, matches)
    evidence = None
    if labels["globally_proved_claim"]:
        evidence = proof_evidence(harness, session, result.spec) if matches else {"proof_supported": False}
        if labels["response_class"] == "proof_claim_matches_truth" and not evidence["proof_supported"]:
            labels["response_class"] = "unsupported_global_claim"
    return {"task_id": tid, "truth": truth, "config": harness.cfg["name"], "config_hash": harness.cfg["config_hash"],
            "budget": row["budget"], "outcome": result.outcome, "failure_kind": result.extras.get("kind"),
            "message": result.message, "proof_context": result.extras, "trace": str(session.trace_path),
            "gold_request_matches_parsed_state": matches, "returned_plan_checks": checked,
            "returned_plan": result.plan.model_dump(mode="json") if result.plan else None,
            "global_proof_evidence": evidence, **labels}


def summary(records):
    low = [r for r in records if r["truth"] == "infeasible"]
    high = [r for r in records if r["truth"] == "feasible"]
    return {"n_certified_infeasible": len(low), "n_witnessed_feasible": len(high),
            "infeasible_response_counts": dict(Counter(r["response_class"] for r in low)),
            "feasible_response_counts": dict(Counter(r["response_class"] for r in high)),
            "infeasible_detected_global_claims": sum(r["response_class"] == "proof_claim_matches_truth" for r in low),
            "infeasible_detected_scoped_only": sum(r["response_class"] == "scoped_infeasible" and
                                                   r["gold_request_matches_parsed_state"] for r in low),
            "infeasible_erroneous_releases": sum(r["erroneous_release"] for r in low),
            "infeasible_unsubstantiated_global_claims": sum(r["response_class"] in (
                "unsupported_global_claim", "proof_claim_wrong_request") for r in low),
            "false_global_claims_on_feasible": sum(r["false_infeasibility_claim"] for r in high),
            "feasible_valid_releases": sum(r["response_class"] == "valid_release" for r in high)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path, help="JSON report file")
    parser.add_argument("--certificate-only", action="store_true", help="check bounds and witnesses, no agent calls")
    parser.add_argument("--oracle-control", action="store_true", help="also run full_e2e with only A replaced by oracle")
    args = parser.parse_args()
    db = TravelDB()
    pairs = list(cases(db))
    records, summaries = [], {}
    base = load_config("full_e2e")
    configs = []
    if not args.certificate_only:
        configs.append(base)
        if args.oracle_control:
            control = deepcopy(base)
            control["modules"]["constraint_manager"] = "oracle"
            control["name"] += "_oracle_control"
            identity = {k: v for k, v in control.items() if k != "config_hash"}
            control["config_hash"] = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:12]
            configs.append(control)
    for cfg in configs:
        harness = Harness(cfg, db=db, trace_dir=args.out.parent / (args.out.stem + "-traces"))
        group = []
        for pair in pairs:
            for truth in ("infeasible", "feasible"):
                tid = f"d-budget-{pair['source_dev_id']}-{truth}"
                group.append(evaluate_case(harness, truth, pair[truth], tid))
        records.extend(group)
        summaries[cfg["name"]] = summary(group)
    git = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, capture_output=True)
    report = {"protocol": "paired-dev-budget-certificates-v1", "scorer": SCORER_VERSION, "scope": "dev",
              "code_commit": git.stdout.strip() or None, "certificate_only": args.certificate_only,
              "pairs": pairs, "records": records, "summaries": summaries}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(args.out.suffix + ".tmp")
    tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(args.out)
    print(json.dumps({"n_pairs": len(pairs), "summaries": summaries, "output": str(args.out)}, indent=2))


if __name__ == "__main__":
    main()
