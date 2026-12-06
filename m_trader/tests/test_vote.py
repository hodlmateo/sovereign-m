import pytest

from m_trader.core.vote import HOLD, LONG, SHORT, Vote, collect_votes, weighted_decision


def test_vote_rejects_bad_direction_and_confidence():
    with pytest.raises(ValueError):
        Vote("a", 2)
    with pytest.raises(ValueError):
        Vote("a", 1, 1.5)
    with pytest.raises(ValueError):
        Vote("a", 1, -0.1)


def test_collect_votes_asks_every_voter_in_order():
    voters = {
        "a": lambda ctx: Vote("a", 1, 0.9, f"saw {ctx}"),
        "b": lambda ctx: Vote("b", -1, 0.4),
    }
    votes = collect_votes(voters, "bar 3")
    assert [vote.voter for vote in votes] == ["a", "b"]
    assert votes[0].reason == "saw bar 3"


def test_a_failing_voter_abstains_and_the_rest_still_vote():
    def broken(ctx):
        raise RuntimeError("feed down")

    votes = collect_votes({"bad": broken, "ok": lambda ctx: Vote("ok", 1)}, None)
    assert votes[0] == Vote("bad", 0, 0.0, "error: RuntimeError('feed down')")
    assert votes[1].direction == 1


def test_a_voter_returning_junk_abstains():
    votes = collect_votes({"junk": lambda ctx: "long"}, None)
    assert votes == [Vote("junk", 0, 0.0, "error: voter did not return a Vote")]


def test_agreement_past_the_threshold_acts():
    votes = [Vote("a", 1, 0.9), Vote("b", 1, 0.8)]
    decision = weighted_decision(votes, {"a": 1.0, "b": 1.0})
    assert decision.action == LONG
    assert decision.score == pytest.approx(0.85)
    assert decision.confidence == pytest.approx(0.85)
    assert decision.votes == tuple(votes)


def test_short_when_the_weighted_score_is_negative_enough():
    votes = [Vote("a", -1, 1.0), Vote("b", -1, 0.6), Vote("c", 0)]
    decision = weighted_decision(votes, {}, threshold=0.5)
    assert decision.action == SHORT
    assert decision.score == pytest.approx(-1.6 / 3)


def test_weights_decide_a_split_vote():
    votes = [Vote("trend", 1, 1.0), Vote("skeptic", -1, 1.0)]
    assert weighted_decision(votes, {"trend": 3.0, "skeptic": 1.0}).action == LONG
    assert weighted_decision(votes, {"trend": 1.0, "skeptic": 3.0}).action == SHORT
    assert weighted_decision(votes, {"trend": 1.0, "skeptic": 1.0}).action == HOLD


def test_abstentions_dilute_the_score():
    votes = [Vote("a", 1, 1.0), Vote("b", 0), Vote("c", 0)]
    decision = weighted_decision(votes, {})
    assert decision.score == pytest.approx(1 / 3)
    assert decision.action == HOLD


def test_zero_weight_voter_is_ignored_and_all_zero_holds():
    votes = [Vote("a", 1, 1.0), Vote("b", -1, 1.0)]
    assert weighted_decision(votes, {"a": 1.0, "b": 0.0}).action == LONG
    empty = weighted_decision(votes, {"a": 0.0, "b": 0.0})
    assert empty.action == HOLD and empty.score == 0.0
    assert weighted_decision([], {}).action == HOLD


def test_missing_weight_uses_the_default():
    votes = [Vote("a", 1, 1.0), Vote("b", -1, 1.0)]
    decision = weighted_decision(votes, {"a": 2.0}, default_weight=1.0)
    assert decision.score == pytest.approx(1 / 3)


def test_bad_weights_and_threshold_are_rejected():
    votes = [Vote("a", 1)]
    with pytest.raises(ValueError):
        weighted_decision(votes, {"a": -1.0})
    with pytest.raises(ValueError):
        weighted_decision(votes, {}, default_weight=-1.0)
    with pytest.raises(ValueError):
        weighted_decision(votes, {}, threshold=0.0)
    with pytest.raises(ValueError):
        weighted_decision(votes, {}, threshold=1.5)


def test_score_at_exactly_the_threshold_acts():
    decision = weighted_decision([Vote("a", 1, 0.5)], {}, threshold=0.5)
    assert decision.action == LONG
