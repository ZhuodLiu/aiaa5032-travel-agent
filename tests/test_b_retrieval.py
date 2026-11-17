from common.config import load_config
from common.trace import read_trace
from contracts.schemas import Constraint, ExpansionTarget
from modules.b_retrieval import CandidateRetriever
from modules.d_harness import Harness


def test_budget_cut_expands_restaurants_and_keeps_hotel(mini_db, task, tmp_path):
    cfg = load_config("b_retrieval_mvp")
    cfg["params"]["retriever"]["k"] = 3
    task = {
        **task,
        "budget": 750,
        "query": "Plan a 3-day trip from Alpha to Beta for 2 people, budget $750.",
    }
    harness = Harness(cfg, db=mini_db, trace_dir=tmp_path, run_id="b-retrieval")
    session = harness.session("mini-budget-cut", meta={"task": task})

    initial = session.handle_turn(task["query"])
    assert initial.outcome == "success", initial.message
    assert initial.validation.recomputed_cost == 690
    hotel = initial.plan.day(1).accommodation
    before = session.state()["candidates"]
    restaurants = "restaurant:Beta"
    assert "restaurant_4" not in before.pools[restaurants].ids

    revised = session.handle_turn(
        "Cut the budget by 20%, but keep the hotel.",
        meta={"revision": [{"op": "scale_budget", "factor": 0.8}, {"op": "lock", "field": "accommodation"}]},
    )

    assert revised.outcome == "success", revised.message
    assert revised.validation.verdict == "pass"
    assert session.state()["spec"].budget() == 600
    assert revised.validation.recomputed_cost == 590
    assert revised.plan.day(1).accommodation == revised.plan.day(2).accommodation == hotel
    assert revised.changed_slots == ["day2.dinner"]
    assert revised.plan.day(2).dinner == "restaurant_4"

    events = [event for event in read_trace(session.trace_path) if event["kind"] == "expand"]
    assert len(events) == revised.budget.expansions == 1
    assert events[0]["data"]["broad"] is False
    assert events[0]["data"]["added"] == {restaurants: ["restaurant_4", "restaurant_1", "restaurant_5"]}
    after = session.state()["candidates"]
    assert after.pools[restaurants].exhausted
    assert after.constraint_version == session.state()["spec"].constraint_version


def test_retrieve_filters_hard_constraints_and_keeps_eligible_locks(mini_db, spec):
    spec.constraints.extend([
        Constraint(id="flight-ban", type="transportation", value="no flight"),
        Constraint(id="room-type", type="room_type", value="not shared room"),
        Constraint(id="smoking", type="house_rule", value="smoking"),
        Constraint(id="soft-room", type="room_type", value="entire room", hard=False),
        Constraint(id="cuisines", type="cuisine", value=["Chinese", "Italian"]),
        Constraint(id="exclude", type="exclude_entity", value="restaurant_3"),
        Constraint(id="lock", type="lock", value={"slot": "day2.dinner", "value": "restaurant_4"}),
    ])

    result = CandidateRetriever(mini_db).retrieve(spec, k=2)

    assert result.pools["flight:out"].ids == result.pools["flight:back"].ids == []
    assert result.pools["flight:out"].exhausted
    assert result.pools["accommodation:Beta"].ids == ["accommodation_1"]
    restaurants = result.pools["restaurant:Beta"]
    assert restaurants.ids == ["restaurant_0", "restaurant_2", "restaurant_4"]
    assert restaurants.total_matching == 5
    assert not restaurants.exhausted


def test_price_hint_limits_additions_without_marking_pool_exhausted(mini_db, spec):
    retriever = CandidateRetriever(mini_db)
    initial = retriever.retrieve(spec, k=3)
    key = "restaurant:Beta"
    cheap = ExpansionTarget(pool_key=key, reason="budget", hint={"max_price": 15}, k=1)
    original = initial.model_dump()

    partial = retriever.expand(spec, initial, [cheap, cheap, cheap])

    assert initial.model_dump() == original
    assert [record.added_ids for record in partial.expansions] == [["restaurant_4"], ["restaurant_1"], []]
    assert not partial.pools[key].exhausted
    assert partial.pools[key].total_matching == 6
    assert partial.pools["accommodation:Beta"] == initial.pools["accommodation:Beta"]

    spec.constraint_version += 1
    spec.constraints.append(Constraint(id="exclude", type="exclude_entity", value="restaurant_3"))
    finished = retriever.expand(spec, partial, [ExpansionTarget(pool_key=key, reason="budget", k=10)])

    assert finished.constraint_version == spec.constraint_version
    assert finished.candidate_version == partial.candidate_version + 1
    assert finished.expansions[-1].added_ids == ["restaurant_5"]
    assert "restaurant_3" not in finished.pools[key].ids
    assert len(finished.pools[key].ids) == finished.pools[key].total_matching == 5
    assert finished.pools[key].exhausted
