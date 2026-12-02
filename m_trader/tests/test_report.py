import hashlib
import os
from types import SimpleNamespace

import pytest

from m_trader.adapters.ledger_sqlite import read_ledger
from m_trader.adapters.prices import load_candles
from m_trader.eval import report as rpt
from m_trader.eval.report import build_report, main
from m_trader.tests.ledger_fixtures import (
    closes, decision, make_db, position, scenario, write_candles,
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


def test_calibration_buckets_show_n_ece_and_brier(world):
    text = build_report(read_ledger(world.ledger), load_candles(world.candles))
    assert "Closed positions: 62. Used: 60." in text
    assert "1 with no entry votes, 1 with malformed vote JSON" in text
    assert "| 0.80 to 1.00 | 12 | 0.95 | 91.7% | +0.03 |" in text
    assert "- ECE: 0.020." in text
    assert "- Brier score: 0.174. Always guessing the overall win rate scores 0.247." in text
    assert "the confidence number scores better than guessing the win rate" in text


def test_control_section_has_random_buy_and_hold_and_labelled_costs(world):
    text = build_report(read_ledger(world.ledger), load_candles(world.candles))
    assert "Costs: 0.20% per round trip. Assumed, not venue figures." in text
    assert "(assumed, not venue figures)" in text
    assert "| Symbol | N trades | Strategy | Desk D (realized) | Buy-and-hold | Random mean |" in text
    assert "| AAA | 62 |" in text
    assert "AAA: N=62, hold 4 candles. Percentile" in text


def test_desk_d_is_shown_alongside_when_given(world):
    ledger, d = read_ledger(world.ledger), read_ledger(world.desk_d)
    candles = load_candles(world.candles)
    with_d = build_report(ledger, candles, control=d, control_name="deskd.db")
    without = build_report(ledger, candles)
    assert "12 trades, " in with_d and "12 trades, " not in without
    assert "Desk D (`deskd.db`) recorded pnl: +0.00 over 12 closed positions." in with_d
    assert "Desk D is one real run, not a chance distribution." in with_d
    assert "Control ledger (Desk D)" in with_d and "Control ledger" not in without


def test_small_n_says_so_instead_of_concluding(world):
    text = build_report(read_ledger(world.ledger), load_candles(world.candles), min_n=100)
    assert text.count("is too small to conclude") >= 4
    assert "Helped" not in text and "Cost money" not in text
    assert "N=62, hold 4 candles. Percentile" in text and "N is too small to conclude." in text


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
])
def test_final_versus_executed_is_read_in_every_format(final, executed, expected):
    assert rpt._vetoed_side(SimpleNamespace(final=final, executed=executed)) == expected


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
    assert "AAA: cannot build the control for 4 trades of 20 candles" in text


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
    assert "| AAA | 1 | +10.00% |" in text


def test_report_sentences_stay_short(world):
    text = build_report(read_ledger(world.ledger), load_candles(world.candles))
    for line in text.splitlines():
        if line.startswith(("|", "#", "- ", "Verdicts")) or not line.strip():
            continue
        for sentence in line.split(". "):
            assert len(sentence.split()) <= 30, sentence
