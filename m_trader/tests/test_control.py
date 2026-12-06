import random

import pytest

from m_trader.eval.control import (
    buy_and_hold, close_at, compare, compare_timed, compound, desk_d, place_holds,
)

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


def test_long_only_on_a_rising_tape_stays_long_and_beats_a_losing_strategy():
    long_only = desk_d(RISING, 5, 10, random.Random(7), long_only=True)
    assert long_only > 0
    assert desk_d(RISING, 5, 10, random.Random(7)) == desk_d(
        RISING, 5, 10, random.Random(7), long_only=False)
    report = compare([-0.2] * 4, RISING, hold=10, runs=80, seed=2, long_only=True)
    assert report.random_mean > 0
    assert report.percentile < 0.05
    assert not report.beats_random


def test_a_timed_hold_uses_the_candle_that_contains_the_clock():
    stamps = [0.0, 3600.0, 7200.0]
    closes = [100.0, 110.0, 120.0]
    assert close_at(stamps, closes, 3600, 100) == 100.0
    assert close_at(stamps, closes, 3600, 3600) == 110.0
    assert close_at(stamps, closes, 3600, 7200 + 3600) == 120.0
    assert close_at(stamps, closes, 3600, 7200 + 3600 + 1) is None
    # Slack is zero, so the only placement is entry 100, exit 3800.
    value = compare_timed(
        [0.10], stamps, closes, [3700.0], start=100, end=3800, runs=1, seed=0, cost=0.0,
    )
    assert value.strategy == pytest.approx(0.10)
    assert value.random_mean == pytest.approx(0.10)
    assert value.buy_and_hold == pytest.approx(110.0 / 100.0 - 1.0)


def test_place_holds_keeps_each_duration_and_does_not_overlap():
    placed = place_holds(0, 1000, [100, 200, 50], random.Random(1))
    durations = sorted(round(stop - start, 6) for start, stop in placed)
    assert durations == [50.0, 100.0, 200.0]
    ordered = sorted(placed)
    assert ordered[0][0] >= 0 and ordered[-1][1] <= 1000 + 1e-6
    assert all(ordered[i][1] <= ordered[i + 1][0] + 1e-6 for i in range(len(ordered) - 1))
    with pytest.raises(ValueError, match="do not fit"):
        place_holds(0, 100, [60, 60], random.Random(0))


def test_timed_long_only_on_a_rising_tape_is_the_harder_bar():
    stamps = [i * 60.0 for i in range(400)]
    closes = [100.0 + i * 0.5 for i in range(400)]
    holds = [600.0] * 6
    end = stamps[-1]
    long_only = compare_timed(
        [0.0] * 6, stamps, closes, holds, start=0, end=end, long_only=True,
        runs=40, seed=3, cost=0.0,
    )
    either = compare_timed(
        [0.0] * 6, stamps, closes, holds, start=0, end=end, long_only=False,
        runs=40, seed=3, cost=0.0,
    )
    assert long_only.random_mean > 0
    assert long_only.random_mean > either.random_mean
    assert long_only.percentile < 0.05
    assert either.percentile > long_only.percentile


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
