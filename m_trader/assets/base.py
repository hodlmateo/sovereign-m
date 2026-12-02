"""What an asset class costs and when it trades.

``Asset`` holds the shared cost model. Fees and slippage are fractions of
notional, so the risk book and the exits can stay in one unit. Subclasses set
the numbers and the trading hours. All numbers here are invented defaults, not
quotes from any venue.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone


def as_utc(moment: datetime) -> datetime:
    """Naive datetimes are read as UTC."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


@dataclass(frozen=True)
class Asset(ABC):
    symbol: str
    group: str = ""
    taker_fee: float = 0.0
    maker_fee: float = 0.0
    base_slippage: float = 0.0
    vol_coeff: float = 0.0
    impact_coeff: float = 0.0
    liquidity: float = 0.0
    min_notional: float = 1.0

    def __post_init__(self) -> None:
        if not self.symbol:
            raise ValueError("symbol must not be empty")
        if not self.group:
            object.__setattr__(self, "group", self.symbol)
        for name in (
            "taker_fee",
            "maker_fee",
            "base_slippage",
            "vol_coeff",
            "impact_coeff",
            "liquidity",
        ):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must not be negative")
        if self.min_notional <= 0:
            raise ValueError("min_notional must be positive")

    def fees(self, notional: float, *, maker: bool = False) -> float:
        """Fee in quote currency for one fill of ``notional``."""
        if notional < 0:
            raise ValueError("notional must not be negative")
        return notional * (self.maker_fee if maker else self.taker_fee)

    def slippage(self, notional: float, vol: float = 0.0) -> float:
        """Adverse price move as a fraction of price. Never negative.

        A fixed spread cost, plus a term that grows with per-bar volatility,
        plus a market-impact term that grows with size against ``liquidity``.
        """
        if notional < 0 or vol < 0:
            raise ValueError("notional and vol must not be negative")
        impact = self.impact_coeff * notional / self.liquidity if self.liquidity else 0.0
        return self.base_slippage + self.vol_coeff * vol + impact

    def fill_price(self, price: float, side: int, notional: float, vol: float = 0.0) -> float:
        """Price after slippage. A buy fills higher, a sell fills lower."""
        if side not in (-1, 1):
            raise ValueError("side must be -1 or 1")
        return price * (1.0 + side * self.slippage(notional, vol))

    def round_trip_cost(self, notional: float, vol: float = 0.0) -> float:
        """Fees and slippage to get in and out once, in quote currency."""
        slip = self.slippage(notional, vol) * notional
        return 2.0 * (self.fees(notional) + slip)

    def min_size(self) -> float:
        """Smallest order notional the venue accepts."""
        return self.min_notional

    @abstractmethod
    def is_open(self, now: datetime) -> bool:
        """Whether new orders can fill at ``now``."""
