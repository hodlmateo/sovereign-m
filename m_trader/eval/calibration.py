"""Does a confidence of 0.8 win about 80% of the time?

Samples are ``(confidence, won)`` pairs, one per closed trade. Confidence
buckets are equal-width on [0, 1]; the last bucket includes 1.0.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

Sample = tuple[float, bool]


@dataclass(frozen=True)
class Bucket:
    low: float
    high: float
    count: int
    mean_confidence: float | None
    win_rate: float | None

    @property
    def gap(self) -> float | None:
        """Mean confidence minus win rate. Positive means overconfident."""
        if self.mean_confidence is None or self.win_rate is None:
            return None
        return self.mean_confidence - self.win_rate


def _check(samples: Sequence[Sample]) -> None:
    for confidence, _ in samples:
        if not 0.0 <= confidence <= 1.0:
            raise ValueError("confidence must be between 0 and 1")


def calibration_buckets(samples: Sequence[Sample], n_buckets: int = 5) -> list[Bucket]:
    if n_buckets < 1:
        raise ValueError("n_buckets must be at least 1")
    _check(samples)
    members: list[list[Sample]] = [[] for _ in range(n_buckets)]
    for sample in samples:
        members[min(int(sample[0] * n_buckets), n_buckets - 1)].append(sample)
    buckets: list[Bucket] = []
    for index, items in enumerate(members):
        low, high = index / n_buckets, (index + 1) / n_buckets
        if items:
            mean_conf = sum(c for c, _ in items) / len(items)
            win_rate = sum(1 for _, won in items if won) / len(items)
            buckets.append(Bucket(low, high, len(items), mean_conf, win_rate))
        else:
            buckets.append(Bucket(low, high, 0, None, None))
    return buckets


def expected_calibration_error(samples: Sequence[Sample], n_buckets: int = 5) -> float:
    """Sample-weighted average of ``|gap|`` over the buckets. Zero for no samples."""
    if not samples:
        return 0.0
    total = len(samples)
    return sum(
        bucket.count / total * abs(bucket.gap)
        for bucket in calibration_buckets(samples, n_buckets)
        if bucket.gap is not None
    )


def brier_score(samples: Sequence[Sample]) -> float:
    """Mean squared error of confidence against the 0/1 outcome. Lower is better."""
    if not samples:
        raise ValueError("no samples")
    _check(samples)
    return sum((conf - (1.0 if won else 0.0)) ** 2 for conf, won in samples) / len(samples)
