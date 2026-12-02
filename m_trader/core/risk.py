"""The risk book. It owns exposure, the daily cap, cooldowns, and sizing.

``veto`` is final: it returns a ``Veto`` or ``None`` and nothing in this
package can override it. Only entries are checked. An exit reduces risk and is
never vetoed.

Time is always passed in. Naive datetimes are read as UTC. The daily window is
the UTC date.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone


@dataclass(frozen=True)
class RiskLimits:
    max_gross: float = 1.0
    max_symbol: float = 0.25
    max_group: float = 0.40
    max_entries_per_day: int = 6
    max_daily_loss: float = 0.03
    cooldown: timedelta = timedelta(hours=1)
    cooldown_factor: float = 2.0
    cooldown_max: timedelta = timedelta(hours=24)
    target_vol: float = 0.01
    min_vol: float = 0.002

    def __post_init__(self) -> None:
        for name in ("max_gross", "max_symbol", "max_group", "target_vol", "min_vol"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if self.max_entries_per_day < 1:
            raise ValueError("max_entries_per_day must be at least 1")
        if self.max_daily_loss <= 0:
            raise ValueError("max_daily_loss must be positive")
        if self.cooldown_factor < 1.0:
            raise ValueError("cooldown_factor must be at least 1")
        if self.cooldown < timedelta(0) or self.cooldown_max < self.cooldown:
            raise ValueError("cooldown_max must be at least the base cooldown")


@dataclass(frozen=True)
class Proposal:
    symbol: str
    side: int
    notional: float


@dataclass(frozen=True)
class Veto:
    reasons: tuple[str, ...]

    def __str__(self) -> str:
        return "; ".join(self.reasons)


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


@dataclass
class RiskBook:
    equity: float
    limits: RiskLimits = field(default_factory=RiskLimits)
    groups: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.equity <= 0:
            raise ValueError("equity must be positive")
        self._exposure: dict[str, float] = {}
        self._day: date | None = None
        self._day_start_equity = self.equity
        self._day_pnl = 0.0
        self._day_entries = 0
        self._loss_streak = 0
        self._cooldown_until: datetime | None = None

    def group_of(self, symbol: str) -> str:
        """A symbol with no listed group is its own group."""
        return self.groups.get(symbol, symbol)

    def symbol_exposure(self, symbol: str) -> float:
        return self._exposure.get(symbol, 0.0)

    def group_exposure(self, group: str) -> float:
        return sum(
            value for symbol, value in self._exposure.items() if self.group_of(symbol) == group
        )

    def gross_exposure(self) -> float:
        return sum(self._exposure.values())

    @property
    def loss_streak(self) -> int:
        return self._loss_streak

    def cooldown_until(self) -> datetime | None:
        return self._cooldown_until

    def entries_today(self, now: datetime) -> int:
        self._roll(now)
        return self._day_entries

    def headroom(self, symbol: str) -> float:
        """Largest new notional that no exposure cap would reject."""
        eq = self.equity
        room = min(
            self.limits.max_symbol * eq - self.symbol_exposure(symbol),
            self.limits.max_group * eq - self.group_exposure(self.group_of(symbol)),
            self.limits.max_gross * eq - self.gross_exposure(),
        )
        return max(room, 0.0)

    def size(self, symbol: str, vol: float) -> float:
        """Notional scaled down as volatility rises, then clipped to headroom.

        ``vol`` is the per-bar return volatility. The raw size is
        ``equity * target_vol / vol``, so a position's one-bar volatility
        contributes about ``target_vol`` of equity.
        """
        if vol < 0:
            raise ValueError("vol must not be negative")
        raw = self.equity * self.limits.target_vol / max(vol, self.limits.min_vol)
        return min(raw, self.headroom(symbol))

    def veto(self, proposal: Proposal, now: datetime) -> Veto | None:
        self._roll(now)
        moment = _utc(now)
        reasons: list[str] = []
        if proposal.side not in (-1, 1):
            reasons.append("side must be long or short")
        if proposal.notional <= 0:
            reasons.append("notional must be positive")
        if self._cooldown_until is not None and moment < self._cooldown_until:
            reasons.append(f"cooldown until {self._cooldown_until.isoformat()}")
        if self._day_entries >= self.limits.max_entries_per_day:
            reasons.append(f"daily entry cap {self.limits.max_entries_per_day} reached")
        if self._day_pnl <= -self.limits.max_daily_loss * self._day_start_equity:
            reasons.append("daily loss cap reached")
        eq = self.equity
        group = self.group_of(proposal.symbol)
        if self.symbol_exposure(proposal.symbol) + proposal.notional > self.limits.max_symbol * eq:
            reasons.append(f"symbol exposure over {self.limits.max_symbol:.0%} of equity")
        if self.group_exposure(group) + proposal.notional > self.limits.max_group * eq:
            reasons.append(f"group {group} exposure over {self.limits.max_group:.0%} of equity")
        if self.gross_exposure() + proposal.notional > self.limits.max_gross * eq:
            reasons.append(f"gross exposure over {self.limits.max_gross:.0%} of equity")
        return Veto(tuple(reasons)) if reasons else None

    def open_position(self, symbol: str, notional: float, now: datetime) -> None:
        if notional <= 0:
            raise ValueError("notional must be positive")
        self._roll(now)
        self._exposure[symbol] = self.symbol_exposure(symbol) + notional
        self._day_entries += 1

    def close_position(
        self, symbol: str, pnl: float, now: datetime, fraction: float = 1.0
    ) -> None:
        """Book a close. A full close counts as a win or a loss for the cooldown.

        A partial close books its pnl but leaves the streak alone, so a winning
        partial cannot hide a later losing stop.
        """
        if not 0.0 < fraction <= 1.0:
            raise ValueError("fraction must be in (0, 1]")
        if self.symbol_exposure(symbol) <= 0:
            raise ValueError(f"no open position in {symbol}")
        self._roll(now)
        self.equity += pnl
        self._day_pnl += pnl
        remaining = self._exposure[symbol] * (1.0 - fraction)
        if fraction == 1.0 or remaining <= 1e-12:
            del self._exposure[symbol]
            self._settle_streak(pnl, now)
        else:
            self._exposure[symbol] = remaining

    def _settle_streak(self, pnl: float, now: datetime) -> None:
        if pnl >= 0:
            self._loss_streak = 0
            return
        self._loss_streak += 1
        scale = self.limits.cooldown_factor ** (self._loss_streak - 1)
        length = min(self.limits.cooldown * scale, self.limits.cooldown_max)
        until = _utc(now) + length
        if self._cooldown_until is None or until > self._cooldown_until:
            self._cooldown_until = until

    def _roll(self, now: datetime) -> None:
        today = _utc(now).date()
        if self._day != today:
            self._day = today
            self._day_start_equity = self.equity
            self._day_pnl = 0.0
            self._day_entries = 0
