"""Cash equities: regular hours only, Monday to Friday, New York time.

Early closes are not modeled. Pass ``holidays`` to close the market on a date.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from m_trader.assets.base import Asset, as_utc

NEW_YORK = ZoneInfo("America/New_York")
OPEN = time(9, 30)
CLOSE = time(16, 0)


@dataclass(frozen=True)
class Equity(Asset):
    taker_fee: float = 0.0002
    maker_fee: float = 0.0002
    base_slippage: float = 0.0002
    vol_coeff: float = 0.05
    impact_coeff: float = 0.0002
    liquidity: float = 5_000_000.0
    min_notional: float = 1.0
    holidays: frozenset[date] = frozenset()

    def is_open(self, now: datetime) -> bool:
        local = as_utc(now).astimezone(NEW_YORK)
        if local.weekday() >= 5 or local.date() in self.holidays:
            return False
        return OPEN <= local.time() < CLOSE
