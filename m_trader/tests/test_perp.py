from datetime import datetime, timezone

import pytest

from m_trader.assets.perp import Perp


def test_perp_is_always_open():
    assert Perp("BTC-PERP").is_open(datetime(2026, 12, 5, 3, 0, tzinfo=timezone.utc))


def test_positive_funding_is_paid_by_longs_and_received_by_shorts():
    perp = Perp("BTC-PERP", funding_rate=0.0001)
    assert perp.funding(10_000, 1, 8) == pytest.approx(1.0)
    assert perp.funding(10_000, -1, 8) == pytest.approx(-1.0)
    assert perp.funding(10_000, 1, 24) == pytest.approx(3.0)
    assert perp.funding(10_000, 1, 0) == 0.0


def test_negative_funding_flips_who_pays_and_rate_can_be_overridden():
    perp = Perp("BTC-PERP")
    assert perp.funding(10_000, 1, 8, rate=-0.0002) == pytest.approx(-2.0)
    assert perp.funding(10_000, -1, 8, rate=-0.0002) == pytest.approx(2.0)


def test_funding_rejects_bad_input():
    perp = Perp("BTC-PERP")
    with pytest.raises(ValueError):
        perp.funding(-1, 1, 8)
    with pytest.raises(ValueError):
        perp.funding(1, 1, -8)
    with pytest.raises(ValueError):
        perp.funding(1, 0, 8)


def test_margin_respects_the_leverage_cap():
    perp = Perp("BTC-PERP", max_leverage=5.0)
    assert perp.margin_required(10_000) == pytest.approx(2_000)
    assert perp.margin_required(10_000, leverage=2.0) == pytest.approx(5_000)
    with pytest.raises(ValueError):
        perp.margin_required(10_000, leverage=5.5)
    with pytest.raises(ValueError):
        perp.margin_required(10_000, leverage=0.5)
    with pytest.raises(ValueError):
        Perp("X", max_leverage=0.5)


def test_perp_fees_are_cheaper_for_makers():
    perp = Perp("BTC-PERP")
    assert perp.fees(1_000, maker=True) < perp.fees(1_000)
    assert perp.min_size() == 10.0
