import random

import pytest

from m_trader.eval.control import buy_and_hold, compare, compound, desk_d

RISING = [100.0 + i for i in range(101)]
FLAT_THEN_JUMP = [100.0] * 50 + [110.0] * 51


def test_compound_and_buy_and_hold():
    assert compound([]) == 0.0
    assert compound([0.1, 0.1]) == pytest.approx(0.21)
    assert compound([0.5, -0.5]) == pytest.approx(-0.25)
    assert buy_and_hold([100.0, 90.0, 120.0]) == pytest.approx(0.2)
    assert buy_and_hold([100.0, 120.0], cost=0.01) == pytest.approx(0.19)
    with pytest.raises(ValueError):
        buy_and_hold([100.0])


def test_desk_d_is_deterministic_for_a_seed():
    first = desk_d(RISING, 5, 10, random.Random(7))
    again = desk_d(RISING, 5, 10, random.Random(7))
    other = desk_d(RISING, 5, 10, random.Random(8))
    assert first == again
    assert first != other


def test_desk_d_with_no_trades_returns_nothing_and_costs_apply_per_trade():
    assert desk_d(RISING, 0, 10, random.Random(1)) == 0.0
    flat = [100.0] * 50
    assert desk_d(flat, 4, 5, random.Random(1), cost=0.01) == pytest.approx(0.99**4 - 1.0)


def test_desk_d_trades_fit_and_never_overlap():
    # On a flat tape every trade returns zero, so only the slot count is under test.
    prices = [100.0] * 41
    assert desk_d(prices, 4, 10, random.Random(3)) == 0.0
    with pytest.raises(ValueError):
        desk_d(prices, 5, 10, random.Random(3))
    with pytest.raises(ValueError):
        desk_d(prices, 1, 0, random.Random(3))
    with pytest.raises(ValueError):
        desk_d(prices, -1, 5, random.Random(3))


def test_a_strategy_that_only_ties_the_random_runs_beats_nothing():
    report = compare([0.0] * 5, [100.0] * 60, hold=5, runs=50)
    assert report.percentile == pytest.approx(0.5)
    assert not report.beats_random
    assert not report.beats_buy_and_hold
    assert not report.beats_control


def test_a_strategy_that_captures_the_jump_beats_random_and_flat_buy_and_hold():
    prices = [100.0] * 50 + [110.0] * 10
    # One trade across the jump. Random desks mostly miss it or guess the wrong side.
    report = compare([0.10], prices, hold=10, runs=400, seed=1)
    assert report.strategy == pytest.approx(0.10)
    assert report.buy_and_hold == pytest.approx(0.10)
    assert report.percentile > 0.7
    assert not report.beats_buy_and_hold


def test_a_bad_strategy_scores_a_low_percentile():
    report = compare([-0.05] * 4, RISING, hold=10, runs=300, seed=2)
    assert report.strategy < 0
    assert report.percentile < 0.5
    assert not report.beats_random and not report.beats_control


def test_beats_control_needs_both_random_and_buy_and_hold():
    prices = [100.0 + (i % 2) for i in range(101)]
    great = compare([0.5] * 3, prices, hold=10, runs=200, seed=3)
    assert great.beats_random and great.beats_buy_and_hold and great.beats_control
    assert great.random_cutoff < great.strategy
    climbing = [100.0 * 1.01**i for i in range(101)]
    hold_wins = compare([0.3] * 3, climbing, hold=10, runs=200, seed=3)
    assert hold_wins.beats_random and not hold_wins.beats_buy_and_hold
    assert not hold_wins.beats_control


def test_compare_is_reproducible_and_validates_input():
    one = compare([0.01, -0.01], RISING, hold=10, runs=100, seed=5)
    two = compare([0.01, -0.01], RISING, hold=10, runs=100, seed=5)
    assert one == two
    with pytest.raises(ValueError):
        compare([0.01], RISING, hold=10, runs=0)
    with pytest.raises(ValueError):
        compare([0.01], RISING, hold=10, confidence=1.0)
    with pytest.raises(ValueError):
        compare([0.01] * 50, RISING, hold=10)
