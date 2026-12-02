from datetime import datetime, timezone

import pytest

from m_trader.assets.base import Asset, as_utc


class Always(Asset):
    def is_open(self, now: datetime) -> bool:
        return True


def make(**overrides) -> Always:
    values = dict(
        symbol="X", taker_fee=0.001, maker_fee=0.0004, base_slippage=0.0005,
        vol_coeff=0.1, impact_coeff=0.001, liquidity=100_000.0, min_notional=5.0,
    )
    values.update(overrides)
    return Always(**values)


def test_asset_itself_cannot_be_built():
    with pytest.raises(TypeError):
        Asset("X")


def test_group_defaults_to_the_symbol():
    assert make().group == "X"
    assert make(group="majors").group == "majors"


def test_fees_use_taker_or_maker_rate():
    asset = make()
    assert asset.fees(10_000) == pytest.approx(10.0)
    assert asset.fees(10_000, maker=True) == pytest.approx(4.0)
    assert asset.fees(0) == 0.0
    with pytest.raises(ValueError):
        asset.fees(-1)


def test_slippage_grows_with_vol_and_size():
    asset = make()
    flat = asset.slippage(0, 0.0)
    assert flat == pytest.approx(0.0005)
    assert asset.slippage(0, 0.02) == pytest.approx(0.0005 + 0.002)
    assert asset.slippage(10_000, 0.0) == pytest.approx(0.0005 + 0.0001)
    assert asset.slippage(50_000, 0.01) > asset.slippage(10_000, 0.01) > asset.slippage(10_000, 0.0)


def test_slippage_is_never_negative_and_rejects_negative_inputs():
    asset = make(base_slippage=0.0, vol_coeff=0.0, impact_coeff=0.0)
    assert asset.slippage(1_000, 0.5) == 0.0
    with pytest.raises(ValueError):
        asset.slippage(-1)
    with pytest.raises(ValueError):
        asset.slippage(1, -0.1)


def test_zero_liquidity_means_no_impact_term():
    assert make(liquidity=0.0).slippage(1e9) == pytest.approx(0.0005)


def test_fill_price_moves_against_the_trader():
    asset = make()
    slip = asset.slippage(1_000)
    assert asset.fill_price(100.0, 1, 1_000) == pytest.approx(100.0 * (1 + slip))
    assert asset.fill_price(100.0, -1, 1_000) == pytest.approx(100.0 * (1 - slip))
    with pytest.raises(ValueError):
        asset.fill_price(100.0, 0, 1_000)


def test_round_trip_cost_is_two_fees_and_two_slips():
    asset = make()
    expected = 2 * (asset.fees(1_000) + asset.slippage(1_000) * 1_000)
    assert asset.round_trip_cost(1_000) == pytest.approx(expected)


def test_min_size_and_validation():
    assert make().min_size() == 5.0
    with pytest.raises(ValueError):
        make(symbol="")
    with pytest.raises(ValueError):
        make(taker_fee=-0.1)
    with pytest.raises(ValueError):
        make(min_notional=0)


def test_as_utc_reads_naive_as_utc_and_converts_aware():
    assert as_utc(datetime(2026, 1, 1, 12)).tzinfo is timezone.utc
    from datetime import timedelta

    zone = timezone(timedelta(hours=-5))
    assert as_utc(datetime(2026, 1, 1, 7, tzinfo=zone)) == datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
