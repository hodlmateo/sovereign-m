import json

import pytest

from m_trader.eval.counterfactual import CounterfactualLog, summarize

PRICES = {"BTC": [100.0, 101.0, 102.0, 103.0, 104.0, 105.0], "ETH": [50.0, 49.0, 48.0, 47.0]}


def test_forward_return_is_signed_by_the_skipped_side():
    log = CounterfactualLog(horizon=2)
    log.log_veto("BTC", 0, 1, 100.0, "group cap")
    log.log_veto("BTC", 0, -1, 100.0, "cooldown")
    long_out, short_out = log.resolve(PRICES)
    assert long_out.forward_return == pytest.approx(0.02)
    assert short_out.forward_return == pytest.approx(-0.02)


def test_unresolved_when_the_series_is_missing_or_too_short():
    log = CounterfactualLog(horizon=3)
    log.log_hold("BTC", 4, 1, 104.0, "below threshold")
    log.log_hold("SOL", 0, 1, 10.0, "below threshold")
    log.log_hold("ETH", 0, 1, 50.0, "below threshold")
    outcomes = log.resolve(PRICES)
    assert [o.forward_return for o in outcomes[:2]] == [None, None]
    assert outcomes[2].forward_return == pytest.approx(47.0 / 50.0 - 1.0)


def test_horizon_can_be_overridden_per_resolve():
    log = CounterfactualLog(horizon=1)
    log.log_veto("BTC", 0, 1, 100.0, "x")
    assert log.resolve(PRICES, horizon=5)[0].forward_return == pytest.approx(0.05)
    with pytest.raises(ValueError):
        log.resolve(PRICES, horizon=0)


def test_summary_splits_vetoes_from_holds():
    log = CounterfactualLog(horizon=2)
    log.log_veto("ETH", 0, 1, 50.0, "cooldown")
    log.log_veto("BTC", 0, 1, 100.0, "cooldown")
    log.log_hold("BTC", 1, 1, 101.0, "weak")
    log.log_hold("BTC", 5, 1, 105.0, "weak")
    summary = summarize(log.resolve(PRICES))
    veto, hold = summary["veto"], summary["hold"]
    assert (veto.count, veto.resolved) == (2, 2)
    assert veto.win_rate == pytest.approx(0.5)
    assert veto.avoided_loss_rate == pytest.approx(0.5)
    assert veto.mean_return == pytest.approx((48.0 / 50.0 - 1.0 + 0.02) / 2)
    assert (hold.count, hold.resolved) == (2, 1)
    assert hold.win_rate == 1.0


def test_summary_can_group_by_reason_and_handles_nothing_resolved():
    log = CounterfactualLog(horizon=2)
    log.log_veto("BTC", 0, 1, 100.0, "cooldown")
    log.log_veto("BTC", 0, -1, 100.0, "group cap")
    log.log_veto("BTC", 5, 1, 105.0, "group cap")
    by_reason = summarize(log.resolve(PRICES), by=lambda o: o.record.reason)
    assert by_reason["cooldown"].win_rate == 1.0
    assert by_reason["group cap"].win_rate == 0.0
    assert by_reason["group cap"].resolved == 1
    empty = summarize(CounterfactualLog().resolve(PRICES))
    assert empty == {}
    only_open = CounterfactualLog(horizon=3)
    only_open.log_veto("BTC", 5, 1, 105.0, "x")
    summary = summarize(only_open.resolve(PRICES))["veto"]
    assert summary.mean_return is None and summary.win_rate is None
    assert summary.avoided_loss_rate is None


def test_log_is_capped_and_drops_the_oldest():
    log = CounterfactualLog(max_records=3)
    for bar in range(5):
        log.log_veto("BTC", bar, 1, 100.0, f"r{bar}")
    assert len(log) == 3
    assert [rec.bar for rec in log.records] == [2, 3, 4]


def test_dump_writes_a_bounded_json_lines_snapshot(tmp_path):
    log = CounterfactualLog(max_records=2)
    for bar in range(4):
        log.log_veto("BTC", bar, 1, 100.0, "cap", confidence=0.7)
    path = tmp_path / "skipped.jsonl"
    log.dump(path)
    log.dump(path)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [row["bar"] for row in rows] == [2, 3]
    assert rows[0]["kind"] == "veto" and rows[0]["confidence"] == 0.7
    empty = tmp_path / "empty.jsonl"
    CounterfactualLog().dump(empty)
    assert empty.read_text() == ""


def test_bad_input_is_rejected():
    with pytest.raises(ValueError):
        CounterfactualLog(horizon=0)
    with pytest.raises(ValueError):
        CounterfactualLog(max_records=0)
    log = CounterfactualLog()
    with pytest.raises(ValueError):
        log.log_veto("BTC", 0, 0, 100.0, "x")
    with pytest.raises(ValueError):
        log.log_veto("BTC", 0, 1, 0.0, "x")
