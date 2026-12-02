"""Read a desk ``ledger.db`` without ever writing to it.

The file is opened with ``mode=ro`` and ``PRAGMA query_only``. A missing file is
an error, never a new empty database. Every read is a plain SELECT.

The ledger is read as it is. A missing table or column becomes ``None`` or an
empty list, and a note says what was missing. ``decisions.reason`` and
``decisions.veto_reason`` are optional and not noted when absent; the report then
takes a veto reason from the votes, or calls it "unspecified". Vote JSON that cannot be read is
counted and skipped, never guessed at.

Vote JSON is expected as a list of objects (or an object that maps a voter name
to one). Each vote object may have ``voter`` (or ``name``, ``role``, ``bot``),
``direction`` (or ``side``, ``vote``, ``dir``; a number, or long, short, hold,
buy, sell), ``confidence`` (or ``conf``; a number from 0 to 1), ``veto`` (a
boolean) or ``allow`` (a boolean), and ``reason``.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from m_trader.adapters.prices import parse_ts

_VOTER_KEYS = ("voter", "name", "role", "bot")
_DIRECTION_KEYS = ("direction", "side", "vote", "dir")
_CONFIDENCE_KEYS = ("confidence", "conf")
_LONG = {"long", "buy", "up", "bull", "bullish"}
_SHORT = {"short", "sell", "down", "bear", "bearish"}
_FLAT = {"hold", "flat", "none", "abstain", "neutral", "skip", "no_trade"}
_TRUE = {"1", "true", "yes", "y", "t", "executed", "filled"}
_FALSE = {"0", "false", "no", "n", "f", "", "none", "vetoed", "blocked"}

POSITION_COLUMNS = (
    "symbol", "qty", "entry_price", "opened_at", "closed_at", "exit_price", "pnl",
    "close_reason", "entry_votes",
)
DECISION_COLUMNS = ("ts", "symbol", "votes", "final", "executed", "reason", "veto_reason")
DECISION_OPTIONAL = frozenset({"reason", "veto_reason"})
TRADE_COLUMNS = ("ts", "symbol", "side", "qty", "price", "fee")
TICK_COLUMNS = ("ts", "symbol", "price")


@dataclass(frozen=True)
class LedgerVote:
    voter: str
    direction: int | None
    confidence: float | None
    veto: bool
    reason: str


@dataclass(frozen=True)
class Position:
    symbol: str | None
    qty: float | None
    entry_price: float | None
    opened_at: float | None
    closed_at: float | None
    exit_price: float | None
    pnl: float | None
    close_reason: str | None
    entry_votes: tuple[LedgerVote, ...] | None
    votes_status: str

    @property
    def is_closed(self) -> bool:
        return self.closed_at is not None and self.exit_price is not None

    @property
    def side(self) -> int | None:
        if self.qty is None or self.qty == 0:
            return None
        return 1 if self.qty > 0 else -1


@dataclass(frozen=True)
class Decision:
    ts: float | None
    symbol: str | None
    votes: tuple[LedgerVote, ...] | None
    votes_status: str
    final: Any
    executed: Any
    reason: str | None


@dataclass(frozen=True)
class Trade:
    ts: float | None
    symbol: str | None
    side: str | None
    qty: float | None
    price: float | None
    fee: float | None


@dataclass(frozen=True)
class Tick:
    ts: float | None
    symbol: str | None
    price: float | None


@dataclass(frozen=True)
class Ledger:
    positions: tuple[Position, ...] = ()
    decisions: tuple[Decision, ...] = ()
    trades: tuple[Trade, ...] = ()
    ticks: tuple[Tick, ...] = ()
    malformed_position_votes: int = 0
    malformed_decision_votes: int = 0
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def closed_positions(self) -> tuple[Position, ...]:
        return tuple(pos for pos in self.positions if pos.is_closed)


def connect_readonly(path: str | Path) -> sqlite3.Connection:
    """Open ``path`` read-only. Raises ``sqlite3.OperationalError`` if it does not exist."""
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("PRAGMA query_only = ON")
    return conn


def read_ledger(path: str | Path, *, with_ticks: bool = False) -> Ledger:
    """Read positions, decisions, and trades. Ticks are large, so they are opt-in."""
    notes: list[str] = []
    conn = connect_readonly(path)
    try:
        positions_raw = _rows(conn, "positions", POSITION_COLUMNS, notes)
        decisions_raw = _rows(
            conn, "decisions", DECISION_COLUMNS, notes, optional=DECISION_OPTIONAL
        )
        trades_raw = _rows(conn, "trades", TRADE_COLUMNS, notes)
        ticks_raw = _rows(conn, "ticks", TICK_COLUMNS, notes) if with_ticks else []
    finally:
        conn.close()
    positions: list[Position] = []
    bad_position_votes = 0
    for row in positions_raw:
        votes, status = parse_votes(row["entry_votes"])
        bad_position_votes += status == "malformed"
        positions.append(
            Position(
                symbol=_text(row["symbol"]),
                qty=_num(row["qty"]),
                entry_price=_num(row["entry_price"]),
                opened_at=parse_ts(row["opened_at"]),
                closed_at=parse_ts(row["closed_at"]),
                exit_price=_num(row["exit_price"]),
                pnl=_num(row["pnl"]),
                close_reason=_text(row["close_reason"]),
                entry_votes=votes,
                votes_status=status,
            )
        )
    decisions: list[Decision] = []
    bad_decision_votes = 0
    for row in decisions_raw:
        votes, status = parse_votes(row["votes"])
        bad_decision_votes += status == "malformed"
        decisions.append(
            Decision(
                ts=parse_ts(row["ts"]),
                symbol=_text(row["symbol"]),
                votes=votes,
                votes_status=status,
                final=row["final"],
                executed=row["executed"],
                reason=_text(row["reason"]) or _text(row["veto_reason"]),
            )
        )
    trades = [
        Trade(
            ts=parse_ts(row["ts"]),
            symbol=_text(row["symbol"]),
            side=_text(row["side"]),
            qty=_num(row["qty"]),
            price=_num(row["price"]),
            fee=_num(row["fee"]),
        )
        for row in trades_raw
    ]
    ticks = [
        Tick(ts=parse_ts(row["ts"]), symbol=_text(row["symbol"]), price=_num(row["price"]))
        for row in ticks_raw
    ]
    positions.sort(key=lambda p: (p.opened_at is None, p.opened_at or 0.0, p.symbol or ""))
    decisions.sort(key=lambda d: (d.ts is None, d.ts or 0.0, d.symbol or ""))
    return Ledger(
        positions=tuple(positions),
        decisions=tuple(decisions),
        trades=tuple(trades),
        ticks=tuple(ticks),
        malformed_position_votes=bad_position_votes,
        malformed_decision_votes=bad_decision_votes,
        notes=tuple(notes),
    )


def _rows(
    conn: sqlite3.Connection,
    table: str,
    wanted: Sequence[str],
    notes: list[str],
    optional: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?", (table,)
    ).fetchone()
    if not exists:
        notes.append(f"table {table} is missing")
        return []
    present = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
    have = [name for name in wanted if name in present]
    absent = [name for name in wanted if name not in present and name not in optional]
    if absent:
        notes.append(f"table {table} has no column: " + ", ".join(absent))
    if not have:
        return []
    cols = ", ".join(f'"{name}"' for name in have)
    out = []
    for values in conn.execute(f'SELECT {cols} FROM "{table}"'):
        row: dict[str, Any] = dict.fromkeys(wanted)
        row.update(zip(have, values))
        out.append(row)
    return out


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, (bool, bytes)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
    text = text.strip()
    return text or None


def action_side(value: Any) -> int | None:
    """+1 long, -1 short, 0 hold or nothing, ``None`` when it cannot be read."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return None if math.isnan(number) else (number > 0) - (number < 0)
    text = str(value).strip().lower()
    if text in _LONG:
        return 1
    if text in _SHORT:
        return -1
    if text in _FLAT:
        return 0
    try:
        number = float(text)
    except ValueError:
        return None
    return None if math.isnan(number) else (number > 0) - (number < 0)


def executed_flag(value: Any) -> bool | None:
    """True or False for a yes/no executed value, ``None`` when it is not one."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1 if value in (0, 1) else None
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return None


def parse_votes(raw: Any) -> tuple[tuple[LedgerVote, ...] | None, str]:
    """Returns ``(votes, status)``. Status is ``ok``, ``none`` (no data), or ``malformed``."""
    if raw is None:
        return None, "none"
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    if not isinstance(raw, str):
        return None, "malformed"
    if not raw.strip():
        return None, "none"
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, RecursionError):
        return None, "malformed"
    if isinstance(data, dict):
        items = []
        for name, item in data.items():
            if not isinstance(item, dict):
                return None, "malformed"
            items.append({"voter": name, **item})
    elif isinstance(data, list):
        items = data
    else:
        return None, "malformed"
    votes: list[LedgerVote] = []
    for item in items:
        vote = _vote(item)
        if vote is None:
            return None, "malformed"
        votes.append(vote)
    return tuple(votes), "ok"


def _vote(item: Any) -> LedgerVote | None:
    if not isinstance(item, dict):
        return None
    keys = {str(key).lower(): value for key, value in item.items()}
    voter = next((_text(keys[k]) for k in _VOTER_KEYS if k in keys), None) or ""
    direction = None
    for key in _DIRECTION_KEYS:
        if key in keys:
            direction = action_side(keys[key])
            break
    confidence = None
    for key in _CONFIDENCE_KEYS:
        if key in keys:
            raw = keys[key]
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                return None
            if not math.isfinite(raw) or not 0.0 <= raw <= 1.0:
                return None
            confidence = float(raw)
            break
    veto = keys.get("veto") is True or keys.get("allow") is False
    return LedgerVote(voter, direction, confidence, veto, _text(keys.get("reason")) or "")


def mean_confidence(votes: Sequence[LedgerVote] | None) -> float | None:
    """Mean confidence over the votes that took a side and gave a confidence.

    An abstention (direction 0) is left out. A vote with no readable direction
    is kept, since it did give a number. ``None`` when no vote qualifies.
    """
    if not votes:
        return None
    values = [v.confidence for v in votes if v.confidence is not None and v.direction != 0]
    return sum(values) / len(values) if values else None
