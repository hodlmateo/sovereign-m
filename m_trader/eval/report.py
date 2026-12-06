"""Read-only report: does the veto, the score, and the strategy beat chance?

    python -m m_trader.eval.report --ledger LEDGER --prices CANDLES --out report.md
        [--control-ledger DESK_D_LEDGER] [--horizon 10] [--runs 1000] [--seed 0]
        [--cost 0.002] [--min-n 30]

It opens each ledger read-only and reads candles from a local file. It writes
one file, the report. The report has no clock in it, so the same inputs and the
same seed give the same text.

Costs are assumed, not venue figures. Every number in the report comes from the
files you pass in. The report makes no claim about any desk it was not given.
"""

from __future__ import annotations

import argparse
import math
import re
import sqlite3
import statistics
import sys
from bisect import bisect_right
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from m_trader import DISCLAIMER
from m_trader.adapters.ledger_sqlite import (
    Ledger,
    Position,
    action_side,
    executed_flag,
    read_ledger,
)
from m_trader.adapters.prices import Candles, PriceFileError, load_candles
from m_trader.eval.control import (
    candle_interval,
    compare_timed,
    compound,
    covers_window,
)
from m_trader.eval.counterfactual import CounterfactualLog, Outcome, summarize

DEFAULT_COST = 0.002
Z_SIGNIFICANT = 2.0
BEAT_RANDOM = 0.95
WORSE_THAN_RANDOM = 0.05
BORDERLINE_WORSE = 0.10
SCORE_WINDOW_S = 15 * 60
ET = ZoneInfo("America/New_York")
LONG_ONLY = "long-only"
RANDOM_SIDE = "random side (includes shorts)"
_FILL = re.compile(r"^(buy|sell)\b", re.IGNORECASE)


def _pct(value: float | None, signed: bool = True) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100:+.2f}%" if signed else f"{value * 100:.1f}%"


def _table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(" --- " for _ in headers) + "|"]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return lines


def _stderr(values: Sequence[float]) -> float | None:
    if len(values) < 2:
        return None
    return statistics.stdev(values) / math.sqrt(len(values))


def _z(mean: float, se: float | None) -> float:
    if se is None:
        return 0.0
    if se == 0:
        return math.copysign(math.inf, mean) if mean else 0.0
    return mean / se


def build_report(
    ledger: Ledger,
    candles: Candles,
    *,
    control: Ledger | None = None,
    ledger_name: str = "ledger.db",
    control_name: str = "control ledger",
    horizon: int = 10,
    runs: int = 1000,
    seed: int = 0,
    cost: float = DEFAULT_COST,
    min_n: int = 30,
    n_buckets: int = 5,
) -> str:
    lines = [
        "# Does it beat chance? Paper desk report",
        "",
        DISCLAIMER,
        "",
        "This report only says what the files you gave it say. It makes no claim about "
        "any other desk or any future run.",
        "",
    ]
    lines += _head(ledger, control)
    lines += _inputs(ledger, candles, control, ledger_name, control_name,
                     horizon, runs, seed, cost, min_n)
    if not ledger.closed_positions and not ledger.decisions:
        lines += ["", "**No data.** The ledger has no closed positions and no decisions. "
                  "There is nothing to report."]
    lines += _veto_section(ledger, candles, horizon, min_n)
    lines += _calibration_section(ledger, n_buckets, min_n)
    lines += _control_section(ledger, control, candles, control_name, runs, seed, cost, min_n)
    return "\n".join(lines).rstrip() + "\n"


def _dollars(value: float) -> str:
    return f"{value:+.4f}"


def _totals_line(label: str, ledger: Ledger) -> str:
    """Closed-trade count, wins, and summed pnl, straight from ``positions.pnl``."""
    closed = ledger.closed_positions
    wins = sum(1 for position in closed if position.pnl is not None and position.pnl > 0)
    summed = sum(position.pnl for position in closed if position.pnl is not None)
    return (f"{label}: {len(closed)} closed trades, {wins} wins, "
            f"summed pnl {_dollars(summed)} dollars.")


def _head(ledger: Ledger, control: Ledger | None = None) -> list[str]:
    """Ledger totals, then malformed-vote and blocked-by counts."""
    lines = [_totals_line("Ledger totals", ledger)]
    if control is not None:
        lines.append(_totals_line("Desk D totals", control))
    bad = ledger.malformed_position_votes + ledger.malformed_decision_votes
    lines.append(
        f"Vote JSON skipped as malformed: {bad}"
        f" ({ledger.malformed_position_votes} on positions,"
        f" {ledger.malformed_decision_votes} on decisions)."
    )
    counts: dict[str, int] = {}
    for decision in ledger.decisions:
        if decision.block_key:
            counts[decision.block_key] = counts.get(decision.block_key, 0) + 1
    if counts:
        parts = [
            f"{name} {counts[name]}"
            for name in sorted(counts, key=lambda name: (-counts[name], name))
        ]
        lines.append("Blocked by: " + "; ".join(parts) + ".")
    else:
        lines.append("Blocked by: no blocked decisions.")
    lines.append("")
    return lines


def _inputs(ledger, candles, control, ledger_name, control_name,
            horizon, runs, seed, cost, min_n) -> list[str]:
    lines = ["## Inputs", ""]
    lines.append(
        f"- Ledger `{ledger_name}`: {len(ledger.positions)} positions "
        f"({len(ledger.closed_positions)} closed), {len(ledger.decisions)} decisions, "
        f"{len(ledger.trades)} trades."
    )
    if control is not None:
        lines.append(
            f"- Control ledger (Desk D) `{control_name}`: {len(control.positions)} positions "
            f"({len(control.closed_positions)} closed)."
        )
    symbols = ", ".join(candles.symbols()) or "none"
    lines.append(
        f"- Prices: {candles.count} candles. Symbols: {symbols}. "
        f"Unreadable candle rows skipped: {candles.skipped}."
    )
    if candles.symbolless and candles.count:
        lines.append(
            "- Warning: the price file has no symbol. Its one series is used for every symbol. "
            "That is only right if the desk trades one symbol."
        )
    lines.append(f"- Forward-return horizon: {horizon} candles.")
    lines.append(f"- Random control: {runs} seeded runs, seed {seed}.")
    lines.append(
        f"- Costs: {cost * 100:.2f}% per round trip. Assumed, not venue figures."
    )
    lines.append(f"- Smallest N that can support a conclusion: {min_n}.")
    problems = list(ledger.notes)
    if control is not None:
        problems += [f"control: {note}" for note in control.notes]
    for note in problems:
        lines.append(f"- Ledger note: {note}.")
    return lines


# ---- 1. veto ---------------------------------------------------------------------------

_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _reason_key(text: str) -> str:
    """Numbers become ``#`` so 'size 3 over max 2' and 'size 4 over max 2' group together."""
    return _NUMBER.sub("#", text)


def _decision_reason(decision) -> str:
    key = getattr(decision, "block_key", None)
    if key:
        return key
    if decision.reason:
        return _reason_key(decision.reason)
    for vote in decision.votes or ():
        if vote.veto:
            label = f"{vote.voter}: {vote.reason}" if vote.reason else vote.voter
            return _reason_key(label)
    return "unspecified"


def _is_skipped(value) -> bool:
    return isinstance(value, str) and value.strip().lower().startswith("skipped:")


def _fill_side(value) -> int | None:
    """``BUY (full)`` or ``SELL (full)`` as a side. Other text is not a fill."""
    if not isinstance(value, str) or "full" not in value.lower():
        return None
    match = _FILL.match(value.strip())
    if match is None:
        return None
    return 1 if match.group(1).lower() == "buy" else -1


def _vetoed_side(decision) -> tuple[int | None, str]:
    final = action_side(decision.final)
    if final is None:
        return None, "unknown"
    if _is_skipped(decision.executed):
        if final == 0:
            return None, "no_direction"
        return final, "vetoed"
    if final == 0:
        return None, "no_direction"
    flag = executed_flag(decision.executed)
    if flag is True:
        return None, "executed"
    if flag is False:
        return final, "vetoed"
    fill = _fill_side(decision.executed)
    if fill is not None:
        return (None, "executed") if fill == final else (final, "vetoed")
    executed = action_side(decision.executed)
    if executed is None:
        return None, "unknown"
    return (None, "executed") if executed == final else (final, "vetoed")


def _veto_section(ledger: Ledger, candles: Candles, horizon: int, min_n: int) -> list[str]:
    lines = ["", "## 1. Does the veto help?", ""]
    if not ledger.decisions:
        return lines + ["**No data.** The ledger has no decisions."]
    counts = {"executed": 0, "no_direction": 0, "unknown": 0, "vetoed": 0}
    closes: dict[str, list[float]] = {}
    stamps: dict[str, list[float]] = {}
    outside = no_prices = 0
    log = CounterfactualLog(horizon=horizon, max_records=len(ledger.decisions) + 1)
    for decision in ledger.decisions:
        side, status = _vetoed_side(decision)
        counts[status] += 1
        if side is None:
            continue
        series = candles.for_symbol(decision.symbol) if decision.symbol else None
        if series is None or decision.ts is None:
            no_prices += 1
            continue
        key = decision.symbol
        if key not in closes:
            closes[key] = [c.close for c in series]
            stamps[key] = [c.ts for c in series]
        index = bisect_right(stamps[key], decision.ts) - 1
        if index < 0 or decision.ts > stamps[key][-1]:
            outside += 1
            continue
        log.log_veto(key, index, side, closes[key][index], _decision_reason(decision), 0.0)
    lines.append(
        f"Decisions read: {len(ledger.decisions)}. Executed as decided: {counts['executed']}. "
        f"Decided to hold: {counts['no_direction']}. Cannot tell: {counts['unknown']}. "
        f"Final differs from executed: {counts['vetoed']}."
    )
    lines.append(
        f"Of those {counts['vetoed']}, {no_prices} have no prices for their symbol or no time, "
        f"and {outside} fall outside the price file."
    )
    outcomes = log.resolve(closes, horizon)
    resolved = [o for o in outcomes if o.forward_return is not None]
    lines.append(
        f"Used: {len(outcomes)}. With a full {horizon}-candle look-ahead: {len(resolved)}."
    )
    if not outcomes:
        return lines + ["", "**No data.** No vetoed trade could be matched to a price."]
    lines += [
        "",
        "Forward return is the price move over the horizon, in the direction the desk "
        "would have traded. Costs are not subtracted. A negative mean means the veto "
        "blocked trades that lost on average, so the veto helped.",
        "",
    ]
    by_reason: dict[str, list[Outcome]] = {}
    for outcome in outcomes:
        by_reason.setdefault(outcome.record.reason, []).append(outcome)
    summaries = summarize(outcomes, by=lambda o: o.record.reason)
    overall = summarize(outcomes, by=lambda o: "all")["all"]
    rows = []
    notes: list[str] = []
    order = sorted(summaries, key=lambda name: (-summaries[name].count, name))
    for name in order:
        summary = summaries[name]
        values = [o.forward_return for o in by_reason[name] if o.forward_return is not None]
        rows.append(_veto_row(f"`{name}`", summary))
        notes.append(f"- `{name}`: {_veto_verdict(summary, values, min_n)}")
    all_values = [o.forward_return for o in resolved]
    rows.append(_veto_row("**All reasons**", overall))
    lines += _table(
        ["Reason", "N", "N with look-ahead", "Mean forward return", "Would have won"], rows
    )
    lines += ["", "Verdicts:", ""] + notes
    lines.append(f"- All reasons together: {_veto_verdict(overall, all_values, min_n)}")
    return lines


def _veto_row(label, summary) -> list[object]:
    return [
        label,
        summary.count,
        summary.resolved,
        _pct(summary.mean_return),
        _pct(summary.win_rate, signed=False),
    ]


def _veto_verdict(summary, values: Sequence[float], min_n: int) -> str:
    if summary.resolved < min_n or summary.mean_return is None:
        return f"N={summary.resolved} is too small to conclude."
    mean = summary.mean_return
    z = _z(mean, _stderr(values))
    if z <= -Z_SIGNIFICANT:
        return f"N={summary.resolved}. Helped. The blocked trades lost on average ({_pct(mean)})."
    if z >= Z_SIGNIFICANT:
        return (f"N={summary.resolved}. Cost money. The blocked trades would have won on "
                f"average ({_pct(mean)}).")
    return (f"N={summary.resolved}. Not different from chance. The mean is {_pct(mean)}. "
            "That is within the noise.")


# ---- 2. role votes and score buckets ---------------------------------------------------

def _wins(position: Position) -> bool | None:
    if position.pnl is not None:
        return position.pnl > 0
    if position.side is None or not position.entry_price or position.exit_price is None:
        return None
    return position.side * (position.exit_price - position.entry_price) > 0


def _score_band(score: float) -> str:
    """Fixed bands. Score is not a probability, so these are not 0-1 confidence bins."""
    edges = (
        (-2.0, "below -2"),
        (-1.0, "-2 to -1"),
        (0.0, "-1 to 0"),
        (1.0, "0 to 1"),
        (2.0, "1 to 2"),
    )
    for edge, label in edges:
        if score < edge:
            return label
    return "2 and above"


def _entry_score(position: Position, ledger: Ledger) -> float | None:
    """Score of the latest same-side decision in the 15 minutes before the open."""
    side = position.side
    if side not in (1, -1) or position.opened_at is None or not position.symbol:
        return None
    best_ts: float | None = None
    best_score: float | None = None
    for decision in ledger.decisions:
        if decision.score is None or decision.symbol != position.symbol or decision.ts is None:
            continue
        if action_side(decision.final) != side:
            continue
        gap = position.opened_at - decision.ts
        if gap < 0 or gap > SCORE_WINDOW_S:
            continue
        if best_ts is None or decision.ts >= best_ts:
            best_ts = decision.ts
            best_score = decision.score
    return best_score


def _calibration_section(ledger: Ledger, n_buckets: int, min_n: int) -> list[str]:
    """Role buy-votes and score buckets. ``n_buckets`` is unused: bands are fixed.

    Entry votes on the desk have no confidence, so this is not a calibration curve.
    """
    del n_buckets
    lines = ["", "## 2. Do the entry votes and the score line up with wins?", ""]
    closed = ledger.closed_positions
    if not closed:
        return lines + ["**No data.** The ledger has no closed positions."]
    no_votes = malformed = no_result = 0
    role_buy: dict[str, list[int]] = {}
    role_seen: set[str] = set()
    used = 0
    for position in closed:
        if position.votes_status == "malformed":
            malformed += 1
            continue
        if position.votes_status != "ok" or not position.entry_votes:
            no_votes += 1
            continue
        won = _wins(position)
        if won is None:
            no_result += 1
            continue
        used += 1
        for vote in position.entry_votes:
            name = vote.voter or "(unnamed)"
            role_seen.add(name)
            if vote.direction != 1:
                continue
            wins, count = role_buy.get(name, [0, 0])
            role_buy[name] = [wins + int(won), count + 1]
    lines.append(
        f"Closed positions: {len(closed)}. Roles read on {used}. Left out: {no_votes} with no "
        f"entry votes, {malformed} with malformed vote JSON, {no_result} with no result."
    )
    lines += [
        "",
        "A buy vote is an entry vote of buy or long. N is how many closed trades carried "
        "that vote. A win is pnl above zero. These votes have no confidence number.",
        "",
    ]
    if not role_seen:
        lines.append("**No data.** No closed position has a readable entry vote.")
    else:
        rows = []
        for name in sorted(role_seen):
            wins, count = role_buy.get(name, [0, 0])
            rate = None if count == 0 else wins / count
            rows.append([name, count, wins, _pct(rate, signed=False)])
        lines += _table(["Role", "Buy votes (N)", "Wins", "Win rate"], rows)
        thin = [name for name in sorted(role_seen) if 0 < role_buy.get(name, [0, 0])[1] < min_n]
        if thin:
            lines.append("")
            lines.append(
                "- Buy-vote N is too small to conclude for: " + ", ".join(thin) + "."
            )
    matched: list[tuple[float, bool]] = []
    unmatched = 0
    for position in closed:
        score = _entry_score(position, ledger)
        won = _wins(position)
        if score is None or won is None:
            unmatched += 1
            continue
        matched.append((score, won))
    lines += [
        "",
        "Score is final.score on the latest same-side decision in the 15 minutes before "
        "the open. It is not a probability, so this table has no ECE and no Brier score.",
        "",
        f"Matched to a score: {len(matched)}. No score in that window, or no result: {unmatched}.",
    ]
    if not matched:
        lines += ["", "**No data.** No closed position has a decision score in that window."]
        return lines
    bands: dict[str, list[tuple[float, bool]]] = {}
    for score, won in matched:
        bands.setdefault(_score_band(score), []).append((score, won))
    order = ["below -2", "-2 to -1", "-1 to 0", "0 to 1", "1 to 2", "2 and above"]
    rows = []
    for label in order:
        items = bands.get(label, [])
        if not items:
            rows.append([label, 0, 0, "n/a", "n/a"])
            continue
        wins = sum(1 for _, won in items if won)
        mean = sum(score for score, _ in items) / len(items)
        rows.append([
            label, len(items), wins, _pct(wins / len(items), signed=False), f"{mean:.2f}",
        ])
    lines += ["", *_table(
        ["Score", "N", "Wins", "Win rate", "Mean score"], rows
    )]
    if len(matched) < min_n:
        lines.append("")
        lines.append(f"Score buckets: N={len(matched)} is too small to conclude.")
    return lines


# ---- 3. control ------------------------------------------------------------------------

def _trade_returns(
    ledger: Ledger, cost: float
) -> tuple[dict[str, list[tuple[Position, float]]], int]:
    """Net price return per closed position, grouped by symbol, plus the count skipped."""
    out: dict[str, list[tuple[Position, float]]] = {}
    skipped = 0
    for position in ledger.closed_positions:
        side = position.side
        if (side is None or not position.symbol or not position.entry_price
                or position.entry_price <= 0 or position.exit_price is None
                or position.exit_price <= 0 or position.opened_at is None
                or position.closed_at is None or position.closed_at <= position.opened_at):
            skipped += 1
            continue
        gross = side * (position.exit_price / position.entry_price - 1.0)
        out.setdefault(position.symbol, []).append((position, gross - cost))
    return out, skipped


def _minutes_label(seconds: float) -> str:
    minutes = seconds / 60.0
    nearest = round(minutes)
    if abs(minutes - nearest) < 0.05:
        return str(int(nearest))
    return f"{minutes:.1f}"


def _date_et(ts: float) -> str:
    return datetime.fromtimestamp(ts, ET).strftime("%Y-%m-%d")


def _ledger_window(ledger: Ledger) -> tuple[float, float] | None:
    """First open to last close across closed positions that have both times."""
    opens: list[float] = []
    closes: list[float] = []
    for position in ledger.closed_positions:
        if position.opened_at is None or position.closed_at is None:
            continue
        if position.closed_at < position.opened_at:
            continue
        opens.append(position.opened_at)
        closes.append(position.closed_at)
    if not opens:
        return None
    return min(opens), max(closes)


def _random_phrase(percentile: float, beats_random: bool) -> str:
    if percentile < WORSE_THAN_RANDOM:
        return "worse than random"
    if percentile < BORDERLINE_WORSE:
        return "borderline worse than random"
    if beats_random:
        return "Beats random"
    return "Not clearly better than random"


def _mean_clause(report) -> str:
    if report.strategy < report.random_mean:
        word = "below"
    elif report.strategy > report.random_mean:
        word = "above"
    else:
        word = "at"
    return f"{word} the random mean of {_pct(report.random_mean)}"


def _buy_hold_clause(report) -> str:
    both_lost = report.strategy < 0 and report.buy_and_hold < 0
    if report.beats_buy_and_hold and both_lost:
        return "lost less than buy-and-hold (both lost money)"
    if report.beats_buy_and_hold:
        return "Beats buy-and-hold"
    return "Does not beat buy-and-hold"


def _control_section(
    ledger: Ledger,
    control: Ledger | None,
    candles: Candles,
    control_name: str,
    runs: int,
    seed: int,
    cost: float,
    min_n: int,
) -> list[str]:
    lines = ["", "## 3. Does the strategy beat random and buy-and-hold?", ""]
    mine, skipped = _trade_returns(ledger, cost)
    if not mine:
        return lines + ["**No data.** The ledger has no closed positions with a side, "
                        "prices, and times."]
    window = _ledger_window(ledger)
    if window is None:
        return lines + ["**No data.** The ledger has no closed positions with a side, "
                        "prices, and times."]
    start, end = window
    start_date, end_date = _date_et(start), _date_et(end)
    theirs: dict[str, list[tuple[Position, float]]] = {}
    if control is not None:
        theirs, _ = _trade_returns(control, cost)
    n_all = sum(len(v) for v in mine.values())
    lines.append(
        f"Closed trades used: {n_all}. Skipped for a missing side, price, or time: {skipped}. "
        f"Each trade is the price move from entry to exit in its direction, less "
        f"{cost * 100:.2f}% for costs (assumed, not venue figures)."
    )
    lines += [
        "",
        "Each random trade uses that closed position's own hold in minutes.",
        "The main row is always long. The second row is random side (includes shorts).",
        "A price is the close of the candle that contains that time.",
        "Percentile is the share of random runs the strategy beat.",
        f"Buy-and-hold window: {start_date} to {end_date}.",
        "",
    ]
    rows, verdicts = [], []
    for symbol in sorted(set(mine) | set(theirs)):
        trades = mine.get(symbol, [])
        d_trades = theirs.get(symbol, [])
        d_text = "-" if not d_trades else (
            f"{len(d_trades)} trades, {_pct(compound([r for _, r in d_trades]))}"
        )
        if not trades:
            rows.append([symbol, "-", 0, "-", d_text, "-", "-", "-"])
            continue
        returns = [value for _, value in trades]
        holds = [position.closed_at - position.opened_at for position, _ in trades]
        strategy = compound(returns)
        hold_label = _minutes_label(statistics.fmean(holds))
        series = candles.for_symbol(symbol)
        if series is None:
            rows.append(_blank_row(symbol, LONG_ONLY, len(trades), strategy, d_text))
            rows.append(_blank_row(symbol, RANDOM_SIDE, len(trades), strategy, d_text))
            verdicts.append(f"- {symbol}: no prices for this symbol, so no control.")
            continue
        stamps = [candle.ts for candle in series]
        closes = [candle.close for candle in series]
        interval = candle_interval(stamps)
        if statistics.fmean(holds) > 0 and interval > statistics.fmean(holds) / 2.0:
            verdicts.append(
                f"- {symbol}: candles are {_minutes_label(interval)} minutes apart. "
                "The file is coarser than the hold."
            )
        if not covers_window(stamps, interval, start, end):
            rows.append(_blank_row(symbol, LONG_ONLY, len(trades), strategy, d_text))
            rows.append(_blank_row(symbol, RANDOM_SIDE, len(trades), strategy, d_text))
            verdicts.append(
                f"- {symbol}: candles do not cover {start_date} to {end_date}, "
                "so buy-and-hold is n/a."
            )
            continue
        try:
            long_report = compare_timed(
                returns, stamps, closes, holds, start=start, end=end, long_only=True,
                runs=runs, seed=seed, cost=cost, confidence=BEAT_RANDOM,
            )
            side_report = compare_timed(
                returns, stamps, closes, holds, start=start, end=end, long_only=False,
                runs=runs, seed=seed, cost=cost, confidence=BEAT_RANDOM,
            )
        except ValueError as exc:
            rows.append(_blank_row(symbol, LONG_ONLY, len(trades), strategy, d_text))
            rows.append(_blank_row(symbol, RANDOM_SIDE, len(trades), strategy, d_text))
            verdicts.append(
                f"- {symbol}: cannot build the control for {len(trades)} trades ({exc})."
            )
            continue
        held = _pct(long_report.buy_and_hold)
        rows.append(_result_row(symbol, LONG_ONLY, len(trades), strategy, d_text, held,
                                long_report))
        rows.append(_result_row(symbol, RANDOM_SIDE, len(trades), strategy, d_text, held,
                                side_report))
        verdicts.append(
            f"- {symbol}: {_control_verdict(long_report, len(trades), hold_label, min_n)}"
        )
    lines += _table(
        ["Symbol", "Comparison", "N trades", "Strategy", "Desk D (realized)",
         "Buy-and-hold", "Random mean", "Percentile"],
        rows,
    )
    lines += ["", "Verdicts:", ""] + verdicts
    recorded = sum(p.pnl for p in ledger.closed_positions if p.pnl is not None)
    lines += ["", f"Recorded pnl in the ledger: {recorded:+.2f} over "
              f"{len(ledger.closed_positions)} closed positions. This is the ledger's own "
              "number. It may include fees."]
    if control is not None:
        d_recorded = sum(p.pnl for p in control.closed_positions if p.pnl is not None)
        lines.append(
            f"Desk D (`{control_name}`) recorded pnl: {d_recorded:+.2f} over "
            f"{len(control.closed_positions)} closed positions."
        )
        d_returns = [value for rows in theirs.values() for _, value in rows]
        d_move = _pct(compound(d_returns)) if d_returns else "n/a"
        lines.append(
            f"Desk D's {d_move} is compounded full-size price moves, "
            f"not the ledger's {d_recorded:.2f} dollars."
        )
        lines.append(
            "Desk D is one real run, not a chance distribution. The seeded random runs "
            "are the chance baseline."
        )
    return lines


def _blank_row(symbol, label, n, strategy, d_text) -> list[object]:
    return [symbol, label, n, _pct(strategy), d_text, "n/a", "n/a", "n/a"]


def _result_row(symbol, label, n, strategy, d_text, held, report) -> list[object]:
    return [
        symbol, label, n, _pct(strategy), d_text, held,
        _pct(report.random_mean), _pct(report.percentile, signed=False),
    ]


def _control_verdict(report, n: int, hold_label: str, min_n: int) -> str:
    head = (f"N={n}, hold {hold_label} minutes. "
            f"Percentile {_pct(report.percentile, signed=False)}.")
    mean = _mean_clause(report)
    if n < min_n:
        return f"{head} {mean}. N is too small to conclude."
    phrase = _random_phrase(report.percentile, report.beats_random)
    hold = _buy_hold_clause(report)
    if report.beats_random and hold == "Beats buy-and-hold":
        return f"{head} {mean}. Beats random and buy-and-hold."
    if report.beats_random:
        return f"{head} {mean}. Beats random. {hold}."
    if report.beats_buy_and_hold:
        return f"{head} {mean}. {hold}. {phrase}."
    return f"{head} {mean}. {phrase}. {hold}."


# ---- CLI -------------------------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m m_trader.eval.report",
        description="Read-only report on whether the veto, the score, and the strategy "
        "beat chance. Paper only.",
    )
    parser.add_argument("--ledger", required=True, help="desk ledger.db, opened read-only")
    parser.add_argument("--control-ledger", help="Desk D ledger.db, opened read-only")
    parser.add_argument("--prices", required=True, help="local candle file (CSV or JSON)")
    parser.add_argument("--out", required=True, help="where to write the report (markdown)")
    parser.add_argument("--horizon", type=int, default=10, help="look-ahead in candles")
    parser.add_argument("--runs", type=int, default=1000, help="random control runs")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--cost", type=float, default=DEFAULT_COST,
                        help="assumed round-trip cost as a fraction (not a venue figure)")
    parser.add_argument("--min-n", type=int, default=30, help="smallest N that can conclude")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.horizon < 1 or args.runs < 1 or args.min_n < 1 or args.cost < 0:
        print("error: horizon, runs, and min-n must be at least 1 and cost not negative",
              file=sys.stderr)
        return 2
    out = Path(args.out).resolve()
    inputs = [Path(args.ledger).resolve(), Path(args.prices).resolve()]
    if args.control_ledger:
        inputs.append(Path(args.control_ledger).resolve())
    if out in inputs:
        print("error: --out would overwrite an input file", file=sys.stderr)
        return 2
    try:
        candles = load_candles(args.prices)
    except PriceFileError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    ledgers: list[Ledger] = []
    for label, path in (("ledger", args.ledger), ("control ledger", args.control_ledger)):
        if not path:
            continue
        try:
            ledgers.append(read_ledger(path))
        except sqlite3.Error as exc:
            print(f"error: cannot read {label} {path} (opened read-only, never created): {exc}",
                  file=sys.stderr)
            return 2
    ledger = ledgers[0]
    control = ledgers[1] if len(ledgers) > 1 else None
    text = build_report(
        ledger, candles, control=control,
        ledger_name=Path(args.ledger).name,
        control_name=Path(args.control_ledger).name if args.control_ledger else "",
        horizon=args.horizon, runs=args.runs, seed=args.seed, cost=args.cost, min_n=args.min_n,
    )
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
