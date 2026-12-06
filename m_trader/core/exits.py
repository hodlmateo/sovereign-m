"""Exit rules run in a fixed order on each bar: stop, breakeven, trail, partial, time.

Distances are in R, the initial risk ``|entry - stop|``. A rule either changes
the position state and returns ``None`` (breakeven, trail) or returns a signal
that ends the walk down the chain (stop, partial, time exit). The stop is
checked against the level set on earlier bars, so a stop that a bar just moved
cannot fire on the same price that moved it.

Prices are single numbers per bar (the close). A gap through the stop is
exited at the price given, not at the stop level.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

HOLD = "hold"
PARTIAL = "partial"
CLOSE = "close"


@dataclass
class ExitState:
    side: int
    entry: float
    stop: float
    size: float
    opened_bar: int
    best: float
    stop_kind: str = "stop"
    partial_done: bool = False
    breakeven_done: bool = False

    @classmethod
    def open(
        cls, side: int, entry: float, stop: float, size: float, bar: int
    ) -> "ExitState":
        return cls(side=side, entry=entry, stop=stop, size=size, opened_bar=bar, best=entry)

    @property
    def risk(self) -> float:
        """One R. Fixed at the original stop distance, so it survives stop moves."""
        return self._risk

    def __post_init__(self) -> None:
        if self.side not in (-1, 1):
            raise ValueError("side must be -1 or 1")
        if self.entry <= 0 or self.size <= 0:
            raise ValueError("entry and size must be positive")
        if self.side * (self.entry - self.stop) <= 0:
            raise ValueError("stop must be on the losing side of entry")
        self._risk = abs(self.entry - self.stop)

    def move_r(self, price: float) -> float:
        """Signed move from entry in R. Positive is in the trade's favor."""
        return self.side * (price - self.entry) / self._risk


@dataclass(frozen=True)
class ExitSignal:
    action: str
    size: float = 0.0
    reason: str = ""
    price: float = 0.0


@dataclass(frozen=True)
class Tick:
    price: float
    bar: int
    regime: str


class ExitRule(Protocol):
    def check(self, state: ExitState, tick: Tick) -> ExitSignal | None: ...


@dataclass(frozen=True)
class StopRule:
    def check(self, state: ExitState, tick: Tick) -> ExitSignal | None:
        if state.side * (tick.price - state.stop) <= 0:
            return ExitSignal(CLOSE, state.size, f"{state.stop_kind} hit", tick.price)
        return None


@dataclass(frozen=True)
class BreakevenRule:
    trigger_r: float = 1.0
    offset_r: float = 0.0

    def check(self, state: ExitState, tick: Tick) -> ExitSignal | None:
        if state.breakeven_done or state.move_r(state.best) < self.trigger_r:
            return None
        state.breakeven_done = True
        level = state.entry + state.side * self.offset_r * state.risk
        if state.side * (level - state.stop) > 0:
            state.stop = level
            state.stop_kind = "breakeven stop"
        return None


@dataclass(frozen=True)
class TrailRule:
    activate_r: float = 1.5
    distance_r: float = 1.0

    def check(self, state: ExitState, tick: Tick) -> ExitSignal | None:
        if state.move_r(state.best) < self.activate_r:
            return None
        level = state.best - state.side * self.distance_r * state.risk
        if state.side * (level - state.stop) > 0:
            state.stop = level
            state.stop_kind = "trailing stop"
        return None


@dataclass(frozen=True)
class PartialTakeProfit:
    target_r: float = 2.0
    fraction: float = 0.5

    def __post_init__(self) -> None:
        if not 0.0 < self.fraction < 1.0:
            raise ValueError("fraction must be between 0 and 1, exclusive")

    def check(self, state: ExitState, tick: Tick) -> ExitSignal | None:
        if state.partial_done or state.move_r(tick.price) < self.target_r:
            return None
        take = state.size * self.fraction
        state.size -= take
        state.partial_done = True
        return ExitSignal(PARTIAL, take, f"partial take profit at {self.target_r:g}R", tick.price)


@dataclass(frozen=True)
class RegimeTimeExit:
    """Close after a regime-specific number of bars. Chop gets less time than a trend."""

    max_bars: Mapping[str, int]
    default_bars: int = 20

    def __post_init__(self) -> None:
        if self.default_bars < 1 or any(value < 1 for value in self.max_bars.values()):
            raise ValueError("bar limits must be at least 1")

    def check(self, state: ExitState, tick: Tick) -> ExitSignal | None:
        limit = self.max_bars.get(tick.regime, self.default_bars)
        held = tick.bar - state.opened_bar
        if held >= limit:
            return ExitSignal(
                CLOSE, state.size, f"time exit: {held} bars in {tick.regime} regime", tick.price
            )
        return None


class ExitChain:
    def __init__(self, rules: Sequence[ExitRule]) -> None:
        self.rules = tuple(rules)

    @classmethod
    def default(cls) -> "ExitChain":
        return cls(
            [
                StopRule(),
                BreakevenRule(),
                TrailRule(),
                PartialTakeProfit(),
                RegimeTimeExit({"trend": 40, "range": 12, "volatile": 6}),
            ]
        )

    def evaluate(
        self, state: ExitState, price: float, bar: int, regime: str = "range"
    ) -> ExitSignal:
        """Update the state for this bar and return what to do. Never raises on a hold."""
        if price <= 0:
            raise ValueError("price must be positive")
        if state.side * (price - state.best) > 0:
            state.best = price
        tick = Tick(price, bar, regime)
        for rule in self.rules:
            signal = rule.check(state, tick)
            if signal is not None:
                return signal
        return ExitSignal(HOLD, 0.0, "", price)
