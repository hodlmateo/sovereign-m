import hashlib
import os
from types import SimpleNamespace

import pytest

from m_trader.adapters.ledger_sqlite import read_ledger
from m_trader.adapters.prices import load_candles
from m_trader.eval import report as rpt
from m_trader.eval.report import build_report, main
from m_trader.tests.ledger_fixtures import (
    T0, STEP, closes, decision, desk_votes, entry_votes, final_json, make_db, position,
    scenario, write_candles,
)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(tmp_path, *extra, ledger=None, candles=None, out="report.md"):
    out_path = tmp_path / out
    argv = ["--ledger", str(ledger), "--prices", str(candles), "--out", str(out_path), *extra]
    code = main(argv)
    return code, out_path


@pytest.fixture
def world(tmp_path):
    ledger, candles, series = scenario(tmp_path)
    desk_d = make_db(tmp_path / "deskd.db", positions=[
        position(series, 20 + 9 * k, win=k % 2 == 0) for k in range(12)])
    return SimpleNamespace(dir=tmp_path, ledger=ledger, candles=candles, series=series,
                           desk_d=desk_d)


def test_veto_check_reports_each_reason_with_n_and_the_right_verdict(world):
    code, out = run(world.dir, ledger=world.ledger, candles=world.candles)
    assert code == 0
    text = out.read_text()
    assert "| `range # over #` | 40 | 40 | -" in text
    assert "| `cooldown # bars left` | 40 | 40 | +" in text
    assert "`range # over #`: N=40. Helped." in text
    assert "`cooldown # bars left`: N=40. Cost money." in text
    assert "`size # over max #`: N=5 is too small to conclude." in text
    assert "Final differs from executed: 85." in text


def test_veto_forward_return_matches_a_hand_computation(world):
    from m_trader.tests.ledger_fixtures import HORIZON, forward

    expected = sum(-abs(forward(world.series, 10 + 7 * k)) for k in range(40)) / 40
    text = build_report(read_ledger(world.ledger), load_candles(world.candles))
    assert f"| `range # over #` | 40 | 40 | {expected * 100:+.2f}% | 0.0% |" in text
    assert HORIZON == 10


def test_role_buy_votes_replace_confidence_calibration(world):
    text = build_report(read_ledger(world.ledger), load_candles(world.candles))
    assert "Vote JSON skipped as malformed:" in text.split("## Inputs")[0]
    assert "Blocked by: no blocked decisions." in text
    assert "Closed positions: 62. Roles read on 60." in text
    assert "1 with no entry votes, 1 with malformed vote JSON" in text
    assert "no ECE and no Brier score" in text
    assert "| skeptic | 60 | 33 | 55.0% |" in text
    assert "| trend | 60 | 33 | 55.0% |" in text
    assert "| idle | 0 | 0 | n/a |" in text
    assert "No closed position has a decision score in that window." in text
    assert "ECE:" not in text and "Brier score:" not in text


def test_control_section_has_random_buy_and_hold_and_labelled_costs(world):
    text = build_report(read_ledger(world.ledger), load_candles(world.candles))
    assert "Costs: 0.20% per round trip. Assumed, not venue figures." in text
    assert "(assumed, not venue figures)" in text
    assert ("| Symbol | Comparison | N trades | Strategy | Desk D (realized) | "
            "Buy-and-hold | Random mean | Percentile |") in text
    assert "| AAA | long-only | 62 |" in text
    assert "| AAA | random side (includes shorts) | 62 |" in text
    assert "AAA: N=62, hold 240 minutes. Percentile" in text
    assert "Ledger totals: 62 closed trades, 35 wins, summed pnl +8.0000 dollars." in text
    assert "coarser than the hold" not in text
    long_row = next(line for line in text.splitlines() if line.startswith("| AAA | long-only |"))
    cells = [cell.strip() for cell in long_row.strip("|").split("|")]
    assert cells[5].endswith("%") and cells[5] != "n/a"


def test_desk_d_is_shown_alongside_when_given(world):
    ledger, d = read_ledger(world.ledger), read_ledger(world.desk_d)
    candles = load_candles(world.candles)
    with_d = build_report(ledger, candles, control=d, control_name="deskd.db")
    without = build_report(ledger, candles)
    assert "12 trades, " in with_d and "12 trades, " not in without
    assert "Desk D (`deskd.db`) recorded pnl: +0.00 over 12 closed positions." in with_d
    assert "compounded full-size price moves" in with_d
    assert "not the ledger's 0.00 dollars." in with_d
    assert "compounded full-size price moves" not in without
    assert "Desk D is one real run, not a chance distribution." in with_d
    assert "Control ledger (Desk D)" in with_d and "Control ledger" not in without


def test_small_n_says_so_instead_of_concluding(world):
    text = build_report(read_ledger(world.ledger), load_candles(world.candles), min_n=100)
    assert text.count("is too small to conclude") >= 4
    assert "Helped" not in text and "Cost money" not in text
    assert "N=62, hold 240 minutes. Percentile" in text and "N is too small to conclude." in text
    assert "the random mean of " in text
    assert "worse than random" not in text


def test_an_empty_ledger_gives_a_clear_no_data_report(tmp_path):
    empty = make_db(tmp_path / "empty.db")
    candles = write_candles(tmp_path / "c.csv", closes(20))
    code, out = run(tmp_path, ledger=empty, candles=candles)
    text = out.read_text()
    assert code == 0
    assert "**No data.** The ledger has no closed positions and no decisions." in text
    assert text.count("**No data.**") == 4
    assert "Helped" not in text and "Percentile" not in text.replace("Percentile is", "")


def test_a_ledger_with_no_tables_is_also_no_data(tmp_path):
    bare = make_db(tmp_path / "bare.db", schema=["CREATE TABLE other (x)"])
    candles = write_candles(tmp_path / "c.csv", closes(20))
    text = build_report(read_ledger(bare), load_candles(candles))
    assert "**No data.**" in text
    assert "Ledger note: table positions is missing." in text


def test_same_inputs_and_seed_give_identical_bytes_and_a_new_seed_changes_the_control(world):
    first = run(world.dir, "--seed", "7", ledger=world.ledger, candles=world.candles, out="a.md")[1]
    second = run(world.dir, "--seed", "7", ledger=world.ledger, candles=world.candles, out="b.md")[1]
    other = run(world.dir, "--seed", "8", ledger=world.ledger, candles=world.candles, out="c.md")[1]
    assert first.read_bytes() == second.read_bytes()
    assert first.read_bytes() != other.read_bytes()
    only_control = [line for line in first.read_text().splitlines() if line.startswith("| AAA")]
    assert only_control != [line for line in other.read_text().splitlines()
                            if line.startswith("| AAA")]
    def veto_and_calibration(path):
        return path.read_text().split("## 1.")[1].split("## 3.")[0]

    assert veto_and_calibration(first) == veto_and_calibration(other)


def test_the_report_has_no_clock_and_no_absolute_paths(world):
    text = run(world.dir, ledger=world.ledger, candles=world.candles)[1].read_text()
    assert str(world.dir) not in text
    assert "`ledger.db`" in text


def test_the_cli_never_modifies_its_inputs(world):
    before = {p: sha(p) for p in (world.ledger, world.desk_d, world.candles)}
    code, out = run(world.dir, "--control-ledger", str(world.desk_d),
                    ledger=world.ledger, candles=world.candles)
    assert code == 0 and out.exists()
    assert {p: sha(p) for p in before} == before
    assert sorted(os.listdir(world.dir)) == sorted(
        ["candles.csv", "deskd.db", "ledger.db", "report.md"])


def test_a_missing_ledger_fails_cleanly_and_creates_nothing(tmp_path, capsys):
    candles = write_candles(tmp_path / "c.csv", closes(20))
    code, out = run(tmp_path, ledger=tmp_path / "nope.db", candles=candles)
    assert code == 2
    assert "error:" in capsys.readouterr().err
    assert not out.exists() and not (tmp_path / "nope.db").exists()


def test_a_bad_price_file_and_a_non_database_fail_cleanly(tmp_path, capsys):
    ledger = make_db(tmp_path / "l.db")
    assert run(tmp_path, ledger=ledger, candles=tmp_path / "missing.csv")[0] == 2
    junk = tmp_path / "junk.db"
    junk.write_text("this is not sqlite" * 50, encoding="utf-8")
    candles = write_candles(tmp_path / "c.csv", closes(20))
    assert run(tmp_path, ledger=junk, candles=candles)[0] == 2
    assert capsys.readouterr().err.count("error:") == 2


def test_out_may_not_overwrite_an_input(world):
    before = sha(world.ledger)
    code = main(["--ledger", str(world.ledger), "--prices", str(world.candles),
                 "--out", str(world.ledger)])
    assert code == 2 and sha(world.ledger) == before


def test_bad_options_are_refused(world):
    assert run(world.dir, "--runs", "0", ledger=world.ledger, candles=world.candles)[0] == 2
    assert run(world.dir, "--cost", "-1", ledger=world.ledger, candles=world.candles)[0] == 2


def test_a_symbolless_price_file_is_flagged(tmp_path):
    series = closes()
    ledger = make_db(tmp_path / "l.db", positions=[position(series, 10)])
    candles = write_candles(tmp_path / "c.csv", series)
    text = build_report(read_ledger(ledger), load_candles(candles))
    assert "the price file has no symbol" in text


def test_decisions_outside_the_price_file_or_without_prices_are_counted(tmp_path):
    series = closes(50)
    candles = write_candles(tmp_path / "c.csv", series, symbol="AAA")
    ledger = make_db(tmp_path / "l.db", decisions=[
        decision(10, 1, reason="r"),
        decision(500, 1, reason="r"),
        decision(-5, 1, reason="r"),
        decision(10, 1, reason="r", symbol="ZZZ"),
    ])
    text = build_report(read_ledger(ledger), load_candles(candles))
    assert "Of those 4, 1 have no prices for their symbol or no time, and 2 fall outside" in text
    assert "Used: 1. With a full 10-candle look-ahead: 1." in text


def test_a_veto_near_the_end_of_the_prices_has_no_look_ahead(tmp_path):
    series = closes(50)
    candles = write_candles(tmp_path / "c.csv", series, symbol="AAA")
    ledger = make_db(tmp_path / "l.db", decisions=[decision(45, 1, reason="r")])
    text = build_report(read_ledger(ledger), load_candles(candles))
    assert "Used: 1. With a full 10-candle look-ahead: 0." in text
    assert "N=0 is too small to conclude." in text


@pytest.mark.parametrize("final, executed, expected", [
    ("long", 0, (1, "vetoed")),
    ("short", 0, (-1, "vetoed")),
    ("long", 1, (None, "executed")),
    ("long", "long", (None, "executed")),
    ("long", "hold", (1, "vetoed")),
    ("long", "short", (1, "vetoed")),
    ("short", -1, (None, "executed")),
    ("short", 1, (None, "executed")),
    ("hold", 0, (None, "no_direction")),
    ("long", None, (None, "unknown")),
    ("???", 0, (None, "unknown")),
    ("long", "maybe", (None, "unknown")),
    ("buy", "no", (1, "vetoed")),
    ("sell", "yes", (None, "executed")),
    ('{"action":"BUY","score":1.0}', "none", (1, "vetoed")),
    ('{"action":"HOLD","score":0.0}', "none", (None, "no_direction")),
    ('{"action":"BUY","score":1.0}', "BUY (full)", (None, "executed")),
    ('{"action":"SELL","score":-2.0}', "SELL (full)", (None, "executed")),
    ('{"action":"BUY","score":1.0}', "SELL (full)", (1, "vetoed")),
    ('{"action":"BUY","score":1.0}', "skipped: cooldown until 08:11", (1, "vetoed")),
    ('{"action":"HOLD"}', "skipped: already holding", (None, "no_direction")),
])
def test_final_versus_executed_is_read_in_every_format(final, executed, expected):
    assert rpt._vetoed_side(SimpleNamespace(final=final, executed=executed)) == expected


def test_blocked_by_counts_and_score_buckets(tmp_path):
    series = closes(80)
    candles = write_candles(tmp_path / "c.csv", series, symbol="BTCUSDT")
    schema = [
        "CREATE TABLE positions (symbol TEXT, qty REAL, entry_price REAL, cost REAL, "
        "opened_at REAL, status TEXT, closed_at REAL, exit_price REAL, proceeds REAL, "
        "pnl REAL, close_reason TEXT, entry_votes TEXT)",
        "CREATE TABLE decisions (ts REAL, symbol TEXT, votes TEXT, final TEXT, executed TEXT)",
    ]
    specs = [
        (10, 1.5, True, [("listener", "buy"), ("sizer", "hold")]),
        (20, 1.2, False, [("listener", "buy"), ("sizer", "buy")]),
        (30, 2.5, True, [("listener", "hold"), ("sizer", "buy")]),
        (40, -2.5, False, [("listener", "buy"), ("sizer", "buy")]),
    ]
    positions, decisions = [], []
    for bar, score, win, roles in specs:
        positions.append({
            "symbol": "BTCUSDT", "qty": 1.0, "entry_price": series[bar], "cost": 10.0,
            "opened_at": T0 + bar * STEP + 30, "status": "closed",
            "closed_at": T0 + (bar + 4) * STEP, "exit_price": series[bar + 4],
            "proceeds": 11.0 if win else 9.0, "pnl": 1.0 if win else -1.0,
            "close_reason": "time", "entry_votes": entry_votes(roles),
        })
        decisions.append({
            "ts": T0 + bar * STEP, "symbol": "BTCUSDT",
            "votes": desk_votes({"pattern": "BUY"}),
            "final": final_json("BUY", score=score), "executed": "BUY (full)",
        })
    # Open with only a BUY two hours earlier: outside the 15-minute window.
    positions.append({
        "symbol": "BTCUSDT", "qty": 1.0, "entry_price": series[70], "cost": 10.0,
        "opened_at": T0 + 70 * STEP + 30, "status": "closed",
        "closed_at": T0 + 74 * STEP, "exit_price": series[74],
        "proceeds": 11.0, "pnl": 1.0, "close_reason": "time",
        "entry_votes": entry_votes([("listener", "hold"), ("sizer", "hold")]),
    })
    decisions.append({
        "ts": T0 + 68 * STEP, "symbol": "BTCUSDT", "votes": desk_votes({"pattern": "BUY"}),
        "final": final_json("BUY", score=9.0), "executed": "none",
    })
    for executed in (
        "skipped: already holding",
        "skipped: already holding",
        "skipped: quiet window 03:10-04:45 ET",
        "skipped: quiet window 02:20-02:45 ET",
        "skipped: cooldown until 08:11",
        "none",
    ):
        decisions.append({
            "ts": T0 + 5 * STEP, "symbol": "BTCUSDT", "votes": desk_votes({"pattern": "BUY"}),
            "final": final_json("BUY", score=0.2), "executed": executed,
        })
    decisions.append({
        "ts": T0 + 6 * STEP, "symbol": "BTCUSDT", "votes": "{broken",
        "final": final_json("HOLD", score=0.0), "executed": "none",
    })
    ledger = make_db(tmp_path / "l.db", schema=schema, positions=positions, decisions=decisions)
    text = build_report(read_ledger(ledger), load_candles(candles), runs=20)
    assert "Vote JSON skipped as malformed: 1 (0 on positions, 1 on decisions)." in text
    assert "Blocked by: already holding 2; none 2; quiet window 2; cooldown 1." in text
    assert "9.00" not in text
    assert "| listener | 3 | 1 | 33.3% |" in text
    assert "| sizer | 3 | 1 | 33.3% |" in text
    assert "| below -2 | 1 | 0 | 0.0% | -2.50 |" in text
    assert "| 1 to 2 | 2 | 1 | 50.0% | 1.35 |" in text
    assert "| 2 and above | 1 | 1 | 100.0% | 2.50 |" in text
    assert "Matched to a score: 4." in text
    assert "ECE:" not in text


def test_reason_falls_back_to_the_vote_then_to_unspecified():
    from m_trader.adapters.ledger_sqlite import parse_votes

    votes, _ = parse_votes('[{"voter": "risk", "veto": true, "reason": "range 0.12 too wide"}]')
    assert rpt._decision_reason(SimpleNamespace(reason=None, votes=votes)) == "risk: range # too wide"
    assert rpt._decision_reason(SimpleNamespace(reason="size 3 over 2", votes=None)) == "size # over #"
    assert rpt._decision_reason(SimpleNamespace(reason=None, votes=None)) == "unspecified"


def test_control_says_why_when_it_cannot_be_built(tmp_path):
    series = closes(60)
    candles = write_candles(tmp_path / "c.csv", series, symbol="AAA")
    overlapping = [position(series, 10, hold=20), position(series, 12, hold=20),
                   position(series, 14, hold=20), position(series, 16, hold=20)]
    ledger = make_db(tmp_path / "l.db", positions=overlapping)
    text = build_report(read_ledger(ledger), load_candles(candles))
    assert "cannot build the control for 4 trades" in text
    assert "do not fit" in text


def test_a_symbol_with_no_prices_is_called_out(tmp_path):
    series = closes(60)
    candles = write_candles(tmp_path / "c.csv", series, symbol="AAA")
    ledger = make_db(tmp_path / "l.db", positions=[position(series, 10, symbol="BBB")])
    text = build_report(read_ledger(ledger), load_candles(candles))
    assert "BBB: no prices for this symbol, so no control." in text


def test_short_trades_are_scored_in_their_own_direction(tmp_path):
    series = [100.0] * 10 + [90.0] * 10 + [90.0] * 40
    candles = write_candles(tmp_path / "c.csv", series, symbol="AAA")
    row = position(series, 9, hold=1)
    row.update(qty=-1.0)
    ledger = make_db(tmp_path / "l.db", positions=[row])
    text = build_report(read_ledger(ledger), load_candles(candles), cost=0.0)
    assert "| AAA | long-only | 1 | +10.00% |" in text


def _cells(line):
    return [cell.strip() for cell in line.strip("|").split("|")]


def test_long_only_is_the_verdict_and_under_five_percent_is_worse(tmp_path):
    """A flat strategy on a rising tape loses to long-only random and must say so."""
    n_bars = 200
    step = 900
    series = [100.0 + i for i in range(n_bars)]
    rows = []
    for i, close in enumerate(series):
        open_ = series[i - 1] if i else close
        rows.append({
            "ts": T0 + i * step, "open": open_, "high": max(open_, close),
            "low": min(open_, close), "close": close, "symbol": "AAA",
        })
    candles = tmp_path / "c.csv"
    import csv
    with candles.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    positions = []
    for i in range(40):
        opened = T0 + i * 1800
        positions.append({
            "symbol": "AAA", "qty": 1.0, "entry_price": 100.0,
            "opened_at": opened, "closed_at": opened + 900, "exit_price": 100.0,
            "pnl": -1.0, "close_reason": "time", "entry_votes": None,
        })
    ledger = make_db(tmp_path / "l.db", positions=positions)
    text = build_report(read_ledger(ledger), load_candles(candles), runs=80, seed=1, cost=0.0)
    table = [line for line in text.splitlines() if line.startswith("| AAA |")]
    assert table[0].startswith("| AAA | long-only |")
    assert table[1].startswith("| AAA | random side (includes shorts) |")
    long_pct = _cells(table[0])[-1]
    side_pct = _cells(table[1])[-1]
    assert long_pct != side_pct
    verdict = next(line for line in text.splitlines() if line.startswith("- AAA: N=40"))
    assert f"Percentile {long_pct}." in verdict
    assert "worse than random" in verdict
    assert "borderline worse than random" not in verdict
    assert "the random mean of " in verdict
    assert "not clearly better" not in text
    assert "Ledger totals: 40 closed trades, 0 wins, summed pnl -40.0000 dollars." in text


def _fake_control(**overrides):
    fields = dict(
        strategy=-0.1964, buy_and_hold=-0.2985, random_mean=-0.1150,
        percentile=0.057, beats_random=False, beats_buy_and_hold=True,
    )
    fields.update(overrides)
    return SimpleNamespace(**fields)


def test_every_verdict_says_below_or_above_the_random_mean():
    below = rpt._control_verdict(_fake_control(), 41, "111.1", 30)
    assert "below the random mean of -11.50%" in below
    above = rpt._control_verdict(_fake_control(
        strategy=0.02, random_mean=-0.01, buy_and_hold=0.05, beats_buy_and_hold=False,
        percentile=0.20,
    ), 40, "10", 30)
    assert "above the random mean of -1.00%" in above
    small = rpt._control_verdict(_fake_control(percentile=0.104), 25, "55.1", 30)
    assert "below the random mean of -11.50%" in small
    assert small.endswith("N is too small to conclude.")


def test_both_lost_is_not_called_a_beat():
    both = rpt._control_verdict(_fake_control(), 41, "111.1", 30)
    assert "lost less than buy-and-hold (both lost money)" in both
    assert "Beats buy-and-hold" not in both
    made = rpt._control_verdict(_fake_control(
        strategy=0.05, buy_and_hold=-0.02, beats_buy_and_hold=True,
        random_mean=0.01, percentile=0.20,
    ), 40, "10", 30)
    assert "Beats buy-and-hold" in made
    assert "both lost money" not in made
    lost_more = rpt._control_verdict(_fake_control(
        strategy=-0.40, buy_and_hold=-0.10, beats_buy_and_hold=False, percentile=0.20,
    ), 40, "10", 30)
    assert "lost less than buy-and-hold" not in lost_more
    assert "Does not beat buy-and-hold" in lost_more


def test_percentile_bands():
    under = rpt._control_verdict(_fake_control(percentile=0.049), 40, "10", 30)
    assert "worse than random" in under
    assert "borderline worse than random" not in under
    at_five = rpt._control_verdict(_fake_control(percentile=0.05), 40, "10", 30)
    assert "borderline worse than random" in at_five
    under_ten = rpt._control_verdict(_fake_control(percentile=0.099), 40, "10", 30)
    assert "borderline worse than random" in under_ten
    at_ten = rpt._control_verdict(_fake_control(percentile=0.10), 40, "10", 30)
    assert "borderline worse than random" not in at_ten
    assert "Not clearly better than random" in at_ten
    small = rpt._control_verdict(_fake_control(percentile=0.011), 20, "66", 30)
    assert "N is too small to conclude." in small
    assert "worse than random" not in small
    assert "borderline worse than random" not in small


def test_buy_and_hold_uses_the_ledger_window_and_hides_when_uncovered(tmp_path):
    import csv
    from datetime import datetime
    from zoneinfo import ZoneInfo

    series = [100.0] * 10 + [100.0 + (i - 10) * 10 for i in range(10, 21)] + [1000.0] * 10
    candles = write_candles(tmp_path / "c.csv", series, symbol="AAA")
    row = position(series, 10, hold=10)
    row["entry_price"] = 100.0
    row["exit_price"] = 110.0
    ledger = make_db(tmp_path / "l.db", positions=[row])
    text = build_report(read_ledger(ledger), load_candles(candles), cost=0.0, runs=5)
    start = T0 + 10 * STEP + 60
    end = T0 + 20 * STEP + 60
    et = ZoneInfo("America/New_York")
    start_s = datetime.fromtimestamp(start, et).strftime("%Y-%m-%d")
    end_s = datetime.fromtimestamp(end, et).strftime("%Y-%m-%d")
    assert f"Buy-and-hold window: {start_s} to {end_s}." in text
    assert "+100.00%" in text
    assert "+900.00%" not in text
    late = tmp_path / "late.csv"
    late_rows = []
    for i, close in enumerate(series[15:], start=15):
        open_ = series[i - 1]
        late_rows.append({
            "ts": T0 + i * STEP, "open": open_, "high": max(open_, close) * 1.001,
            "low": min(open_, close) * 0.999, "close": close, "symbol": "AAA",
        })
    with late.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(late_rows[0]))
        writer.writeheader()
        writer.writerows(late_rows)
    uncovered = build_report(read_ledger(ledger), load_candles(late), cost=0.0, runs=5)
    assert f"candles do not cover {start_s} to {end_s}" in uncovered
    assert "so buy-and-hold is n/a" in uncovered
    assert "+100.00%" not in uncovered


def test_a_coarse_candle_file_is_named(tmp_path):
    series = closes(40)
    candles = write_candles(tmp_path / "c.csv", series, symbol="AAA")
    ledger = make_db(tmp_path / "l.db", positions=[position(series, 5, hold=1)])
    text = build_report(read_ledger(ledger), load_candles(candles), runs=5)
    assert "AAA: N=1, hold 60 minutes." in text
    assert "candles are 60 minutes apart. The file is coarser than the hold." in text


def test_report_sentences_stay_short(world):
    text = build_report(read_ledger(world.ledger), load_candles(world.candles))
    for line in text.splitlines():
        if line.startswith(("|", "#", "- ", "Verdicts")) or not line.strip():
            continue
        for sentence in line.split(". "):
            assert len(sentence.split()) <= 30, sentence
