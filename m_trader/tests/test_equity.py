from datetime import date, datetime, timezone

import pytest

from m_trader.assets.equity import Equity

SPY = Equity("SPY")


def utc(month, day, hour, minute=0):
    return datetime(2026, month, day, hour, minute, tzinfo=timezone.utc)


def test_open_during_regular_hours_in_winter():
    # 2026-12-01 is a Tuesday; New York is UTC-5, so 9:30 ET is 14:30 UTC.
    assert not SPY.is_open(utc(12, 1, 14, 29))
    assert SPY.is_open(utc(12, 1, 14, 30))
    assert SPY.is_open(utc(12, 1, 20, 59))
    assert not SPY.is_open(utc(12, 1, 21, 0))


def test_open_hours_shift_with_daylight_time():
    # 2026-07-01 is a Wednesday; New York is UTC-4, so 9:30 ET is 13:30 UTC.
    assert not SPY.is_open(utc(7, 1, 13, 29))
    assert SPY.is_open(utc(7, 1, 13, 30))
    assert not SPY.is_open(utc(7, 1, 20, 0))


def test_closed_on_weekends():
    assert not SPY.is_open(utc(12, 5, 16))
    assert not SPY.is_open(utc(12, 6, 16))
    assert SPY.is_open(utc(12, 7, 16))


def test_holiday_closes_the_market():
    asset = Equity("SPY", holidays=frozenset({date(2026, 12, 25)}))
    assert not asset.is_open(utc(12, 25, 16))
    assert asset.is_open(utc(12, 24, 16))


def test_naive_datetimes_are_read_as_utc():
    assert SPY.is_open(datetime(2026, 12, 1, 15, 0))
    assert not SPY.is_open(datetime(2026, 12, 1, 3, 0))


def test_equity_costs_and_minimum():
    assert SPY.fees(10_000) == pytest.approx(2.0)
    assert SPY.min_size() == 1.0
    assert SPY.slippage(1_000) < 0.001
