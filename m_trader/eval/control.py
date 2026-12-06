"""Is the desk better than luck, and better than doing nothing?

``desk_d`` is the bar control: same trade count, same hold in bars, same cost,
random entry. Direction is a coin flip unless ``long_only`` is set.

``compare_timed`` is the time control the report uses. Each trade keeps its own
hold in seconds. The entry time is random inside the desk's window. The price
is the close of the candle that contains that time. Long-only is the main
comparison. A second call with ``long_only=False`` is the random-side control.

Trade returns are fractions of the position (0.01 is 1%), compounded in order.
"""

from __future__ import annotations

import random
import statistics
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass


def compound(returns: Sequence[float]) -> float:
    total = 1.0
    for value in returns:
        total *= 1.0 + value
    return total - 1.0


def buy_and_hold(prices: Sequence[float], cost: float = 0.0) -> float:
    """Return of holding the first bar to the last, less one round-trip ``cost``."""
    if len(prices) < 2:
        raise ValueError("need at least two prices")
    return prices[-1] / prices[0] - 1.0 - cost


def desk_d(
    prices: Sequence[float],
    n_trades: int,
    hold: int,
    rng: random.Random,
    cost: float = 0.0,
    *,
    long_only: bool = False,
) -> float:
    """One run of the random control. Trades never overlap.

    ``long_only`` keeps every trade long. The default still flips a coin for
    the side, which is what the older tests call.
    """
    if n_trades < 0 or hold < 1:
        raise ValueError("n_trades must not be negative and hold must be at least 1")
    if n_trades == 0:
        return 0.0
    slots = (len(prices) - 1) // hold
    if n_trades > slots:
        raise ValueError(f"{n_trades} trades of {hold} bars do not fit in {len(prices)} prices")
    offset = rng.randrange(len(prices) - 1 - slots * hold + 1)
    returns = []
    for slot in sorted(rng.sample(range(slots), n_trades)):
        start = offset + slot * hold
        side = 1 if long_only else rng.choice((-1, 1))
        returns.append(side * (prices[start + hold] / prices[start] - 1.0) - cost)
    return compound(returns)


@dataclass(frozen=True)
class ControlReport:
    strategy: float
    buy_and_hold: float
    random_mean: float
    random_cutoff: float
    percentile: float
    beats_random: bool
    beats_buy_and_hold: bool

    @property
    def beats_control(self) -> bool:
        return self.beats_random and self.beats_buy_and_hold


def _score(strategy: float, randoms: list[float], held: float, runs: int,
           confidence: float) -> ControlReport:
    below = sum(1 for value in randoms if value < strategy)
    ties = sum(1 for value in randoms if value == strategy)
    percentile = (below + 0.5 * ties) / runs
    return ControlReport(
        strategy=strategy,
        buy_and_hold=held,
        random_mean=sum(randoms) / runs,
        random_cutoff=randoms[min(int(confidence * runs), runs - 1)],
        percentile=percentile,
        beats_random=percentile >= confidence,
        beats_buy_and_hold=strategy > held,
    )


def compare(
    trade_returns: Sequence[float],
    prices: Sequence[float],
    hold: int,
    *,
    runs: int = 500,
    seed: int = 0,
    cost: float = 0.0,
    confidence: float = 0.95,
    long_only: bool = False,
) -> ControlReport:
    """Strategy against the bar control and buy-and-hold on ``prices``.

    ``percentile`` is the share of random runs the strategy beat, counting a
    tie as half. The strategy "beats random" only at or above ``confidence``.
    Buy-and-hold is charged one round-trip ``cost``. ``long_only`` forces the
    random trades to stay long.
    """
    if runs < 1:
        raise ValueError("runs must be at least 1")
    if not 0.0 < confidence < 1.0:
        raise ValueError("confidence must be between 0 and 1")
    strategy = compound(trade_returns)
    rng = random.Random(seed)
    randoms = sorted(
        desk_d(prices, len(trade_returns), hold, rng, cost, long_only=long_only)
        for _ in range(runs)
    )
    held = buy_and_hold(prices, cost)
    return _score(strategy, randoms, held, runs, confidence)


def candle_interval(stamps: Sequence[float]) -> float:
    """Median gap between candle times, in the same units as ``stamps``."""
    gaps = [b - a for a, b in zip(stamps, stamps[1:]) if b > a]
    if not gaps:
        return 0.0
    return float(statistics.median(gaps))


def close_at(
    stamps: Sequence[float], closes: Sequence[float], interval: float, ts: float
) -> float | None:
    """Close of the candle that contains ``ts``.

    Candle ``i`` covers ``[stamps[i], stamps[i + 1])``. The last candle covers
    ``[stamps[-1], stamps[-1] + interval]``, including the right edge.
    """
    if not stamps or interval <= 0:
        return None
    index = bisect_right(stamps, ts) - 1
    if index < 0:
        return None
    if index + 1 < len(stamps):
        if ts >= stamps[index + 1]:
            return None
    elif ts > stamps[index] + interval:
        return None
    return closes[index]


def covers_window(
    stamps: Sequence[float], interval: float, start: float, end: float
) -> bool:
    """True when the first candle starts at or before ``start`` and the last
    candle's coverage reaches ``end``."""
    if not stamps or interval <= 0 or end < start:
        return False
    return stamps[0] <= start and stamps[-1] + interval >= end


def place_holds(
    start: float,
    end: float,
    holds: Sequence[float],
    rng: random.Random,
) -> list[tuple[float, float]]:
    """Place each hold inside ``[start, end]`` with no overlap.

    Holds are shuffled. The spare time is split into ``n + 1`` random gaps.
    """
    n = len(holds)
    if n == 0:
        return []
    if any(hold <= 0 for hold in holds):
        raise ValueError("each hold must be positive")
    total = float(sum(holds))
    span = float(end - start)
    if total > span + 1e-6:
        raise ValueError(
            f"{n} holds totalling {total / 60:.0f} minutes do not fit "
            f"in a {span / 60:.0f} minute window"
        )
    if span < total:
        span = total
    order = list(holds)
    rng.shuffle(order)
    slack = span - total
    weights = [rng.random() for _ in range(n + 1)]
    scale = sum(weights)
    if scale <= 0:
        gaps = [slack / (n + 1)] * (n + 1)
    else:
        gaps = [slack * weight / scale for weight in weights]
    gaps[-1] = max(0.0, slack - sum(gaps[:-1]))
    placed: list[tuple[float, float]] = []
    cursor = start
    for index, hold in enumerate(order):
        cursor += gaps[index]
        exit_ts = cursor + hold
        if exit_ts > end:
            exit_ts = end
        if exit_ts <= cursor:
            raise ValueError("a hold does not fit in the window")
        placed.append((cursor, exit_ts))
        cursor = exit_ts
    return placed


def timed_run(
    stamps: Sequence[float],
    closes: Sequence[float],
    interval: float,
    holds: Sequence[float],
    rng: random.Random,
    *,
    start: float,
    end: float,
    cost: float,
    long_only: bool,
) -> float:
    """One random path. ``long_only`` forces every trade to stay long."""
    returns = []
    for entry, exit_ts in place_holds(start, end, holds, rng):
        price_in = close_at(stamps, closes, interval, entry)
        price_out = close_at(stamps, closes, interval, exit_ts)
        if (price_in is None or price_out is None or price_in <= 0 or price_out <= 0):
            raise ValueError("a random entry or exit is outside the candles")
        side = 1 if long_only else rng.choice((-1, 1))
        returns.append(side * (price_out / price_in - 1.0) - cost)
    return compound(returns)


def compare_timed(
    trade_returns: Sequence[float],
    stamps: Sequence[float],
    closes: Sequence[float],
    holds: Sequence[float],
    *,
    start: float,
    end: float,
    long_only: bool = True,
    runs: int = 500,
    seed: int = 0,
    cost: float = 0.0,
    confidence: float = 0.95,
) -> ControlReport:
    """Strategy against random entries on a clock, plus buy-and-hold.

    Buy-and-hold is the close at ``end`` over the close at ``start``, less one
    round-trip ``cost``. It is only defined when the candles cover that window.
    ``holds`` are seconds, one per trade, and each random trade keeps one of them.
    """
    if runs < 1:
        raise ValueError("runs must be at least 1")
    if not 0.0 < confidence < 1.0:
        raise ValueError("confidence must be between 0 and 1")
    if len(holds) != len(trade_returns):
        raise ValueError("holds and trades must be the same length")
    interval = candle_interval(stamps)
    if not covers_window(stamps, interval, start, end):
        raise ValueError("candles do not cover the window")
    price_in = close_at(stamps, closes, interval, start)
    price_out = close_at(stamps, closes, interval, end)
    if price_in is None or price_out is None or price_in <= 0:
        raise ValueError("candles do not cover the window")
    strategy = compound(trade_returns)
    rng = random.Random(seed)
    randoms = sorted(
        timed_run(
            stamps, closes, interval, holds, rng,
            start=start, end=end, cost=cost, long_only=long_only,
        )
        for _ in range(runs)
    )
    held = price_out / price_in - 1.0 - cost
    return _score(strategy, randoms, held, runs, confidence)
