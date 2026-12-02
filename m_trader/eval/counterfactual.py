"""Log trades the desk did not take and see what the price did next.

A veto that only ever blocks losers is working. A veto that mostly blocks
winners is costing money. This log keeps both kinds of skipped trade (vetoed
and held) with the price at the time, then measures the forward return in the
direction that would have been traded.

The log is capped. Past ``max_records`` the oldest entries are dropped, so a
snapshot written with ``dump`` stays a bounded size.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

VETO = "veto"
HOLD = "hold"


@dataclass(frozen=True)
class Skipped:
    kind: str
    symbol: str
    bar: int
    side: int
    price: float
    reason: str
    confidence: float = 0.0


@dataclass(frozen=True)
class Outcome:
    record: Skipped
    forward_return: float | None


@dataclass(frozen=True)
class Summary:
    count: int
    resolved: int
    mean_return: float | None
    win_rate: float | None

    @property
    def avoided_loss_rate(self) -> float | None:
        """Share of resolved skips that would have lost. High is good for a veto."""
        return None if self.win_rate is None else 1.0 - self.win_rate


class CounterfactualLog:
    def __init__(self, *, horizon: int = 10, max_records: int = 10_000) -> None:
        if horizon < 1:
            raise ValueError("horizon must be at least 1")
        if max_records < 1:
            raise ValueError("max_records must be at least 1")
        self.horizon = horizon
        self.max_records = max_records
        self._records: list[Skipped] = []

    def __len__(self) -> int:
        return len(self._records)

    @property
    def records(self) -> tuple[Skipped, ...]:
        return tuple(self._records)

    def log_veto(
        self, symbol: str, bar: int, side: int, price: float, reason: str, confidence: float = 0.0
    ) -> None:
        self._add(Skipped(VETO, symbol, bar, side, price, reason, confidence))

    def log_hold(
        self, symbol: str, bar: int, side: int, price: float, reason: str, confidence: float = 0.0
    ) -> None:
        """A signal that was strong enough to lean one way but did not trade."""
        self._add(Skipped(HOLD, symbol, bar, side, price, reason, confidence))

    def resolve(
        self, prices: Mapping[str, Sequence[float]], horizon: int | None = None
    ) -> list[Outcome]:
        """Forward return for every record. ``None`` when the series is too short."""
        steps = self.horizon if horizon is None else horizon
        if steps < 1:
            raise ValueError("horizon must be at least 1")
        return [Outcome(rec, _forward(rec, prices.get(rec.symbol), steps)) for rec in self._records]

    def dump(self, path: Path) -> None:
        """Write a snapshot, one JSON object per line. Overwrites, so it stays capped."""
        lines = [json.dumps(asdict(rec), sort_keys=True) for rec in self._records]
        path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

    def _add(self, record: Skipped) -> None:
        if record.side not in (-1, 1):
            raise ValueError("side must be -1 or 1")
        if record.price <= 0:
            raise ValueError("price must be positive")
        self._records.append(record)
        overflow = len(self._records) - self.max_records
        if overflow > 0:
            del self._records[:overflow]


def _forward(record: Skipped, series: Sequence[float] | None, steps: int) -> float | None:
    if series is None:
        return None
    end = record.bar + steps
    if record.bar < 0 or end >= len(series):
        return None
    return record.side * (series[end] / record.price - 1.0)


def summarize(
    outcomes: Sequence[Outcome],
    by: Callable[[Outcome], str] = lambda outcome: outcome.record.kind,
) -> dict[str, Summary]:
    """Group outcomes (by kind unless told otherwise) and average the resolved ones."""
    groups: dict[str, list[Outcome]] = defaultdict(list)
    for outcome in outcomes:
        groups[by(outcome)].append(outcome)
    result: dict[str, Summary] = {}
    for key, items in groups.items():
        returns = [o.forward_return for o in items if o.forward_return is not None]
        if returns:
            mean = sum(returns) / len(returns)
            wins = sum(1 for value in returns if value > 0) / len(returns)
        else:
            mean, wins = None, None
        result[key] = Summary(len(items), len(returns), mean, wins)
    return result
