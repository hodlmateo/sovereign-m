import json

import pytest

from m_trader.adapters.prices import DEFAULT_SYMBOL, PriceFileError, load_candles, parse_ts
from m_trader.tests.ledger_fixtures import T0, closes, write_candles


def test_csv_candles_load_in_time_order(tmp_path):
    path = tmp_path / "c.csv"
    path.write_text(
        "ts,open,high,low,close\n"
        f"{T0 + 60},10,11,9,10.5\n"
        f"{T0},10,10,10,10\n",
        encoding="utf-8",
    )
    candles = load_candles(path)
    rows = candles.series[DEFAULT_SYMBOL]
    assert [c.ts for c in rows] == [T0, T0 + 60]
    assert rows[1].close == 10.5
    assert candles.symbolless and candles.skipped == 0 and candles.count == 2


def test_csv_header_is_case_insensitive_and_accepts_timestamp(tmp_path):
    path = tmp_path / "c.csv"
    path.write_text("Timestamp,Open,High,Low,Close,Symbol\n"
                    f"{T0},1,2,1,2,AAA\n{T0},5,6,5,6,BBB\n", encoding="utf-8")
    candles = load_candles(path)
    assert candles.symbols() == ["AAA", "BBB"] and not candles.symbolless
    assert candles.for_symbol("BBB")[0].close == 6


def test_json_shapes(tmp_path):
    objects = tmp_path / "o.json"
    write_candles(objects, closes(5), symbol="AAA")
    assert load_candles(objects).symbols() == ["AAA"]
    arrays = tmp_path / "a.json"
    arrays.write_text(json.dumps([[T0, 1, 2, 1, 2], [T0 + 60, 2, 3, 2, 3]]), encoding="utf-8")
    assert load_candles(arrays).count == 2
    mapped = tmp_path / "m.json"
    mapped.write_text(json.dumps({"AAA": [[T0, 1, 2, 1, 2]], "BBB": [[T0, 5, 6, 5, 6]]}),
                      encoding="utf-8")
    loaded = load_candles(mapped)
    assert loaded.symbols() == ["AAA", "BBB"] and not loaded.symbolless


def test_bad_rows_and_duplicates_are_skipped_and_counted(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps([
        {"ts": T0, "open": 1, "high": 2, "low": 1, "close": 2},
        {"ts": T0, "open": 1, "high": 2, "low": 1, "close": 1.5},
        {"ts": "x", "open": 1, "high": 2, "low": 1, "close": 2},
        {"ts": T0 + 60, "open": 1, "high": 2, "low": 1, "close": 0},
        {"ts": T0 + 120, "open": 1, "high": 0.5, "low": 1, "close": 1},
        {"ts": T0 + 180, "open": 1, "high": 2, "low": 1},
        "junk",
        [1, 2],
    ]), encoding="utf-8")
    candles = load_candles(path)
    assert candles.count == 1 and candles.skipped == 7
    assert candles.series[DEFAULT_SYMBOL][0].close == 1.5


def test_timestamps_in_three_formats_agree():
    assert parse_ts(1_700_000_000) == parse_ts(1_700_000_000_000) == 1_700_000_000
    assert parse_ts("2023-11-14T22:13:20Z") == 1_700_000_000
    assert parse_ts("2023-11-14T17:13:20-05:00") == 1_700_000_000
    assert parse_ts("1700000000") == 1_700_000_000
    for bad in (None, True, "", "soon", float("inf"), [1], {}):
        assert parse_ts(bad) is None, bad


def test_symbol_lookup_falls_back_to_the_symbolless_series(tmp_path):
    path = write_candles(tmp_path / "c.csv", closes(3))
    candles = load_candles(path)
    assert candles.for_symbol("ANY") is candles.series[DEFAULT_SYMBOL]
    named = load_candles(write_candles(tmp_path / "n.csv", closes(3), symbol="AAA"))
    assert named.for_symbol("ZZZ") is None


def test_unusable_files_raise_a_clear_error(tmp_path):
    with pytest.raises(PriceFileError, match="cannot read"):
        load_candles(tmp_path / "missing.csv")
    (tmp_path / "bad.json").write_text("{nope", encoding="utf-8")
    with pytest.raises(PriceFileError, match="not valid JSON"):
        load_candles(tmp_path / "bad.json")
    (tmp_path / "scalar.json").write_text("3", encoding="utf-8")
    with pytest.raises(PriceFileError):
        load_candles(tmp_path / "scalar.json")
    (tmp_path / "nolist.json").write_text('{"AAA": 3}', encoding="utf-8")
    with pytest.raises(PriceFileError):
        load_candles(tmp_path / "nolist.json")
    (tmp_path / "cols.csv").write_text("ts,open\n1,2\n", encoding="utf-8")
    with pytest.raises(PriceFileError, match="missing columns: high, low, close"):
        load_candles(tmp_path / "cols.csv")
    (tmp_path / "nots.csv").write_text("open,high,low,close\n1,2,1,2\n", encoding="utf-8")
    with pytest.raises(PriceFileError, match="ts"):
        load_candles(tmp_path / "nots.csv")
