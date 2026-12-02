import hashlib
import json
import os
import sqlite3

import pytest

from m_trader.adapters.ledger_sqlite import (
    action_side,
    connect_readonly,
    executed_flag,
    mean_confidence,
    parse_votes,
    read_ledger,
)
from m_trader.tests.ledger_fixtures import (
    POSITIONS_SQL, T0, closes, decision, make_db, position, scenario,
)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_reading_leaves_the_file_and_its_folder_untouched(tmp_path):
    ledger, _, _ = scenario(tmp_path)
    before, listing = sha(ledger), sorted(os.listdir(tmp_path))
    data = read_ledger(ledger, with_ticks=True)
    assert len(data.positions) == 63 and len(data.decisions) == 87
    assert sha(ledger) == before
    assert sorted(os.listdir(tmp_path)) == listing


def test_a_write_attempt_fails_and_the_hash_does_not_change(tmp_path):
    ledger, _, _ = scenario(tmp_path)
    before = sha(ledger)
    conn = connect_readonly(ledger)
    for statement in (
        "INSERT INTO positions (symbol) VALUES ('X')",
        "DELETE FROM positions",
        "DROP TABLE decisions",
        "CREATE TABLE sneaky (x)",
    ):
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute(statement)
    conn.execute("PRAGMA query_only = OFF")
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("DELETE FROM positions")
    conn.close()
    assert sha(ledger) == before
    assert sorted(os.listdir(tmp_path)) == sorted(["candles.csv", "ledger.db"])


def test_a_missing_ledger_is_an_error_and_is_not_created(tmp_path):
    target = tmp_path / "nope.db"
    with pytest.raises(sqlite3.OperationalError):
        read_ledger(target)
    assert not target.exists()
    assert os.listdir(tmp_path) == []


def test_a_path_with_odd_characters_still_opens(tmp_path):
    odd = tmp_path / "a dir #1 ?x"
    odd.mkdir()
    ledger = make_db(odd / "my ledger.db", positions=[position(closes(), 5)])
    assert len(read_ledger(ledger).positions) == 1


def test_a_wal_ledger_with_a_live_writer_can_be_read(tmp_path):
    path = tmp_path / "wal.db"
    writer = sqlite3.connect(path)
    writer.execute("PRAGMA journal_mode = WAL")
    writer.execute(POSITIONS_SQL)
    writer.execute("INSERT INTO positions (symbol, qty) VALUES ('AAA', 1)")
    writer.commit()
    try:
        data = read_ledger(path)
        assert [p.symbol for p in data.positions] == ["AAA"]
    finally:
        writer.close()


def test_malformed_vote_json_is_skipped_and_counted(tmp_path):
    series = closes()
    positions = [
        position(series, 5, votes="{not json"),
        position(series, 15, votes='"just a string"'),
        position(series, 25, votes='[{"voter": "a", "confidence": 7}]'),
        position(series, 35, votes='[1, 2]'),
        position(series, 45, votes=None),
        position(series, 55, conf=0.6),
    ]
    decisions = [decision(5, 1, reason="r", votes="{broken"), decision(6, 1, reason="r")]
    data = read_ledger(make_db(tmp_path / "l.db", positions=positions, decisions=decisions))
    assert [p.votes_status for p in data.positions] == ["malformed"] * 4 + ["none", "ok"]
    assert data.malformed_position_votes == 4
    assert data.malformed_decision_votes == 1
    assert data.positions[4].entry_votes is None
    assert data.positions[5].entry_votes is not None


def test_missing_columns_and_tables_are_tolerated_with_notes(tmp_path):
    schema = ["CREATE TABLE positions (symbol TEXT, qty REAL, entry_price REAL)"]
    path = make_db(tmp_path / "old.db", schema=schema,
                   positions=[{"symbol": "AAA", "qty": 2.0, "entry_price": 10.0}])
    data = read_ledger(path, with_ticks=True)
    pos = data.positions[0]
    assert (pos.symbol, pos.qty, pos.entry_price) == ("AAA", 2.0, 10.0)
    assert pos.closed_at is None and pos.pnl is None and not pos.is_closed
    assert pos.votes_status == "none"
    assert data.decisions == () and data.trades == () and data.ticks == ()
    joined = " | ".join(data.notes)
    assert "table positions has no column: opened_at" in joined
    assert "table decisions is missing" in joined and "table ticks is missing" in joined


def test_decisions_without_a_reason_column_still_read(tmp_path):
    schema = ["CREATE TABLE decisions (ts REAL, symbol TEXT, votes TEXT, final TEXT, executed INT)"]
    path = make_db(tmp_path / "d.db", schema=schema, decisions=[
        {"ts": T0, "symbol": "AAA", "votes": "[]", "final": "long", "executed": 0}])
    data = read_ledger(path)
    assert data.decisions[0].reason is None
    assert data.decisions[0].votes == ()


def test_timestamps_may_be_seconds_milliseconds_or_iso(tmp_path):
    rows = [
        {"ts": 1_700_000_000, "symbol": "A"},
        {"ts": 1_700_000_000_000, "symbol": "B"},
        {"ts": "2023-11-14T22:13:20+00:00", "symbol": "C"},
        {"ts": "2023-11-14 22:13:20", "symbol": "D"},
        {"ts": "garbage", "symbol": "E"},
    ]
    schema = ["CREATE TABLE decisions (ts, symbol, votes, final, executed)"]
    data = read_ledger(make_db(tmp_path / "t.db", schema=schema, decisions=rows))
    by = {d.symbol: d.ts for d in data.decisions}
    assert by["A"] == by["B"] == by["C"] == by["D"] == 1_700_000_000
    assert by["E"] is None
    assert data.decisions[-1].symbol == "E"


def test_text_in_a_number_column_becomes_none(tmp_path):
    schema = ["CREATE TABLE positions (symbol, qty, entry_price, opened_at, closed_at, "
              "exit_price, pnl, close_reason, entry_votes)"]
    row = {"symbol": "A", "qty": "lots", "entry_price": "n/a", "pnl": "nan"}
    pos = read_ledger(make_db(tmp_path / "x.db", schema=schema, positions=[row])).positions[0]
    assert pos.qty is None and pos.entry_price is None and pos.pnl is None


@pytest.mark.parametrize("raw, status, count", [
    (None, "none", None), ("", "none", None), ("  ", "none", None),
    ("[]", "ok", 0),
    ('[{"voter": "a", "direction": 1, "confidence": 0.5}]', "ok", 1),
    ('{"a": {"direction": "short", "conf": 0.2}, "b": {"side": -1}}', "ok", 2),
    ('{"a": 0.5}', "malformed", None),
    ("42", "malformed", None),
    ("null", "malformed", None),
    ('[{"confidence": true}]', "malformed", None),
    ('[{"confidence": -0.1}]', "malformed", None),
    ('[{"confidence": "0.5"}]', "malformed", None),
    (b'[{"voter": "a"}]', "ok", 1),
    (12, "malformed", None),
])
def test_parse_votes_shapes(raw, status, count):
    votes, got = parse_votes(raw)
    assert got == status
    assert (None if votes is None else len(votes)) == count


def test_vote_fields_are_read_through_their_aliases():
    votes, _ = parse_votes(json.dumps([
        {"NAME": "risk", "Side": "SELL", "conf": 0.4, "allow": False, "reason": "too wide"}]))
    vote = votes[0]
    assert (vote.voter, vote.direction, vote.confidence) == ("risk", -1, 0.4)
    assert vote.veto and vote.reason == "too wide"


def test_mean_confidence_leaves_out_abstentions_and_missing_numbers():
    votes, _ = parse_votes(json.dumps([
        {"voter": "a", "direction": 1, "confidence": 0.8},
        {"voter": "b", "direction": -1, "confidence": 0.4},
        {"voter": "c", "direction": 0, "confidence": 0.0},
        {"voter": "d", "direction": 1},
    ]))
    assert mean_confidence(votes) == pytest.approx(0.6)
    assert mean_confidence(()) is None and mean_confidence(None) is None
    only_abstain, _ = parse_votes('[{"direction": 0, "confidence": 0.9}]')
    assert mean_confidence(only_abstain) is None


def test_action_side_and_executed_flag():
    for value, side in [("long", 1), ("BUY", 1), (1, 1), (2.5, 1), ("short", -1), ("sell", -1),
                        (-1, -1), ("hold", 0), (0, 0), ("flat", 0), ("-1", -1)]:
        assert action_side(value) == side, value
    for value in (None, True, "maybe", float("nan")):
        assert action_side(value) is None, value
    for value, flag in [(1, True), (0, False), ("yes", True), ("no", False), ("", False),
                        (True, True), (False, False)]:
        assert executed_flag(value) is flag, value
    for value in (None, "long", 2, -1):
        assert executed_flag(value) is None, value


def test_positions_and_decisions_come_back_in_time_order(tmp_path):
    series = closes()
    positions = [position(series, 50), position(series, 10), position(series, 30)]
    data = read_ledger(make_db(tmp_path / "o.db", positions=positions))
    assert [p.opened_at for p in data.positions] == sorted(p.opened_at for p in data.positions)
    assert data.closed_positions == data.positions


def test_trades_and_ticks_are_read_when_asked(tmp_path):
    path = make_db(
        tmp_path / "tt.db",
        trades=[{"ts": T0, "symbol": "AAA", "side": "buy", "qty": 1.0, "price": 10.0, "fee": 0.1}],
        ticks=[{"ts": T0, "symbol": "AAA", "price": 10.0}],
    )
    assert read_ledger(path).ticks == ()
    full = read_ledger(path, with_ticks=True)
    assert full.trades[0].fee == 0.1 and full.trades[0].side == "buy"
    assert full.ticks[0].price == 10.0
