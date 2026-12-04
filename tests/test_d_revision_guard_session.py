"""Exercise revisions through the full graph on the synthetic two-city SQLite fixture."""

from __future__ import annotations

import pytest

from common.config import load_config
from common.trace import read_trace, verify_chain
from modules.d_harness.harness import Harness

INITIAL = "Plan a trip from Alpha to Beta for two people, for three days starting March 1, 2022. Budget $1,000."
BUDGET_ONLY = "Set the total budget to $937."


def start(mini_db, tmp_path, *, enabled=True):
    cfg = load_config("full_rules")
    cfg["features"]["revision_guard"] = enabled
    session = Harness(cfg, db=mini_db, trace_dir=tmp_path).session("two-city-revision")
    first = session.handle_turn(INITIAL)
    assert first.outcome == "success" and first.spec.budget() == 1000
    return session


@pytest.mark.parametrize("enabled", [True, False], ids=["guard", "unchanged-baseline"])
def test_unrequested_hotel_unlock_then_explicit_correction(mini_db, tmp_path, monkeypatch, enabled):
    session = start(mini_db, tmp_path, enabled=enabled)
    locked = session.handle_turn("Keep the hotel.")
    assert locked.outcome == "success"
    locks = locked.spec.locks()
    assert set(locks) == {"day1.accommodation", "day2.accommodation"}
    accepted = session.accepted_plan.model_copy(deep=True)
    parse = session.h.a.update

    def drop_hotel_locks(text, prev, ctx):
        update = parse(text, prev, ctx)
        if text == BUDGET_ONLY:
            # A understands the new budget, but silently withdraws unrelated confirmed locks.
            for lock in update.spec.active("lock"):
                lock.status = "withdrawn"
                update.delta.removed.append(lock.id)
        return update

    monkeypatch.setattr(session.h.a, "update", drop_hotel_locks)
    before = len(read_trace(session.trace_path))
    reply = session.handle_turn(BUDGET_ONLY)
    events = read_trace(session.trace_path)[before:]
    nodes = [e["kind"] for e in events]
    if not enabled:
        assert reply.outcome == "success"
        assert reply.spec.budget() == 937 and not reply.spec.locks()
        assert "revision_guard" not in nodes
        return

    assert reply.outcome == "clarify" and reply.plan is None
    assert reply.questions and any(
        word in reply.message.lower() for word in ("hotel", "lodging", "accommodation")
    )
    assert nodes == ["parse", "revision_guard", "finish"]
    assert reply.budget.llm_calls == 0 and reply.budget.tool_calls == 1
    assert session.accepted_plan == accepted
    assert session.state()["spec"].locks() == locks
    assert session.state()["spec"].budget() == 1000
    assert session.state()["history"][-1] == {"role": "assistant", "text": reply.message}
    assert events[-1]["data"]["message"] == " ".join(reply.questions)

    answer = session.handle_turn("Keep the hotel. Set the total budget to $937.")
    assert answer.outcome == "success" and answer.validation.verdict == "pass"
    assert answer.spec.budget() == 937 and answer.spec.locks() == locks
    assert all(answer.plan.slot_value(slot) == hotel for slot, hotel in locks.items())
    assert session.state()["history"][-3]["text"] == reply.message
    assert verify_chain(session.trace_path)


def test_explicit_release_of_the_hotel_locks_proceeds(mini_db, tmp_path):
    session = start(mini_db, tmp_path)
    locked = session.handle_turn("Keep the hotel.")
    assert locked.outcome == "success" and len(locked.spec.locks()) == 2
    change = session.handle_turn("Unlock the hotel. Set the total budget to $970.")
    assert change.outcome == "success" and change.validation.verdict == "pass"
    assert not change.questions and not change.spec.locks()
    assert change.spec.budget() == 970


@pytest.mark.parametrize(
    "message",
    ["Unlock the hotel on day 2 only.", "Do not unlock the hotel."],
    ids=["one-night-only", "negated-permission"],
)
def test_a_broad_unlock_requires_permission_for_each_night(mini_db, tmp_path, monkeypatch, message):
    session = start(mini_db, tmp_path)
    locked = session.handle_turn("Keep the hotel.")
    assert locked.outcome == "success" and len(locked.spec.locks()) == 2
    parse = session.h.a.update

    def unlock_every_night(text, prev, ctx):
        return parse("Unlock the hotel." if text == message else text, prev, ctx)

    monkeypatch.setattr(session.h.a, "update", unlock_every_night)
    response = session.handle_turn(message)
    assert response.outcome == "clarify" and response.questions
    assert response.spec.locks() == locked.spec.locks()
    assert session.accepted_plan == locked.plan


def test_budget_question_then_amount_continues_with_the_existing_plan(mini_db, tmp_path, monkeypatch):
    session = start(mini_db, tmp_path)
    accepted = session.accepted_plan.model_copy(deep=True)
    vague = "Can you lower the budget a bit?"
    parse = session.h.a.update

    def guess_amount(text, prev, ctx):
        # Simulate a fluent A response that supplies a number the user never gave.
        return parse("Set the budget to $751." if text == vague else text, prev, ctx)

    monkeypatch.setattr(session.h.a, "update", guess_amount)
    question = session.handle_turn(vague)
    assert question.outcome == "clarify" and question.questions
    assert "budget" in question.message.lower()
    assert question.spec.budget() == 1000 and session.accepted_plan == accepted
    answer = session.handle_turn("A $925 total, please.")
    assert answer.outcome == "success" and answer.validation.verdict == "pass"
    assert answer.spec.budget() == 925 and answer.validation.recomputed_cost <= 925


def test_short_hotel_confirmation_retains_the_pending_budget(mini_db, tmp_path, monkeypatch):
    session = start(mini_db, tmp_path)
    locked = session.handle_turn("Keep the hotel.")
    assert locked.outcome == "success" and len(locked.spec.locks()) == 2
    parse = session.h.a.update

    def misread_budget_turn(text, prev, ctx):
        proposed = parse(text, prev, ctx)
        if text == BUDGET_ONLY:
            for lock in proposed.spec.active("lock"):
                lock.status = "withdrawn"
                proposed.delta.removed.append(lock.id)
        return proposed

    monkeypatch.setattr(session.h.a, "update", misread_budget_turn)
    question = session.handle_turn(BUDGET_ONLY)
    assert question.outcome == "clarify" and question.spec.budget() == 1000
    answer = session.handle_turn("Keep the hotel.")
    assert answer.outcome == "success" and answer.validation.verdict == "pass"
    assert answer.spec.budget() == 937 and answer.spec.locks() == locked.spec.locks()
    assert session.state()["history"][-2]["text"] == "Keep the hotel."


def test_yes_to_an_amount_question_still_needs_a_number(mini_db, tmp_path, monkeypatch):
    session = start(mini_db, tmp_path)
    accepted = session.accepted_plan.model_copy(deep=True)
    vague = "Could you lower the budget a little?"
    parse = session.h.a.update

    def misread_exchange(text, prev, ctx):
        # A guesses an initial amount, then treats an affirmative reply as a no-op.
        interpreted = {vague: "Set the budget to $751.", "Yes.": "Okay."}
        return parse(interpreted.get(text, text), prev, ctx)

    monkeypatch.setattr(session.h.a, "update", misread_exchange)
    question = session.handle_turn(vague)
    assert question.outcome == "clarify" and "budget" in question.message.lower()
    unanswered = session.handle_turn("Yes.")
    assert unanswered.outcome == "clarify" and "budget" in unanswered.message.lower()
    assert unanswered.spec.budget() == 1000 and session.accepted_plan == accepted
