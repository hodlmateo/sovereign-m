import pytest

from m_trader.eval.calibration import (
    brier_score,
    calibration_buckets,
    expected_calibration_error,
)


def test_samples_land_in_equal_width_buckets_and_one_goes_in_the_last():
    samples = [(0.05, False), (0.25, True), (0.99, True), (1.0, True), (0.5, False)]
    buckets = calibration_buckets(samples, n_buckets=5)
    assert [b.count for b in buckets] == [1, 1, 1, 0, 2]
    assert buckets[0].low == 0.0 and buckets[-1].high == 1.0


def test_bucket_stats_and_gap():
    samples = [(0.9, True), (0.9, False), (0.9, False), (0.9, True)]
    top = calibration_buckets(samples, n_buckets=2)[1]
    assert top.count == 4
    assert top.mean_confidence == pytest.approx(0.9)
    assert top.win_rate == pytest.approx(0.5)
    assert top.gap == pytest.approx(0.4)


def test_empty_bucket_has_no_stats():
    empty = calibration_buckets([(0.9, True)], n_buckets=2)[0]
    assert empty.count == 0
    assert empty.mean_confidence is None and empty.win_rate is None and empty.gap is None


def test_a_well_calibrated_set_has_zero_error():
    samples = [(0.75, True)] * 3 + [(0.75, False)]
    assert expected_calibration_error(samples, n_buckets=4) == pytest.approx(0.0)


def test_overconfidence_shows_up_in_the_error():
    samples = [(0.9, True)] * 2 + [(0.9, False)] * 8
    assert expected_calibration_error(samples, n_buckets=5) == pytest.approx(0.7)


def test_error_is_weighted_by_bucket_size():
    samples = [(0.9, False)] * 3 + [(0.1, False)]
    # high bucket gap 0.9 with weight 3/4, low bucket gap 0.1 with weight 1/4
    assert expected_calibration_error(samples, n_buckets=2) == pytest.approx(0.7)


def test_no_samples_gives_zero_error_but_no_brier_score():
    assert expected_calibration_error([]) == 0.0
    with pytest.raises(ValueError):
        brier_score([])


def test_brier_score():
    assert brier_score([(1.0, True), (0.0, False)]) == 0.0
    assert brier_score([(1.0, False)]) == 1.0
    assert brier_score([(0.5, True), (0.5, False)]) == pytest.approx(0.25)


def test_bad_input_is_rejected():
    with pytest.raises(ValueError):
        calibration_buckets([(1.1, True)])
    with pytest.raises(ValueError):
        calibration_buckets([(-0.1, True)])
    with pytest.raises(ValueError):
        calibration_buckets([], n_buckets=0)
    with pytest.raises(ValueError):
        brier_score([(2.0, True)])
