"""Build a fixture ledger.db and candle files in a temp dir. Test helper, not package code."""

from __future__ import annotations

import csv
import json
import random
import sqlite3
from pathlib import Path

T0 = 1_700_000_000
STEP = 3600
HORIZON = 10

POSITIONS_SQL = (
    "CREATE TABLE positions (symbol TEXT, qty REAL, entry_price REAL, opened_at REAL, "
    "closed_at REAL, exit_price REAL, pnl REAL, close_reason TEXT, entry_votes TEXT)"
)
DECISIONS_SQL = (
    "CREATE TABLE decisions (ts REAL, symbol TEXT, votes TEXT, final TEXT, executed INTEGER, "
    "reason TEXT)"
)
TRADES_SQL = "CREATE TABLE trades (ts REAL, symbol TEXT, side TEXT, qty REAL, price REAL, fee REAL)"
TICKS_SQL = "CREATE TABLE ticks (ts REAL, symbol TEXT, price REAL)"


def closes(n: int = 400, seed: int = 42) -> list[float]:
    rng = random.Random(seed)
    out, price = [], 100.0
    for _ in range(n):
        price *= 1.0 + rng.gauss(0.0, 0.01)
        out.append(round(price, 4))
    return out


def write_candles(path: Path, series: list[float], symbol: str | None = None) -> Path:
    rows = []
    for i, close in enumerate(series):
        open_ = series[i - 1] if i else close
        row = {"ts": T0 + i * STEP, "open": open_, "high": max(open_, close) * 1.001,
               "low": min(open_, close) * 0.999, "close": close}
        if symbol:
            row["symbol"] = symbol
        rows.append(row)
    if path.suffix == ".json":
        path.write_text(json.dumps(rows), encoding="utf-8")
    else:
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    return path


def make_db(path: Path, *, positions=(), decisions=(), trades=(), ticks=(), schema=None) -> Path:
    schema = schema or [POSITIONS_SQL, DECISIONS_SQL, TRADES_SQL, TICKS_SQL]
    conn = sqlite3.connect(path)
    try:
        for statement in schema:
            conn.execute(statement)
        for table, rows in (("positions", positions), ("decisions", decisions),
                            ("trades", trades), ("ticks", ticks)):
            for row in rows:
                cols = ", ".join(row)
                marks = ", ".join("?" for _ in row)
                conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(row.values()))
        conn.commit()
    finally:
        conn.close()
    return path


def votes_json(confidence: float, direction: int = 1) -> str:
    return json.dumps([
        {"voter": "trend", "direction": direction, "confidence": confidence},
        {"voter": "skeptic", "direction": "long" if direction > 0 else "short",
         "confidence": confidence},
        {"voter": "idle", "direction": 0, "confidence": 0.0},
    ])


def position(series, bar, hold=4, *, conf=0.5, win=True, symbol="AAA", votes="auto",
             closed=True) -> dict:
    return {
        "symbol": symbol, "qty": 1.0, "entry_price": series[bar],
        "opened_at": T0 + bar * STEP + 60,
        "closed_at": T0 + (bar + hold) * STEP + 60 if closed else None,
        "exit_price": series[bar + hold] if closed else None,
        "pnl": (1.0 if win else -1.0) if closed else None,
        "close_reason": "time exit" if closed else None,
        "entry_votes": votes_json(conf) if votes == "auto" else votes,
    }


def decision(bar, side, *, reason, executed=0, symbol="AAA", votes=None) -> dict:
    return {
        "ts": T0 + bar * STEP + 600, "symbol": symbol,
        "votes": votes if votes is not None else json.dumps(
            [{"voter": "risk", "direction": 0, "confidence": 1.0, "veto": True,
              "reason": reason}]),
        "final": "long" if side > 0 else "short", "executed": executed, "reason": reason,
    }


def final_json(action, score=0.0, reason="scored sum"):
    """A ``decisions.final`` object in the desk's real shape."""
    return json.dumps({
        "action": action,
        "size_usd": 0.0,
        "expected_move_pct": 0.0,
        "exit_reason": None,
        "vol_ok": True,
        "vol_blocked": False,
        "strategy": "scored",
        "score": score,
        "reason": reason,
    })


def desk_votes(actions: dict) -> str:
    """``decisions.votes``: voter name to ``{action, reason, provider}``."""
    return json.dumps({
        name: {"action": action, "reason": "sample", "label": "hybrid rules", "provider": "rules"}
        for name, action in actions.items()
    })


def entry_votes(pairs) -> str:
    """``positions.entry_votes``: roles with a vote and no confidence."""
    return json.dumps({"roles": [{"role": role, "vote": vote} for role, vote in pairs]})


def forward(series, bar):
    return series[bar + HORIZON] / series[bar] - 1.0


def scenario(directory: Path, *, prefix="") -> tuple[Path, Path, list[float]]:
    """A ledger with a known answer.

    Reason A vetoes only trades that went on to lose (the veto helped). Reason B vetoes
    only trades that went on to win (the veto cost money). Reason C has five trades.
    Confidence levels have win rates that match them. Returns (ledger, candles, series).
    """
    series = closes()
    candles = write_candles(directory / f"{prefix}candles.csv", series, symbol="AAA")
    decisions = []
    for k in range(40):
        bar = 10 + 7 * k
        sign = 1 if forward(series, bar) > 0 else -1
        decisions.append(decision(bar, -sign, reason=f"range {0.10 + k / 1000:.3f} over 0.080"))
        bar_b = bar + 3
        sign_b = 1 if forward(series, bar_b) > 0 else -1
        decisions.append(decision(bar_b, sign_b, reason=f"cooldown {k + 1} bars left"))
    for k in range(5):
        bar = 20 + 11 * k
        decisions.append(decision(bar, 1, reason=f"size {3 + k} over max 2"))
    decisions.append(decision(40, 1, reason="none", executed=1))
    decisions.append({**decision(41, 1, reason="none"), "final": "hold"})
    positions = []
    bar = 10
    for conf in (0.15, 0.35, 0.55, 0.75, 0.95):
        winners = round(conf * 12)
        for k in range(12):
            positions.append(position(series, bar, conf=conf, win=k < winners))
            bar += 5
    positions.append(position(series, 330, closed=False))
    positions.append(position(series, 340, votes="{not json"))
    positions.append(position(series, 350, votes=None))
    ledger = make_db(directory / f"{prefix}ledger.db", positions=positions, decisions=decisions)
    return ledger, candles, series
