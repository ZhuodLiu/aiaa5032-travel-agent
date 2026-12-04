from types import SimpleNamespace

import pytest

from scripts.d_unsat_controls import classify, lower_bound, request, summary, verify_nonnegative_prices


def test_budget_bound_relaxes_modes_and_dates(mini_db, task):
    verify_nonnegative_prices(mini_db)
    bound = lower_bound(mini_db, task)
    assert bound["transport_lower_bound"] == 50  # two direct self-drives for party of two
    assert bound["infeasible_budget"] == 25 < bound["transport_lower_bound"]
    assert bound["legs"][1]["cheapest_flight_id"] == "F0000004"  # day 2, earlier than return date
    assert bound["legs"][1]["costs_by_mode"] == {"flight": 100, "self-driving": 25, "taxi": 500}
    assert bound["nightly_lodging_lower_bound"] == 60  # includes hotels ruled out by minimum stay
    low = request(task, 50)
    high = request(task, 1000)
    assert low["query"].replace("$50", "$1,000") == high["query"]
    assert low["budget"] == 50 and high["budget"] == 1000


def test_invalid_price_invalidates_certificate():
    class NegativePrices:
        def query(self, sql):
            return [{"x": 1}] if "avg_cost < 0" in sql else []
    with pytest.raises(ValueError, match="negative"):
        verify_nonnegative_prices(NegativePrices())


def test_classification_retains_scopes_and_false_proofs():
    false_proof = SimpleNamespace(outcome="failure", extras={"kind": "infeasible", "proved": True})
    bounded = SimpleNamespace(outcome="failure", extras={"kind": "infeasible", "proved": False})
    release = SimpleNamespace(outcome="success", extras={})
    no_plan = {"passed": False}
    rows = []
    for truth, result, check in [("feasible", false_proof, no_plan), ("infeasible", bounded, no_plan),
                                 ("infeasible", release, {"passed": False}), ("feasible", release, {"passed": True})]:
        rows.append({"truth": truth, "gold_request_matches_parsed_state": True, **classify(truth, result, check, True)})
    tally = summary(rows)
    assert tally["infeasible_detected_global_claims"] == 0
    assert tally["infeasible_detected_scoped_only"] == tally["false_global_claims_on_feasible"] == 1
    assert tally["infeasible_erroneous_releases"] == tally["feasible_valid_releases"] == 1
    assert classify("infeasible", false_proof, no_plan, False)["response_class"] == "proof_claim_wrong_request"


def test_proof_checks_database_ids_even_if_pool_labels_claim_exhaustion(mini_db, spec):
    from scripts.d_unsat_controls import proof_evidence

    db = mini_db
    t = spec.trip
    expected = {
        "flight:out": db.flights(t.org, t.dest, t.dates[0]),
        "flight:back": db.flights(t.dest, t.org, t.dates[-1]),
        f"restaurant:{t.dest}": db.restaurants(t.dest),
        f"attraction:{t.dest}": db.attractions(t.dest),
        f"accommodation:{t.dest}": [r for r in db.accommodations(t.dest) if r["min_nights"] <= 2],
    }
    pools = {k: SimpleNamespace(ids=[row["id"] for row in rows], exhausted=True) for k, rows in expected.items()}
    candidates = SimpleNamespace(task_id=spec.task_id, constraint_version=spec.constraint_version, pools=pools)
    state = {"candidates": candidates,
             "solve": SimpleNamespace(status="infeasible", scope=SimpleNamespace(level=0, frozen_slots=[]))}
    h = SimpleNamespace(db=db, c=SimpleNamespace(capabilities=SimpleNamespace(exact=True)))
    session = SimpleNamespace(state=lambda: state)
    assert proof_evidence(h, session, spec)["proof_supported"]
    pools["flight:out"].ids.pop()
    assert not proof_evidence(h, session, spec)["proof_supported"]
