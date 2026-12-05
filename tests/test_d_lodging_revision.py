import pytest

from contracts.schemas import (
    Constraint,
    ConstraintDelta,
    ConstraintUpdate,
    DayPlan,
    Plan,
    RequestSpec,
    TripFrame,
)
from modules.d_harness.lodging_revision import recover_lodging_revision


@pytest.fixture
def lodging():
    previous = RequestSpec(
        task_id="dev",
        turn=1,
        constraint_version=1,
        trip=TripFrame(
            org="A", dest="B", days=3, dates=["2030-01-01", "2030-01-02", "2030-01-03"], people_number=2
        ),
        constraints=[
            Constraint(id="c1", type="budget", value=1234),
            Constraint(id="c2", type="house_rule", value="pets"),
        ],
    )
    # Model proposed the wrong amount and scope. Recovery must derive the cap from the text.
    proposal = ConstraintUpdate(
        spec=previous.model_copy(deep=True), delta=ConstraintDelta(), extras={"cost": {"llm_calls": 1}}
    )
    proposal.spec.constraints[0].value = 777
    proposal.spec.turn = 2
    plan = Plan(
        task_id="dev",
        plan_version=1,
        days=[
            DayPlan(day=i, current_city="B", accommodation="accommodation_99" if i < 3 else None)
            for i in (1, 2, 3)
        ],
    )
    return previous, proposal, plan


@pytest.mark.parametrize(
    ("text", "cap"),
    [
        ("三天的行程先不改", None),
        ("两晚住宿加起来最多 315 美元。请按这个总额安排，其他开销照旧。", 315),
        ("请把预算改成315美元。", None),
        ("Cap the total hotel budget at $1,250. Leave other costs unchanged.", 1250),
        ("The combined lodging cost for the whole stay must not exceed 380 dollars.", 380),
        ("Spend at most $330 on accommodation for both nights.", 330),
        ("全程酒店费合计不得超过 280 美元。", 280),
        ("The total accommodation budget is $200 per night.", None),
        ("Cap the total hotel budget at $190 if flights are cheap.", None),
        ("Cap the total hotel budget at $1,250 and replace the dinner.", None),
        ("Cap the total hotel budget at $1,250 and set the total hotel budget to $900.", None),
        ("两晚住宿加起来最多260欧元。", None),
        ("住宿总预算最多250美元，但第一晚还是只住原来的。", None),
        ("The total hotel cap is $99.50.", None),
    ],
)
def test_lodging_cost_is_scoped(lodging, text, cap):
    previous, proposal, plan = lodging
    result = recover_lodging_revision(text, previous, proposal, plan)
    if cap is None:
        assert result is None
        return
    assert result.spec.lodging_budget() == cap and result.spec.budget() == 1234
    assert result.spec.turn == 2 and result.extras["cost"] == proposal.extras["cost"]
    assert result.spec.active("house_rule") == previous.active("house_rule")
    assert all(op["source"] in text for op in result.extras["ops"])
    assert previous.lodging_budget() is None


@pytest.mark.parametrize(
    "text",
    [
        "The two nights are at the same hotel. Please switch both nights to another property and stay in one place for the whole stay.",
        "Book a different hotel for both nights.",
        "请把这两晚的住宿统一换到另一家酒店，两晚都住在同一家酒店。",
    ],
)
def test_bind_previous_hotel(lodging, text):
    p, a, plan = lodging
    result = recover_lodging_revision(text, p, a, plan)
    assert result.spec.excluded() == {"accommodation_99"}
    assert result.spec.active("same_accommodation")[0].value is True and result.spec.budget() == 1234
    assert all(op["source"] in text for op in result.extras["ops"])


@pytest.mark.parametrize(
    "text",
    [
        "Both nights are at the same hotel.",
        "Please switch the first night to a different hotel.",
        "Switch both nights to another hotel but only if the first night is free.",
        "Switch both nights to another hotel and move lunch too.",
        "Don't switch both nights to another hotel.",
        "Switch both nights to different hotels.",
    ],
)
def test_partial_negative_or_extra_intent(lodging, text):
    assert recover_lodging_revision(text, *lodging) is None


@pytest.mark.parametrize("issue", ["unpublished", "other_task", "different", "missing", "lock", "longer"])
def test_prior_hotel_must_be_identifiable_and_unlocked(lodging, issue):
    p, a, plan = lodging
    if issue == "unpublished":
        plan = None
    elif issue == "other_task":
        plan.task_id = "elsewhere"
    elif issue == "different":
        plan.days[1].accommodation = "accommodation_87"
    elif issue == "missing":
        plan.days[1].accommodation = None
    elif issue == "lock":
        p.constraints.append(
            Constraint(
                id="c3", type="lock", value={"slot": "day1.accommodation", "value": "accommodation_99"}
            )
        )
    else:
        p.trip.days = 4
        assert recover_lodging_revision("两晚住宿加起来最多230美元。", p, a, plan) is None
    assert recover_lodging_revision("Switch both nights to a different hotel.", p, a, plan) is None


def test_explicit_withdrawal_preserves_trip_budget(lodging):
    p, a, plan = lodging
    p.constraints.append(Constraint(id="c3", type="lodging_budget", value=200))
    result = recover_lodging_revision("Remove the lodging budget.", p, a, plan)
    assert result.spec.lodging_budget() is None and result.spec.budget() == 1234
    assert result.delta.removed == ["c3"] and p.lodging_budget() == 200
    assert recover_lodging_revision("Don't remove the lodging budget.", p, a, plan) is None
    assert (
        recover_lodging_revision("Remove the lodging budget and double the trip budget.", p, a, plan) is None
    )


def test_permission_to_split_stays_only_lifts_the_same_hotel_requirement(lodging):
    previous, proposal, plan = lodging
    previous.constraints.extend([Constraint(id="c3", type="same_accommodation", value=True),
                                 Constraint(id="c4", type="exclude_entity", value="accommodation_11")])
    changed = recover_lodging_revision("两晚不用住在同一家酒店。", previous, proposal, plan)
    assert changed and not changed.spec.active("same_accommodation")
    assert changed.spec.excluded() == {"accommodation_11"} and changed.spec.budget() == previous.budget()
