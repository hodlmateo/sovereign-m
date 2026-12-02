"""Read-only report: does the veto, the confidence number, and the strategy beat chance?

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
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from pathlib import Path

from m_trader import DISCLAIMER
from m_trader.adapters.ledger_sqlite import (
    Ledger,
    Position,
    action_side,
    executed_flag,
    mean_confidence,
    read_ledger,
)
from m_trader.adapters.prices import Candle, Candles, PriceFileError, load_candles
from m_trader.eval.calibration import (
    brier_score,
    calibration_buckets,
    expected_calibration_error,
)
from m_trader.eval.control import compare, compound
from m_trader.eval.counterfactual import CounterfactualLog, Outcome, summarize

DEFAULT_COST = 0.002
Z_SIGNIFICANT = 2.0
BEAT_RANDOM = 0.95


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
    lines += _inputs(ledger, candles, control, ledger_name, control_name,
                     horizon, runs, seed, cost, min_n)
    if not ledger.closed_positions and not ledger.decisions:
        lines += ["", "**No data.** The ledger has no closed positions and no decisions. "
                  "There is nothing to report."]
    lines += _veto_section(ledger, candles, horizon, min_n)
    lines += _calibration_section(ledger, n_buckets, min_n)
    lines += _control_section(ledger, control, candles, control_name, runs, seed, cost, min_n)
    return "\n".join(lines).rstrip() + "\n"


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
    bad_votes = ledger.malformed_position_votes + ledger.malformed_decision_votes
    lines.append(f"- Vote JSON skipped as malformed: {bad_votes}"
                 f" ({ledger.malformed_position_votes} on positions,"
                 f" {ledger.malformed_decision_votes} on decisions).")
    for note in problems:
        lines.append(f"- Ledger note: {note}.")
    return lines


# ---- 1. veto ---------------------------------------------------------------------------

_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _reason_key(text: str) -> str:
    """Numbers become ``#`` so 'size 3 over max 2' and 'size 4 over max 2' group together."""
    return _NUMBER.sub("#", text)


def _decision_reason(decision) -> str:
    if decision.reason:
        return _reason_key(decision.reason)
    for vote in decision.votes or ():
        if vote.veto:
            label = f"{vote.voter}: {vote.reason}" if vote.reason else vote.voter
            return _reason_key(label)
    return "unspecified"


def _vetoed_side(decision) -> tuple[int | None, str]:
    final = action_side(decision.final)
    if final is None:
        return None, "unknown"
    if final == 0:
        return None, "no_direction"
    flag = executed_flag(decision.executed)
    if flag is True:
        return None, "executed"
    if flag is False:
        return final, "vetoed"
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
        log.log_veto(key, index, side, closes[key][index], _decision_reason(decision),
                     mean_confidence(decision.votes) or 0.0)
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


# ---- 2. calibration --------------------------------------------------------------------

def _wins(position: Position) -> bool | None:
    if position.pnl is not None:
        return position.pnl > 0
    if position.side is None or not position.entry_price or position.exit_price is None:
        return None
    return position.side * (position.exit_price - position.entry_price) > 0


def _calibration_section(ledger: Ledger, n_buckets: int, min_n: int) -> list[str]:
    lines = ["", "## 2. Is the confidence number honest?", ""]
    closed = ledger.closed_positions
    if not closed:
        return lines + ["**No data.** The ledger has no closed positions."]
    samples: list[tuple[float, bool]] = []
    no_votes = malformed = no_conf = no_result = 0
    for position in closed:
        if position.votes_status == "malformed":
            malformed += 1
            continue
        if position.votes_status == "none":
            no_votes += 1
            continue
        confidence = mean_confidence(position.entry_votes)
        if confidence is None:
            no_conf += 1
            continue
        won = _wins(position)
        if won is None:
            no_result += 1
            continue
        samples.append((confidence, won))
    lines.append(
        f"Closed positions: {len(closed)}. Used: {len(samples)}. Left out: {no_votes} with no "
        f"entry votes, {malformed} with malformed vote JSON, {no_conf} with no confidence, "
        f"{no_result} with no result."
    )
    if not samples:
        return lines + ["", "**No data.** No closed position has usable entry votes."]
    wins = sum(1 for _, won in samples if won)
    base = wins / len(samples)
    lines += [
        "",
        "Confidence is the mean confidence of the votes that took a side at entry. "
        "A win is a closed position with pnl above zero.",
        "",
    ]
    rows = []
    for bucket in calibration_buckets(samples, n_buckets):
        rows.append([
            f"{bucket.low:.2f} to {bucket.high:.2f}",
            bucket.count,
            "n/a" if bucket.mean_confidence is None else f"{bucket.mean_confidence:.2f}",
            _pct(bucket.win_rate, signed=False),
            "n/a" if bucket.gap is None else f"{bucket.gap:+.2f}",
        ])
    lines += _table(["Confidence", "N", "Mean confidence", "Win rate", "Confidence minus win rate"],
                    rows)
    ece = expected_calibration_error(samples, n_buckets)
    brier = brier_score(samples)
    baseline = base * (1.0 - base)
    lines += [
        "",
        f"- Win rate overall: {_pct(base, signed=False)} on N={len(samples)}.",
        f"- ECE: {ece:.3f}. Zero is perfect. It is the average gap between confidence "
        "and win rate.",
        f"- Brier score: {brier:.3f}. Always guessing the overall win rate scores "
        f"{baseline:.3f}. Lower is better.",
    ]
    if len(samples) < min_n:
        lines.append(f"- Verdict: N={len(samples)} is too small to conclude.")
    elif brier < baseline:
        lines.append("- Verdict: the confidence number scores better than guessing the win rate.")
    else:
        lines.append("- Verdict: the confidence number scores no better than guessing the win rate.")
    thin = [f"{b.low:.2f} to {b.high:.2f}" for b in calibration_buckets(samples, n_buckets)
            if 0 < b.count < max(5, min_n // 3)]
    if thin:
        lines.append("- Buckets with very few trades, so read their win rate loosely: "
                     + ", ".join(thin) + ".")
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
                or position.closed_at is None or position.closed_at < position.opened_at):
            skipped += 1
            continue
        gross = side * (position.exit_price / position.entry_price - 1.0)
        out.setdefault(position.symbol, []).append((position, gross - cost))
    return out, skipped


def _hold_bars(trades: Sequence[tuple[Position, float]], series: Sequence[Candle]) -> int:
    gaps = [b.ts - a.ts for a, b in zip(series, series[1:])]
    if not gaps:
        return 1
    interval = statistics.median(gaps)
    held = statistics.median(p.closed_at - p.opened_at for p, _ in trades)
    return max(1, round(held / interval)) if interval > 0 else 1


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
        "Random control: same number of trades, same hold in candles, same cost, random "
        "entry and random side. Buy-and-hold covers the same time window. Percentile is "
        "the share of random runs the strategy beat.",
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
            rows.append([symbol, 0, "-", d_text, "-", "-", "-"])
            continue
        returns = [r for _, r in trades]
        strategy = compound(returns)
        series = candles.for_symbol(symbol)
        if series is None:
            rows.append([symbol, len(trades), _pct(strategy), d_text, "n/a", "n/a", "n/a"])
            verdicts.append(f"- {symbol}: no prices for this symbol, so no control.")
            continue
        start = min(p.opened_at for p, _ in trades)
        end = max(p.closed_at for p, _ in trades)
        stamps = [c.ts for c in series]
        window = [c.close for c in series[bisect_left(stamps, start):bisect_right(stamps, end)]]
        hold = _hold_bars(trades, series)
        try:
            report = compare(returns, window, hold, runs=runs, seed=seed, cost=cost,
                             confidence=BEAT_RANDOM)
        except ValueError as exc:
            rows.append([symbol, len(trades), _pct(strategy), d_text, "n/a", "n/a", "n/a"])
            verdicts.append(
                f"- {symbol}: cannot build the control for {len(trades)} trades of {hold} "
                f"candles in {len(window)} candles ({exc})."
            )
            continue
        rows.append([symbol, len(trades), _pct(strategy), d_text, _pct(report.buy_and_hold),
                     _pct(report.random_mean), _pct(report.percentile, signed=False)])
        verdicts.append(f"- {symbol}: {_control_verdict(report, len(trades), hold, min_n)}")
    lines += _table(["Symbol", "N trades", "Strategy", "Desk D (realized)", "Buy-and-hold",
                     "Random mean", "Percentile"], rows)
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
        lines.append(
            "Desk D is one real run, not a chance distribution. The seeded random runs "
            "are the chance baseline."
        )
    return lines


def _control_verdict(report, n: int, hold: int, min_n: int) -> str:
    head = f"N={n}, hold {hold} candles. Percentile {_pct(report.percentile, signed=False)}."
    if n < min_n:
        return f"{head} N is too small to conclude."
    if report.beats_random and report.beats_buy_and_hold:
        return f"{head} Beats random and buy-and-hold."
    if report.beats_random:
        return f"{head} Beats random. Does not beat buy-and-hold."
    if report.beats_buy_and_hold:
        return f"{head} Beats buy-and-hold. Not clearly better than random."
    return f"{head} Not clearly better than random. Does not beat buy-and-hold."


# ---- CLI -------------------------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m m_trader.eval.report",
        description="Read-only report on whether the veto, the confidence, and the strategy "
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
