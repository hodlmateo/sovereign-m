from datetime import datetime, timezone

import pytest

from m_trader.assets.crypto import Crypto


def test_crypto_trades_every_minute_of_every_day():
    asset = Crypto("BTC")
    for when in (
        datetime(2026, 12, 5, 3, 0, tzinfo=timezone.utc),
        datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc),
        datetime(2026, 12, 6, 23, 59),
    ):
        assert asset.is_open(when)


def test_crypto_costs_and_minimum():
    asset = Crypto("BTC")
    assert asset.fees(1_000) == pytest.approx(1.0)
    assert asset.fees(1_000, maker=True) < asset.fees(1_000)
    assert asset.min_size() == 10.0
    assert asset.slippage(1_000, 0.02) > asset.slippage(1_000, 0.0)


def test_crypto_can_override_costs():
    asset = Crypto("ETH", group="alts", taker_fee=0.002)
    assert asset.group == "alts"
    assert asset.fees(1_000) == pytest.approx(2.0)
