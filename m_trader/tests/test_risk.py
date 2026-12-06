from datetime import datetime, timedelta, timezone

import pytest

from m_trader.core.risk import Proposal, RiskBook, RiskLimits

T0 = datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc)


def book(**overrides) -> RiskBook:
    groups = {"BTC": "crypto", "ETH": "crypto", "SPY": "index"}
    return RiskBook(10_000.0, RiskLimits(**overrides), groups)


def long(symbol: str, notional: float) -> Proposal:
    return Proposal(symbol, 1, notional)


def test_a_small_clean_entry_is_not_vetoed():
    assert book().veto(long("BTC", 1_000), T0) is None


def test_veto_names_every_reason_at_once():
    risk = book(max_symbol=0.05, max_group=0.05, max_gross=0.05)
    veto = risk.veto(long("BTC", 1_000), T0)
    assert veto is not None
    assert len(veto.reasons) == 3
    assert "symbol" in str(veto) and "group crypto" in str(veto) and "gross" in str(veto)


def test_bad_proposals_are_vetoed():
    risk = book()
    assert "notional" in str(risk.veto(long("BTC", 0), T0))
    assert "side" in str(risk.veto(Proposal("BTC", 0, 100), T0))


def test_symbol_cap_counts_existing_exposure():
    risk = book(max_symbol=0.25)
    risk.open_position("BTC", 2_000, T0)
    assert risk.veto(long("BTC", 500), T0) is None
    assert "symbol" in str(risk.veto(long("BTC", 501), T0))


def test_correlated_symbols_share_a_group_cap():
    risk = book(max_group=0.30, max_symbol=0.25)
    risk.open_position("BTC", 2_000, T0)
    assert risk.veto(long("ETH", 1_000), T0) is None
    assert "group crypto" in str(risk.veto(long("ETH", 1_001), T0))
    assert risk.veto(long("SPY", 1_001), T0) is None


def test_unlisted_symbol_is_its_own_group():
    risk = book(max_group=0.10, max_symbol=0.25)
    risk.open_position("XYZ", 1_000, T0)
    assert risk.group_of("XYZ") == "XYZ"
    assert risk.group_exposure("XYZ") == 1_000
    assert "group XYZ" in str(risk.veto(long("XYZ", 1), T0))
    assert risk.veto(long("ABC", 1_000), T0) is None


def test_gross_cap_counts_shorts_as_exposure():
    risk = book(max_gross=0.30, max_symbol=0.25, max_group=0.5)
    risk.open_position("BTC", 2_000, T0)
    assert risk.veto(Proposal("SPY", -1, 1_000), T0) is None
    risk.open_position("SPY", 1_000, T0)
    assert "gross" in str(risk.veto(Proposal("SPY", -1, 1), T0))


def test_daily_entry_cap_resets_the_next_utc_day():
    risk = book(max_entries_per_day=2)
    for symbol in ("BTC", "SPY"):
        risk.open_position(symbol, 100, T0)
    assert "daily entry cap" in str(risk.veto(long("ETH", 100), T0))
    assert risk.entries_today(T0) == 2
    tomorrow = T0 + timedelta(days=1)
    assert risk.veto(long("ETH", 100), tomorrow) is None
    assert risk.entries_today(tomorrow) == 0


def test_daily_loss_cap_blocks_entries_until_the_next_day():
    risk = book(max_daily_loss=0.03, cooldown=timedelta(0), cooldown_max=timedelta(0))
    risk.open_position("BTC", 1_000, T0)
    risk.close_position("BTC", -300, T0)
    assert "daily loss cap" in str(risk.veto(long("SPY", 100), T0))
    assert risk.veto(long("SPY", 100), T0 + timedelta(days=1)) is None


def test_a_smaller_loss_does_not_trip_the_daily_cap():
    risk = book(max_daily_loss=0.03, cooldown=timedelta(0), cooldown_max=timedelta(0))
    risk.open_position("BTC", 1_000, T0)
    risk.close_position("BTC", -299, T0)
    assert risk.veto(long("SPY", 100), T0) is None


def test_naive_datetimes_are_read_as_utc():
    risk = book(max_entries_per_day=1)
    risk.open_position("BTC", 100, datetime(2026, 12, 1, 23, 0))
    assert "daily entry cap" in str(risk.veto(long("SPY", 100), T0.replace(hour=23)))
    assert risk.veto(long("SPY", 100), datetime(2026, 12, 2, 0, 1)) is None


def test_a_loss_starts_a_cooldown_and_it_expires():
    risk = book(cooldown=timedelta(hours=1))
    risk.open_position("BTC", 1_000, T0)
    risk.close_position("BTC", -10, T0)
    assert risk.cooldown_until() == T0 + timedelta(hours=1)
    assert "cooldown" in str(risk.veto(long("SPY", 100), T0 + timedelta(minutes=59)))
    assert risk.veto(long("SPY", 100), T0 + timedelta(hours=1)) is None


def test_cooldown_escalates_with_each_consecutive_loss_and_is_capped():
    risk = book(
        cooldown=timedelta(hours=1), cooldown_factor=2.0, cooldown_max=timedelta(hours=3),
        max_entries_per_day=99, max_daily_loss=1.0,
    )
    now = T0
    lengths = []
    for _ in range(4):
        risk.open_position("BTC", 100, now)
        risk.close_position("BTC", -1, now)
        lengths.append(risk.cooldown_until() - now)
        now = risk.cooldown_until()
    assert lengths == [timedelta(hours=h) for h in (1, 2, 3, 3)]
    assert risk.loss_streak == 4


def test_a_win_resets_the_streak_so_the_next_loss_is_short_again():
    risk = book(cooldown=timedelta(hours=1), max_entries_per_day=99, max_daily_loss=1.0)
    now = T0
    risk.open_position("BTC", 100, now)
    risk.close_position("BTC", -1, now)
    now = risk.cooldown_until()
    risk.open_position("BTC", 100, now)
    risk.close_position("BTC", 5, now)
    assert risk.loss_streak == 0
    risk.open_position("BTC", 100, now)
    risk.close_position("BTC", -1, now)
    assert risk.cooldown_until() == now + timedelta(hours=1)


def test_a_partial_close_does_not_touch_the_streak_but_books_pnl():
    risk = book()
    risk.open_position("BTC", 1_000, T0)
    risk.close_position("BTC", -5, T0, fraction=0.5)
    assert risk.loss_streak == 0 and risk.cooldown_until() is None
    assert risk.symbol_exposure("BTC") == pytest.approx(500)
    assert risk.equity == pytest.approx(9_995)
    risk.close_position("BTC", -5, T0)
    assert risk.loss_streak == 1
    assert risk.symbol_exposure("BTC") == 0


def test_closing_frees_exposure_and_validates_input():
    risk = book()
    with pytest.raises(ValueError):
        risk.close_position("BTC", 1, T0)
    risk.open_position("BTC", 1_000, T0)
    with pytest.raises(ValueError):
        risk.close_position("BTC", 1, T0, fraction=0)
    with pytest.raises(ValueError):
        risk.open_position("BTC", 0, T0)
    risk.close_position("BTC", 20, T0)
    assert risk.gross_exposure() == 0 and risk.equity == 10_020


def test_size_shrinks_as_volatility_rises():
    risk = book(target_vol=0.01, max_symbol=1.0, max_group=1.0, max_gross=1.0)
    calm = risk.size("SPY", 0.02)
    wild = risk.size("SPY", 0.08)
    assert calm == pytest.approx(10_000 * 0.01 / 0.02)
    assert wild == pytest.approx(10_000 * 0.01 / 0.08)
    assert calm == pytest.approx(4 * wild)


def test_size_floors_vol_and_is_clipped_to_headroom():
    risk = book(target_vol=0.01, min_vol=0.01, max_symbol=0.25)
    assert risk.size("SPY", 0.0) == pytest.approx(2_500)
    risk.open_position("SPY", 2_000, T0)
    assert risk.size("SPY", 0.0) == pytest.approx(500)
    assert risk.size("BTC", 0.5) == pytest.approx(10_000 * 0.01 / 0.5)
    with pytest.raises(ValueError):
        risk.size("SPY", -0.1)


def test_a_sized_order_always_clears_the_exposure_caps():
    risk = book()
    risk.open_position("BTC", 2_000, T0)
    for symbol in ("BTC", "ETH", "SPY"):
        notional = risk.size(symbol, 0.001)
        assert notional <= risk.headroom(symbol) + 1e-9
        if notional > 0:
            assert risk.veto(long(symbol, notional), T0) is None


def test_headroom_is_zero_not_negative_when_over_a_cap():
    risk = book(max_symbol=0.05)
    risk.open_position("BTC", 2_000, T0)
    assert risk.headroom("BTC") == 0.0


def test_limits_and_equity_are_validated():
    with pytest.raises(ValueError):
        RiskBook(0.0)
    with pytest.raises(ValueError):
        RiskLimits(max_symbol=0)
    with pytest.raises(ValueError):
        RiskLimits(max_entries_per_day=0)
    with pytest.raises(ValueError):
        RiskLimits(cooldown_factor=0.5)
    with pytest.raises(ValueError):
        RiskLimits(cooldown=timedelta(hours=2), cooldown_max=timedelta(hours=1))
