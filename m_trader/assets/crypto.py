"""Spot crypto: always open, wider spreads, volatility-sensitive slippage."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from m_trader.assets.base import Asset


@dataclass(frozen=True)
class Crypto(Asset):
    taker_fee: float = 0.0010
    maker_fee: float = 0.0008
    base_slippage: float = 0.0005
    vol_coeff: float = 0.10
    impact_coeff: float = 0.0005
    liquidity: float = 1_000_000.0
    min_notional: float = 10.0

    def is_open(self, now: datetime) -> bool:
        return True
