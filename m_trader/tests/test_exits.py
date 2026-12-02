import pytest

from m_trader.core.exits import (
    CLOSE,
    HOLD,
    PARTIAL,
    BreakevenRule,
    ExitChain,
    ExitState,
    PartialTakeProfit,
    RegimeTimeExit,
    StopRule,
    TrailRule,
)


def long_state() -> ExitState:
    return ExitState.open(1, entry=100.0, stop=98.0, size=10.0, bar=0)


def short_state() -> ExitState:
    return ExitState.open(-1, entry=100.0, stop=102.0, size=10.0, bar=0)


def test_state_rejects_a_stop_on_the_wrong_side():
    with pytest.raises(ValueError):
        ExitState.open(1, 100.0, 101.0, 1.0, 0)
    with pytest.raises(ValueError):
        ExitState.open(-1, 100.0, 99.0, 1.0, 0)
    with pytest.raises(ValueError):
        ExitState.open(0, 100.0, 99.0, 1.0, 0)
    with pytest.raises(ValueError):
        ExitState.open(1, 100.0, 100.0, 1.0, 0)


def test_move_in_r_is_signed_by_side():
    assert long_state().move_r(104.0) == pytest.approx(2.0)
    assert short_state().move_r(104.0) == pytest.approx(-2.0)
    assert short_state().move_r(96.0) == pytest.approx(2.0)


def test_chain_holds_while_nothing_triggers():
    signal = ExitChain.default().evaluate(long_state(), 100.5, 1)
    assert signal.action == HOLD


def test_initial_stop_closes_the_whole_position():
    state = long_state()
    signal = ExitChain.default().evaluate(state, 98.0, 1)
    assert (signal.action, signal.size, signal.reason) == (CLOSE, 10.0, "stop hit")
    short = ExitChain.default().evaluate(short_state(), 102.5, 1)
    assert short.action == CLOSE and short.price == 102.5


def test_gap_through_the_stop_exits_at_the_given_price():
    signal = ExitChain.default().evaluate(long_state(), 90.0, 1)
    assert signal.action == CLOSE and signal.price == 90.0


def test_breakeven_moves_the_stop_to_entry_then_it_is_the_exit():
    state = long_state()
    chain = ExitChain([StopRule(), BreakevenRule(trigger_r=1.0)])
    assert chain.evaluate(state, 102.0, 1).action == HOLD
    assert state.stop == 100.0 and state.stop_kind == "breakeven stop"
    signal = chain.evaluate(state, 99.9, 2)
    assert signal.action == CLOSE and signal.reason == "breakeven stop hit"


def test_breakeven_uses_the_best_price_not_the_current_one():
    state = long_state()
    chain = ExitChain([StopRule(), BreakevenRule(trigger_r=1.0)])
    chain.evaluate(state, 102.5, 1)
    chain.evaluate(state, 101.0, 2)
    assert state.stop == 100.0


def test_breakeven_offset_locks_in_a_little_and_never_loosens():
    state = long_state()
    state.best = 102.0
    BreakevenRule(trigger_r=1.0, offset_r=0.25).check(state, _tick(102.0))
    assert state.stop == pytest.approx(100.5)
    state.stop = 101.0
    state.breakeven_done = False
    BreakevenRule(trigger_r=1.0, offset_r=0.25).check(state, _tick(102.0))
    assert state.stop == 101.0


def test_trail_follows_the_best_price_and_only_tightens():
    state = long_state()
    chain = ExitChain([StopRule(), TrailRule(activate_r=1.5, distance_r=1.0)])
    chain.evaluate(state, 101.0, 1)
    assert state.stop == 98.0
    chain.evaluate(state, 104.0, 2)
    assert state.stop == pytest.approx(102.0) and state.stop_kind == "trailing stop"
    chain.evaluate(state, 103.0, 3)
    assert state.stop == pytest.approx(102.0)
    chain.evaluate(state, 106.0, 4)
    assert state.stop == pytest.approx(104.0)
    signal = chain.evaluate(state, 103.9, 5)
    assert signal.action == CLOSE and signal.reason == "trailing stop hit"


def test_trail_works_for_shorts():
    state = short_state()
    chain = ExitChain([StopRule(), TrailRule(activate_r=1.5, distance_r=1.0)])
    chain.evaluate(state, 96.0, 1)
    assert state.stop == pytest.approx(98.0)
    assert chain.evaluate(state, 98.1, 2).action == CLOSE


def test_partial_take_profit_fires_once_and_shrinks_the_position():
    state = long_state()
    chain = ExitChain([StopRule(), PartialTakeProfit(target_r=2.0, fraction=0.5)])
    signal = chain.evaluate(state, 104.0, 1)
    assert (signal.action, signal.size) == (PARTIAL, 5.0)
    assert state.size == 5.0 and state.partial_done
    assert chain.evaluate(state, 106.0, 2).action == HOLD


def test_partial_fraction_must_be_strictly_between_zero_and_one():
    for bad in (0.0, 1.0, -0.5):
        with pytest.raises(ValueError):
            PartialTakeProfit(fraction=bad)


def test_time_exit_depends_on_the_regime():
    rule = RegimeTimeExit({"trend": 10, "range": 3}, default_bars=5)
    chain = ExitChain([rule])
    state = long_state()
    assert chain.evaluate(state, 100.0, 2, "range").action == HOLD
    range_exit = chain.evaluate(state, 100.0, 3, "range")
    assert range_exit.action == CLOSE and "3 bars in range" in range_exit.reason
    assert chain.evaluate(state, 100.0, 9, "trend").action == HOLD
    assert chain.evaluate(state, 100.0, 10, "trend").action == CLOSE
    assert chain.evaluate(state, 100.0, 4, "unknown").action == HOLD
    assert chain.evaluate(state, 100.0, 5, "unknown").action == CLOSE


def test_stop_wins_over_time_exit_in_chain_order():
    signal = ExitChain.default().evaluate(long_state(), 97.0, 99, "range")
    assert signal.reason == "stop hit"


def test_stop_checks_the_level_from_earlier_bars():
    # One bar both lifts the trail past its own price and dips there: the trail set
    # on this bar must not fire on the same price that set it.
    state = long_state()
    signal = ExitChain.default().evaluate(state, 104.0, 1)
    assert signal.action != CLOSE


def test_default_chain_walks_a_winner_through_every_stage():
    state = long_state()
    chain = ExitChain.default()
    assert chain.evaluate(state, 102.0, 1).action == HOLD
    assert state.stop == 100.0
    assert chain.evaluate(state, 103.0, 2).action == HOLD
    assert state.stop == pytest.approx(101.0)
    partial = chain.evaluate(state, 104.0, 3)
    assert partial.action == PARTIAL and partial.size == 5.0
    final = chain.evaluate(state, 101.9, 4)
    assert final.action == CLOSE and final.reason == "trailing stop hit"
    assert final.size == 5.0


def test_bad_price_and_bar_limits_are_rejected():
    with pytest.raises(ValueError):
        ExitChain.default().evaluate(long_state(), 0.0, 1)
    with pytest.raises(ValueError):
        RegimeTimeExit({"trend": 0})
    with pytest.raises(ValueError):
        RegimeTimeExit({}, default_bars=0)


def _tick(price: float):
    from m_trader.core.exits import Tick

    return Tick(price, 1, "range")
