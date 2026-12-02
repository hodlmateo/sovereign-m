"""Binary prediction-market shares. Price is a probability in (0, 1).

There is no trading fee in the default model, the spread is the cost, and a
market stops trading at ``close_time``. Fills never leave the valid price range.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from m_trader.assets.base import Asset, as_utc


@dataclass(frozen=True)
class Poly(Asset):
    taker_fee: float = 0.0
    maker_fee: float = 0.0
    base_slippage: float = 0.010
    vol_coeff: float = 0.20
    impact_coeff: float = 0.010
    liquidity: float = 50_000.0
    min_notional: float = 1.0
    tick: float = 0.01
    close_time: datetime | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if not 0.0 < self.tick < 0.5:
            raise ValueError("tick must be between 0 and 0.5")

    def is_open(self, now: datetime) -> bool:
        return self.close_time is None or as_utc(now) < as_utc(self.close_time)

    def clamp(self, price: float) -> float:
        """Keep a share price inside [tick, 1 - tick]."""
        return min(max(price, self.tick), 1.0 - self.tick)

    def fill_price(self, price: float, side: int, notional: float, vol: float = 0.0) -> float:
        if not 0.0 < price < 1.0:
            raise ValueError("share price must be between 0 and 1")
        return self.clamp(super().fill_price(price, side, notional, vol))
