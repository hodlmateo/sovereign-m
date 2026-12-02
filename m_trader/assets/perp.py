"""Perpetual futures: always open, a funding payment, and a leverage cap."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from m_trader.assets.base import Asset

FUNDING_PERIOD_HOURS = 8.0


@dataclass(frozen=True)
class Perp(Asset):
    taker_fee: float = 0.0005
    maker_fee: float = 0.0002
    base_slippage: float = 0.0004
    vol_coeff: float = 0.10
    impact_coeff: float = 0.0004
    liquidity: float = 2_000_000.0
    min_notional: float = 10.0
    funding_rate: float = 0.0001
    max_leverage: float = 5.0

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.max_leverage < 1.0:
            raise ValueError("max_leverage must be at least 1")

    def is_open(self, now: datetime) -> bool:
        return True

    def funding(
        self, notional: float, side: int, hours: float, rate: float | None = None
    ) -> float:
        """Funding paid over ``hours`` for a position. Positive means the trader pays.

        With a positive rate longs pay and shorts receive.
        """
        if notional < 0 or hours < 0:
            raise ValueError("notional and hours must not be negative")
        if side not in (-1, 1):
            raise ValueError("side must be -1 or 1")
        applied = self.funding_rate if rate is None else rate
        return side * applied * notional * hours / FUNDING_PERIOD_HOURS

    def margin_required(self, notional: float, leverage: float | None = None) -> float:
        """Collateral for a position. Leverage above the cap is refused."""
        used = self.max_leverage if leverage is None else leverage
        if used < 1.0 or used > self.max_leverage:
            raise ValueError(f"leverage must be between 1 and {self.max_leverage:g}")
        return notional / used
