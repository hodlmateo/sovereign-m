from datetime import datetime, timezone

import pytest

from m_trader.assets.poly import Poly

CLOSE = datetime(2026, 12, 31, 23, 0, tzinfo=timezone.utc)


def test_market_trades_until_its_close_time():
    market = Poly("WILL-IT-RAIN", close_time=CLOSE)
    assert market.is_open(datetime(2026, 12, 31, 22, 59, tzinfo=timezone.utc))
    assert not market.is_open(CLOSE)
    assert not market.is_open(datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert market.is_open(datetime(2026, 12, 31, 22, 59))
    assert not market.is_open(datetime(2027, 1, 1))


def test_market_without_a_close_time_stays_open():
    assert Poly("OPEN-ENDED").is_open(datetime(2030, 1, 1, tzinfo=timezone.utc))


def test_no_trading_fee_but_a_real_spread():
    market = Poly("M")
    assert market.fees(1_000) == 0.0
    assert market.slippage(100) >= 0.01
    assert market.round_trip_cost(100) > 0


def test_fill_price_moves_against_the_trader_inside_the_range():
    market = Poly("M")
    buy = market.fill_price(0.50, 1, 100)
    sell = market.fill_price(0.50, -1, 100)
    assert buy > 0.50 > sell


def test_fill_price_never_leaves_the_valid_range():
    market = Poly("M", tick=0.01)
    assert market.fill_price(0.995, 1, 50_000) == pytest.approx(0.99)
    assert market.fill_price(0.0101, -1, 50_000) == pytest.approx(0.01)
    assert market.clamp(0.0) == 0.01 and market.clamp(1.0) == 0.99


def test_share_price_must_be_a_probability():
    market = Poly("M")
    for bad in (0.0, 1.0, -0.2, 1.5):
        with pytest.raises(ValueError):
            market.fill_price(bad, 1, 10)
    with pytest.raises(ValueError):
        Poly("M", tick=0.0)
    with pytest.raises(ValueError):
        Poly("M", tick=0.5)


def test_minimum_order_is_small():
    assert Poly("M").min_size() == 1.0
