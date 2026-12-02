"""Is the desk better than luck, and better than doing nothing?

Desk D is a random control: it takes the same number of trades, holds each for
the same number of bars, pays the same cost, and picks entry bar and direction
by coin flip. Many seeded runs give a distribution. The strategy is compared to
that distribution and to buy-and-hold on the same prices.

Trade returns are fractions of the position (0.01 is 1%), compounded in order.
"""

from __future__ import annotations

import random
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
) -> float:
    """One run of the random control. Trades never overlap."""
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
        side = rng.choice((-1, 1))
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


def compare(
    trade_returns: Sequence[float],
    prices: Sequence[float],
    hold: int,
    *,
    runs: int = 500,
    seed: int = 0,
    cost: float = 0.0,
    confidence: float = 0.95,
) -> ControlReport:
    """Strategy against Desk D and buy-and-hold.

    ``percentile`` is the share of random runs the strategy beat, counting a
    tie as half. The strategy "beats random" only at or above ``confidence``;
    ``random_cutoff`` is the random-run return at that quantile.
    Buy-and-hold is charged one round-trip ``cost``.
    """
    if runs < 1:
        raise ValueError("runs must be at least 1")
    if not 0.0 < confidence < 1.0:
        raise ValueError("confidence must be between 0 and 1")
    strategy = compound(trade_returns)
    rng = random.Random(seed)
    randoms = sorted(desk_d(prices, len(trade_returns), hold, rng, cost) for _ in range(runs))
    below = sum(1 for value in randoms if value < strategy)
    ties = sum(1 for value in randoms if value == strategy)
    percentile = (below + 0.5 * ties) / runs
    held = buy_and_hold(prices, cost)
    return ControlReport(
        strategy=strategy,
        buy_and_hold=held,
        random_mean=sum(randoms) / runs,
        random_cutoff=randoms[min(int(confidence * runs), runs - 1)],
        percentile=percentile,
        beats_random=percentile >= confidence,
        beats_buy_and_hold=strategy > held,
    )
